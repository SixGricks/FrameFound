"""Find a catalogued file that is no longer at its path.

On Dec 10 a shoot landed in `To Sort`, its jobs were queued, and the files
were sorted into Course/Year/Kind folders before the jobs ran. Each job read
its asset's path from the catalogue, found nothing there, flagged the asset
missing and skipped. The scanner does re-bind a moved file to its row (same
size and partial hash, old path gone: scan.py), but only when a scan next
walks the folder the file moved to, and for a library scanned every six
hours that can be most of a working day later.

So a job that finds its file gone looks for it now, before calling it
missing (`look_for`, called by the task shell in processing/tasks.py). What
it looks for is what the scanner means by the same file: the same size and
the same partial hash (identity.py). A sorting move keeps the file's name,
so only files of that name are opened. A file renamed on the way is left to
the next scan, which reads every file whatever it is called.

The search, in order:

1. Is the same content already catalogued somewhere else, online, with its
   file there? Then this row is what is left when a file is copied and the
   first one deleted. It is not re-bound: two rows would hold one file.
2. The folders this process last found moved files of this library in. A
   sort moves a shoot into a handful of folders, so after the first few
   finds the rest cost one look each.
3. A walk of the library, nearest places first: the folders on the way down
   to the old one, then outwards from it (its subfolders, its parent's
   other folders, and so on to the rest of the tree). It keeps a scan's
   rules: hidden entries, the library's exclusions, FrameFound's own stores
   and symlinked folders are passed over. It stops at a time budget and a
   folder budget (settings `relocate_seconds`, `relocate_max_dirs`).

Found, at a path no other row holds, the row is re-bound exactly as the
scanner's move detection does it, and the job runs on the file where it is
now. Not found, the asset is flagged missing as it always was, and the job
row says what was looked at.

A file that could not be found is remembered for a few minutes
(`relocate_remember_seconds`), per process, so the several jobs waiting for
one deleted file pay for one search between them. For the same reason a
process that has spent several searches' worth of time finding nothing in
one library stops walking it for those minutes: a deleted folder of five
hundred clips would otherwise hold each queue for hours, one full search
per clip.

A stage that gave up is not lost. Whoever re-binds the row afterwards (a
scan, the watch queue, or a later job's search here) queues again each stage
whose last job was skipped for want of the file (`run_stages_given_up`).
Before, the row was put right and the stage never ran: no sweep queues a
proxy, so a clip sorted while its worker was not searching had none until
somebody pressed Reprocess.

Only the server does any of this. A worker on another machine never decides
a file is missing (storage/worker_roots.py), and does not decide where one
went either. An empty file is never looked for: every empty file has the
same size and the same hash, so a match would hand one clip's row to
another.
"""

import asyncio
import heapq
import os
import stat as stat_module
import threading
import time
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.config import get_settings
from framefound.db.models import Asset, Job, Library
from framefound.media.detect import extension_of
from framefound.scanner.identity import partial_hash
from framefound.scanner.paths import PathValidationError, safe_join
from framefound.scanner.scan import _excluded, holds_store_marker, include_extensions
from framefound.storage.worker_roots import UnmappedRoot, is_remote_worker, local_root

log = structlog.get_logger()

# What a job row has always said about a file that is not there. Every reason
# given here opens with it, so the Processing page reads as it did and the
# detail follows.
GONE = "Original file is not reachable"
# The stages a job runs through the task shell (processing/tasks.py
# `_with_asset`), by the name their job rows carry, which is also the name of
# each one's task in that module. These are the stages that can give up on a
# file that is not at its path, and so the ones `run_stages_given_up` queues
# again once the row has been re-bound. A test holds the list to the shell.
STAGES = (
    "extract_metadata",
    "generate_derivatives",
    "generate_proxy",
    "sample_frames",
    "embed_frames",
    "analyze_motion",
    "describe_shots",
    "transcribe_asset",
    "verify_content_hash",
)
# The stage that queues the others when it ends.
METADATA_STAGE = "extract_metadata"
# How many folders a process remembers finding moved files in, per library.
LANDING_PLACES = 16
# A process that has spent this many time budgets on walks that found
# nothing, in one library and inside one remembering window, stops walking
# that library until the window has passed.
FRUITLESS_BUDGETS = 4
# How many rows holding the same content are checked for a file that is
# there. One is usual; a handful covers footage kept twice on purpose.
TWINS_CHECKED = 20


@dataclass(frozen=True)
class Lookup:
    """How looking for a moved file ended."""

    # Where the file is now. The row has already been re-bound to it.
    path: Path | None
    # When there is no path: why, in words for the job row.
    reason: str = ""


class Memory:
    """What one process keeps between searches.

    Nothing here is shared or saved. Another worker process learns the same
    things for itself, and a restart forgets them; either way the cost is a
    search that need not have run, never a wrong answer. The lock is for a
    worker started with threads in place of processes, where the tasks of
    one process run side by side."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        # (asset, the path it was not at) -> (when that stops being believed, why)
        self._misses: dict[tuple[uuid.UUID, str], tuple[float, str]] = {}
        # library -> (when, seconds spent) for each walk that found nothing
        self._fruitless: dict[uuid.UUID, deque[tuple[float, float]]] = {}
        # library -> folders moved files were found in, the latest first
        self._landed: dict[uuid.UUID, deque[str]] = {}

    def recall(self, asset_id: uuid.UUID, was: str) -> str | None:
        """Why this file was not found, if it was looked for a moment ago.
        Kept by path as well as by asset: a row that has since been re-bound
        and lost its file again is a new question."""
        with self._lock:
            held = self._misses.get((asset_id, was))
            if held is None:
                return None
            until, reason = held
            if self.clock() >= until:
                del self._misses[(asset_id, was)]
                return None
            return reason

    def remember(self, asset_id: uuid.UUID, was: str, reason: str, seconds: float) -> None:
        if seconds <= 0:
            return
        with self._lock:
            now = self.clock()
            # Stale answers are dropped here, the only place the table grows.
            for key in [key for key, held in self._misses.items() if held[0] <= now]:
                del self._misses[key]
            self._misses[(asset_id, was)] = (now + seconds, reason)

    def forget(self, asset_id: uuid.UUID) -> None:
        with self._lock:
            for key in [key for key in self._misses if key[0] == asset_id]:
                del self._misses[key]

    def spent_fruitlessly(self, library_id: uuid.UUID, window: float) -> float:
        """Seconds this process has spent, inside the last `window`, on walks
        of this library that found nothing."""
        with self._lock:
            walks = self._fruitless.get(library_id)
            if not walks:
                return 0.0
            cutoff = self.clock() - window
            while walks and walks[0][0] <= cutoff:
                walks.popleft()
            return sum(seconds for _, seconds in walks)

    def note_fruitless(self, library_id: uuid.UUID, seconds: float) -> None:
        with self._lock:
            self._fruitless.setdefault(library_id, deque()).append((self.clock(), seconds))

    def landed(self, library_id: uuid.UUID, folder: str) -> None:
        with self._lock:
            places = self._landed.setdefault(library_id, deque(maxlen=LANDING_PLACES))
            if folder in places:
                places.remove(folder)
            places.appendleft(folder)

    def landing_places(self, library_id: uuid.UUID) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._landed.get(library_id, ()))


memory = Memory()


@dataclass(frozen=True)
class _Wanted:
    """The file being looked for and where to look, as plain values: the
    search runs in a thread, which must never read a database row."""

    root: Path
    name: str  # as catalogued
    size: int
    phash: str
    home: tuple[str, ...]  # the folder it was in, as path parts
    include_exts: frozenset[str]
    exclude_globs: tuple[str, ...]
    taken: frozenset[str]  # paths other rows of this library hold
    known_places: tuple[str, ...]  # folders to try before any walk
    walk: bool  # False: try the known places only
    max_dirs: int
    seconds: float


@dataclass(frozen=True)
class _Searched:
    rel: str | None  # where the file is, relative to the root
    path: Path | None  # the same, absolute and checked to be inside the root
    mtime: float
    folders: int  # how many were listed
    whole: bool  # the walk read every folder it may: no budget stopped it
    unreadable: int  # folders that could not be listed
    seconds: float


def _fold(name: str) -> str:
    # A Mac and a NAS do not always agree on how an accented letter is
    # composed, or on capitals. The content check decides; this only picks
    # which files are worth opening.
    return unicodedata.normalize("NFC", name).casefold()


def _distance(folder: tuple[str, ...], home: tuple[str, ...]) -> int:
    """Steps from one folder to another through the tree: up to the folder
    they share, and down again."""
    shared = 0
    for ours, theirs in zip(folder, home, strict=False):
        if ours != theirs:
            break
        shared += 1
    return len(folder) + len(home) - 2 * shared


def _left_alone(rel: str, exclude_globs: list[str]) -> bool:
    """Whether a scan passes this path over by its name alone: hidden, or
    excluded by the library's settings."""
    return any(part.startswith(".") for part in rel.split("/")) or _excluded(rel, exclude_globs)


def _confirmed(wanted: _Wanted, rel: str) -> tuple[Path, float] | None:
    """`rel` as (absolute path, modification time) when it is the wanted
    file: a plain file inside the root, of the same size and the same
    partial hash. A link is not followed, as a scan does not."""
    candidate = wanted.root.joinpath(*rel.split("/"))
    try:
        found = os.lstat(candidate)
        if not stat_module.S_ISREG(found.st_mode) or found.st_size != wanted.size:
            return None
        if partial_hash(candidate) != wanted.phash:
            return None
        return safe_join(wanted.root, rel), found.st_mtime
    except (OSError, PathValidationError):
        return None


def _search(wanted: _Wanted, clock: Callable[[], float] = time.monotonic) -> _Searched:
    """Look for the wanted file: the known places, then the walk. Blocking
    (every step is a round trip to the share), so it runs in a thread."""
    started = clock()

    def ended(
        rel: str | None,
        hit: tuple[Path, float] | None,
        folders: int = 0,
        whole: bool = False,
        unreadable: int = 0,
    ) -> _Searched:
        path, mtime = hit if hit is not None else (None, 0.0)
        return _Searched(rel, path, mtime, folders, whole, unreadable, clock() - started)

    globs = list(wanted.exclude_globs)
    catalogued = extension_of(wanted.name) in wanted.include_exts
    for folder in wanted.known_places if catalogued else ():
        rel = f"{folder}/{wanted.name}" if folder else wanted.name
        if rel in wanted.taken or _left_alone(rel, globs):
            continue
        hit = _confirmed(wanted, rel)
        if hit is not None:
            return ended(rel, hit)
    if not wanted.walk:
        return ended(None, None)

    name = _fold(wanted.name)
    # (steps from the old folder, order met, folder): the nearest folder is
    # listed next, and folders equally near in the order they were met.
    waiting: list[tuple[int, int, tuple[str, ...]]] = [(len(wanted.home), 0, ())]
    met = 1
    folders = 0
    unreadable = 0
    while waiting:
        if folders >= wanted.max_dirs or clock() - started >= wanted.seconds:
            return ended(None, None, folders, False, unreadable)
        _, _, parts = heapq.heappop(waiting)
        folders += 1
        try:
            with os.scandir(wanted.root.joinpath(*parts)) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
            # FrameFound's own output is never footage (scan.py `_walk`):
            # the marker file in a folder's listing rules out it and
            # everything under it. A folder of a marker's name does not.
            own_storage = holds_store_marker(entries)
        except OSError:
            unreadable += 1
            continue
        if own_storage:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            rel = "/".join((*parts, entry.name))
            if _excluded(rel, globs):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    child = (*parts, entry.name)
                    heapq.heappush(waiting, (_distance(child, wanted.home), met, child))
                    met += 1
                    continue
            except OSError:
                continue
            if (
                _fold(entry.name) != name
                or rel in wanted.taken
                or extension_of(entry.name) not in wanted.include_exts
            ):
                continue
            hit = _confirmed(wanted, rel)
            if hit is not None:
                return ended(rel, hit, folders, False, unreadable)
    return ended(None, None, folders, True, unreadable)


def _first_present(places: Sequence[tuple[Path, str, int]]) -> int | None:
    """Which of (root, relative path, size) is a file of that size right
    now: its index, or None when none is. Blocking."""
    for index, (root, rel, size) in enumerate(places):
        try:
            found = safe_join(root, rel).stat()
        except (OSError, PathValidationError):
            continue
        if stat_module.S_ISREG(found.st_mode) and found.st_size == size:
            return index
    return None


async def _copy_that_is_there(
    db: AsyncSession, asset: Asset, library: Library, root: Path
) -> str | None:
    """Where the same content is catalogued, online and really on disk, in
    words for a sentence ("'a/b.mp4'", "'a/b.mp4' in the library X"). None
    when this row is the only one that holds it."""
    rows = (
        await db.execute(
            select(Asset.relative_path, Asset.library_id)
            .where(
                Asset.id != asset.id,
                Asset.size_bytes == asset.size_bytes,
                Asset.partial_hash == asset.partial_hash,
                Asset.availability == "online",
            )
            .limit(TWINS_CHECKED)
        )
    ).all()
    places: list[tuple[Path, str, int]] = []
    words: list[str] = []
    # This library's rows first: it is the share already known to answer.
    for rel, library_id in sorted(rows, key=lambda row: (row[1] != library.id, row[0])):
        if library_id == library.id:
            places.append((root, rel, asset.size_bytes))
            words.append(f"'{rel}'")
            continue
        other = await db.get(Library, library_id)
        if other is None:
            continue
        try:
            places.append((local_root(other.root_path), rel, asset.size_bytes))
        except UnmappedRoot:
            continue
        words.append(f"'{rel}' in the library {other.name}")
    if not places:
        return None
    present = await asyncio.to_thread(_first_present, places)
    return None if present is None else words[present]


def _folders(count: int) -> str:
    return "1 folder" if count == 1 else f"{count:,} folders"


def _not_found(was: str, searched: _Searched) -> str:
    if searched.whole:
        read = f"{_folders(searched.folders - searched.unreadable)} read"
        if searched.unreadable:
            read += f"; {_folders(searched.unreadable)} could not be read"
        return (
            f"{GONE}. It is not at '{was}', and no file of that name and size is anywhere "
            f"else in the library ({read})."
        )
    took = f" and {searched.seconds:.0f} seconds" if searched.seconds >= 1 else ""
    return (
        f"{GONE}. It is not at '{was}', and the search for where it went stopped after "
        f"{_folders(searched.folders)}{took} without finding it. If it was moved, a scan of "
        "the folder it is in now re-binds it."
    )


def _when(moment: datetime | None) -> float:
    """A job's time as a number to sort by. A job with no end is still
    running, which makes it the latest."""
    if moment is None:
        return float("inf")
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


async def stages_given_up(
    db: AsyncSession, asset_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    """For each of these assets, the stages to queue again now that its row
    is bound to where the file is: those whose latest job was skipped
    because the file was not reachable (every such reason opens with `GONE`).

    The latest job decides. A stage that has run since, is running now, or
    was skipped for another reason (a damaged file, an editing proxy) is
    left alone. When the metadata stage is among them only it is named,
    because it queues the others as it ends; and while a metadata job is
    running nothing is named, for the same reason."""
    latest: dict[tuple[uuid.UUID, str], tuple[tuple[float, float], str, str | None]] = {}
    wanted = list(dict.fromkeys(asset_ids))
    for start in range(0, len(wanted), 500):
        rows = await db.execute(
            select(
                Job.asset_id, Job.task_name, Job.status, Job.error, Job.started_at, Job.finished_at
            ).where(Job.asset_id.in_(wanted[start : start + 500]), Job.task_name.in_(STAGES))
        )
        for asset_id, stage, status, error, started, finished in rows:
            if asset_id is None:  # the column allows it; the filter above does not
                continue
            # Started first, then ended: SQLite keeps a start to the second.
            order = (_when(started), _when(finished))
            held = latest.get((asset_id, stage))
            if held is None or order >= held[0]:
                latest[(asset_id, stage)] = (order, status, error)
    lost: dict[uuid.UUID, list[str]] = {}
    for asset_id in wanted:
        gave_up = [
            stage
            for stage in STAGES
            if (held := latest.get((asset_id, stage))) is not None
            and held[1] == "skipped"
            and (held[2] or "").startswith(GONE)
        ]
        metadata = latest.get((asset_id, METADATA_STAGE))
        if METADATA_STAGE in gave_up:
            gave_up = [METADATA_STAGE]
        elif metadata is not None and metadata[1] == "running":
            gave_up = []
        if gave_up:
            lost[asset_id] = gave_up
    return lost


def _queue_again(
    lost: Mapping[uuid.UUID, Sequence[str]], enqueue: Callable[[uuid.UUID], None] | None
) -> int:
    """Queue each stage named. A queue that is down is logged and costs the
    caller nothing: the row is right either way, and Reprocess still works."""
    queued = 0
    for asset_id, stages in lost.items():
        done: list[str] = []
        for stage in stages:
            try:
                if stage == METADATA_STAGE and enqueue is not None:
                    enqueue(asset_id)
                else:
                    # Imported when used: that module registers every Celery
                    # task as it loads, and it imports this one.
                    from framefound.processing import tasks

                    getattr(tasks, stage).delay(str(asset_id))
            except Exception:
                log.warning(
                    "relocate.stage_not_queued", asset_id=str(asset_id), stage=stage, exc_info=True
                )
                continue
            done.append(stage)
        if done:
            log.info("relocate.stages_queued_again", asset_id=str(asset_id), stages=done)
        queued += len(done)
    return queued


async def run_stages_given_up(
    db: AsyncSession,
    asset_ids: Sequence[uuid.UUID],
    enqueue: Callable[[uuid.UUID], None] | None = None,
) -> int:
    """Queue again the stages that gave up on these assets while their files
    were not at their paths. Call it once the re-bound rows are saved.
    Returns how many jobs were queued.

    `enqueue` is the caller's own way of queueing an asset from the top (the
    scanner's); without it the metadata task is queued like any other."""
    if not asset_ids:
        return 0
    return _queue_again(await stages_given_up(db, asset_ids), enqueue)


async def look_for(db: AsyncSession, asset: Asset, library: Library, root: Path) -> Lookup:
    """Look for `asset`'s file somewhere else in its library, now that it is
    not at the catalogued path, and re-bind the row when it is found.

    Call it only on the server and only once the share is known to answer
    (the task shell checks both): an empty mountpoint has no file in it
    anywhere. `root` is the library's root as this machine sees it.

    A find is saved before this returns, with whatever else the session
    holds unsaved, because the stage that runs next may fail and roll back,
    and the file is where it is either way.
    """
    settings = get_settings()
    was = asset.relative_path
    if is_remote_worker(settings):
        # Where a file went is the same kind of judgement as whether it is
        # gone, and this machine's view of the share is a mapping somebody
        # typed in.
        return Lookup(None, GONE)
    if asset.size_bytes <= 0:
        return Lookup(
            None,
            f"{GONE}. It was empty, and one empty file cannot be told from another, "
            "so it was not looked for.",
        )
    if not asset.partial_hash:
        return Lookup(None, GONE)  # nothing to know the file by
    if settings.relocate_seconds <= 0 or settings.relocate_max_dirs <= 0:
        return Lookup(None, GONE)  # the search is switched off
    window = settings.relocate_remember_seconds
    remembered = memory.recall(asset.id, was)
    if remembered is not None:
        minutes = max(1, round(window / 60))
        span = "minute" if minutes == 1 else f"{minutes} minutes"
        return Lookup(
            None,
            f"{remembered} (Looked for in the last {span}; not looked for again yet.)",
        )

    twin = await _copy_that_is_there(db, asset, library, root)
    if twin is not None:
        log.info("relocate.left_behind", asset_id=str(asset.id), path=was, same_file=twin)
        # A guess, and said as one: footage kept twice on purpose, with one
        # of the two then moved, looks the same from here. The scan that
        # walks the moved file's folder tells them apart and re-binds it.
        return Lookup(
            None,
            f"{GONE}. It is not at '{was}', and the same file is also catalogued at {twin}, "
            "which is there. This entry was taken for what a copy leaves when the first "
            "file is deleted, and was not re-bound.",
        )

    # The name the file had where it was. A sorting move keeps it.
    name = PurePosixPath(was).name
    # Paths the walk must pass over: one path is one asset, and every drone
    # card has a DJI_0001 that is somebody else's.
    taken = (
        (
            await db.execute(
                select(Asset.relative_path).where(
                    Asset.library_id == library.id,
                    Asset.filename == name,
                    Asset.id != asset.id,
                )
            )
        )
        .scalars()
        .all()
    )
    allowance = FRUITLESS_BUDGETS * settings.relocate_seconds
    wanted = _Wanted(
        root=root,
        name=name,
        size=asset.size_bytes,
        phash=asset.partial_hash,
        home=PurePosixPath(was).parent.parts,
        include_exts=frozenset(include_extensions(library)),
        exclude_globs=tuple(library.exclude_globs),
        taken=frozenset(taken),
        known_places=memory.landing_places(library.id),
        walk=window <= 0 or memory.spent_fruitlessly(library.id, window) < allowance,
        max_dirs=settings.relocate_max_dirs,
        seconds=settings.relocate_seconds,
    )
    searched = await asyncio.to_thread(_search, wanted, memory.clock)

    if searched.rel is None or searched.path is None:
        if not wanted.walk:
            return Lookup(
                None,
                f"{GONE}. It is not at '{was}'. The library was not searched for it: "
                "searches for other missing files of this library have just found "
                "nothing, and this worker waits a few minutes before it walks the "
                "library again. If it was moved, a scan of the folder it is in now "
                "re-binds it.",
            )
        reason = _not_found(was, searched)
        if window > 0:
            memory.note_fruitless(library.id, searched.seconds)
        memory.remember(asset.id, was, reason, window)
        log.info(
            "relocate.not_found",
            asset_id=str(asset.id),
            path=was,
            folders=searched.folders,
            whole_library=searched.whole,
            seconds=round(searched.seconds, 2),
        )
        return Lookup(None, reason)

    taken_reason = (
        f"{GONE}. It is not at '{was}'. A file like it is at '{searched.rel}', but the "
        "catalogue already holds that path as another entry, so this one was not "
        "re-bound. The next scan settles which is which."
    )
    holder = (
        await db.execute(
            select(Asset.id)
            .where(
                Asset.library_id == library.id,
                Asset.relative_path == searched.rel,
                Asset.id != asset.id,
            )
            .limit(1)
        )
    ).first()
    if holder is not None:
        memory.remember(asset.id, was, taken_reason, window)
        return Lookup(None, taken_reason)

    # The same five things the scanner's move detection sets (scan.py
    # `_index_new_file`), so a row re-bound here and one re-bound by a scan
    # cannot be told apart.
    asset.relative_path = searched.rel
    asset.filename = PurePosixPath(searched.rel).name
    asset.mtime = datetime.fromtimestamp(searched.mtime, tz=UTC)
    asset.availability = "online"
    asset.last_verified_at = datetime.now(UTC)
    try:
        await db.commit()
    except IntegrityError:
        # A scan catalogued that path between the look above and this save.
        # The rollback leaves every row the session holds to be read again;
        # these two are handed back to the caller.
        await db.rollback()
        await db.refresh(asset)
        await db.refresh(library)
        memory.remember(asset.id, was, taken_reason, window)
        return Lookup(None, taken_reason)
    memory.forget(asset.id)
    memory.landed(library.id, "/".join(PurePosixPath(searched.rel).parent.parts))
    log.info(
        "relocate.rebound",
        asset_id=str(asset.id),
        library=library.name,
        was=was,
        now=searched.rel,
        folders=searched.folders,
        seconds=round(searched.seconds, 2),
    )
    # A stage that gave up on this file earlier (in another worker process,
    # whose own search was paused or stopped short) has nobody else to queue
    # it: the row is right from here on, so no scan will see a move.
    await run_stages_given_up(db, [asset.id])
    return Lookup(searched.path)


async def find_moved(db: AsyncSession, asset: Asset, library: Library, root: Path) -> Path | None:
    """Where `asset`'s file is now, when it has moved inside the library:
    the row is re-bound to the new path (as the scanner's move detection
    does) and the new absolute path returned. None when it cannot be found.
    `look_for`, for a caller with no use for the reason."""
    return (await look_for(db, asset, library, root)).path
