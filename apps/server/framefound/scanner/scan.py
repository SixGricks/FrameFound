"""Recursive scan and reconciliation engine.

Design constraints (docs/architecture.md, brief §5):
- Bounded memory: the filesystem walk is a generator consumed in batches; the
  "which assets went missing" question is answered by `last_verified_at`
  watermarks, never by holding every path in memory.
- Restart-safe: a scan can always simply run again; every step is an upsert.
- Pause/resume/cancel: the scan row's status is re-read between batches, so
  API-driven control takes effect mid-scan.
- Originals are only ever read. Missing files are *flagged*, never deleted;
  an unreachable mount flags the whole library `unmounted` and aborts — and
  "unreachable" includes the empty mountpoint a failed mount leaves behind
  (storage/reachability.py), not just a folder that is gone.
- A directory the walk could not read says nothing about the files in it,
  so nothing beneath it is flagged missing on that scan's evidence.
- A scan can be of one folder (`Scan.folder`). It walks that folder and flags
  missing only inside it, for the same reason: what it did not walk it has
  no evidence about. It leaves the library's own schedule alone.
- An empty file nothing has touched for five minutes is catalogued as damaged
  and nothing is queued for it (stability.py): it is reported, not processed,
  and never matched as a moved file, because every empty file looks the same.
"""

import fnmatch
import os
import time
import unicodedata
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

import anyio
import structlog
from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import PAIRED_PROXY_STATUS, Asset, Library, Scan
from framefound.media import folders
from framefound.media.detect import (
    SUPPORTED_EXTENSIONS,
    extension_of,
    guess_mime,
    media_type_for,
)
from framefound.scanner.identity import partial_hash
from framefound.scanner.paths import PathValidationError, relative_folder, safe_join
from framefound.scanner.proxies import is_proxy_path
from framefound.scanner.proxies import reconcile as reconcile_proxies
from framefound.scanner.stability import ZERO_LENGTH_REASON, empty_and_abandoned, looks_at_rest
from framefound.storage.reachability import unreachable_reason
from framefound.storage.stores import STORE_MARKERS

log = structlog.get_logger()

Enqueue = Callable[[uuid.UUID], None]
# What the scanner's loop does between a scan's batches (see `run_scan`).
BetweenBatches = Callable[[], Awaitable[None]]
# Told the relative path of each file a scan left out because it had only
# just changed (see `run_scan`). Called from a thread.
Deferred = Callable[[str], None]

ACTIVE_STATUSES = ("pending", "running", "paused")
BATCH_SIZE = 500
PAUSE_POLL_SECONDS = 2.0
# Past this many unreadable directories the scan's evidence is too patchy to
# flag anything missing at all; the next clean scan will.
MAX_UNREADABLE_EXCLUSIONS = 50
# How many of a folder's neighbours a "no such folder" answer names.
MAX_FOLDERS_NAMED = 12


def _now() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _excluded(rel_posix: str, globs: list[str]) -> bool:
    parts = rel_posix.split("/")
    return any(
        fnmatch.fnmatch(rel_posix, g) or any(fnmatch.fnmatch(p, g) for p in parts) for g in globs
    )


def include_extensions(library: Library) -> set[str]:
    """The extensions this library catalogues: its own list, or everything
    FrameFound reads."""
    if library.include_extensions:
        return {e.lower().lstrip(".") for e in library.include_extensions}
    return set(SUPPORTED_EXTENSIONS)


def differs(known_size: int, known_mtime: datetime, size: int, mtime_epoch: float) -> bool:
    """Whether a file on disk is no longer the one a row describes: another
    size, or a modification time more than a second off (shares round it)."""
    return known_size != size or abs(_as_utc(known_mtime).timestamp() - mtime_epoch) > 1.0


def holds_store_marker(entries: Iterable["os.DirEntry[str]"]) -> bool:
    """Whether a folder's listing shows it to be FrameFound's own storage:
    it holds one of the marker files a store is given (storage/stores.py
    `mark_store`, storage/worker_roots.py `write_marker`).

    A marker is always a file. A *folder* of the same name marks nothing; it
    is only a hidden folder, which is not walked. Going by the name alone,
    a folder called `.framefound-incoming` at the top of a library made a
    scan walk nothing, finish as completed and flag every file in the
    library missing. Raises OSError when an entry cannot be looked at."""
    return any(entry.name in STORE_MARKERS and entry.is_file() for entry in entries)


class FolderProblem(ValueError):
    """Why a folder of a library cannot be scanned. The message is a whole
    sentence for whoever named the folder: what is wrong, and what is there."""


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def find_folder(root: Path, folder: str, exclude_globs: Sequence[str] = ()) -> str:
    """`folder` (relative to `root`), spelled the way the disk spells it.

    A name typed into a setting or a chat is matched without regard to letter
    case, or to how an accented letter is composed, when that picks exactly
    one folder: "to sort" finds `To Sort`. An exact match always wins. What
    comes back is the disk's own spelling, because that is what the catalogue
    must hold: a Mac opens `to sort/clip.mp4` whatever the case, and rows
    saved under that spelling would be flagged missing by the next
    whole-library scan, which lists the folder as `To Sort`, and the same
    files catalogued a second time.

    Raises FolderProblem when the folder is not there, or is one the scanner
    leaves alone (hidden, excluded by the library's settings, FrameFound's
    own storage). Lists one directory per part of the path, so it blocks:
    call it from a thread.
    """
    try:
        parts = relative_folder(folder, "The folder").split("/")
    except ValueError as err:
        raise FolderProblem(f"{err}.") from None
    found: list[str] = []
    current = root
    for part in parts:
        where = f"'{'/'.join(found)}'" if found else "the library's top folder"
        # The same, to start a sentence with (a quoted name needs no capital).
        here = where if found else "The library's top folder"
        if part.startswith("."):
            raise FolderProblem(f"'{part}' is a hidden folder, and hidden folders are not scanned.")
        try:
            with os.scandir(current) as listing:
                entries = list(listing)
            names = sorted(
                entry.name
                for entry in entries
                if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
            )
            own_storage = holds_store_marker(entries)
        except OSError:
            raise FolderProblem(f"{here} cannot be listed right now.") from None
        if own_storage:
            raise FolderProblem(f"{here} is FrameFound's own storage, which is never catalogued.")
        if part in names:
            chosen = part
        else:
            alike = [name for name in names if _fold(name) == _fold(part)]
            if len(alike) > 1:
                raise FolderProblem(
                    f"'{part}' could be any of {', '.join(alike)} in {where}. "
                    "Give the exact spelling."
                )
            if not alike:
                shown = ", ".join(names[:MAX_FOLDERS_NAMED]) or "none"
                rest = len(names) - MAX_FOLDERS_NAMED
                more = f" and {rest} more" if rest > 0 else ""
                raise FolderProblem(f"No folder '{part}' in {where}. Folders there: {shown}{more}.")
            chosen = alike[0]
        found.append(chosen)
        current = current / chosen
    resolved = "/".join(found)
    # Each folder on the way down, as a whole scan meets them: it stops at
    # `Projects/Private` and never sees `Projects/Private/Shoot`, whose own
    # path matches no rule.
    globs = list(exclude_globs)
    for depth in range(1, len(found) + 1):
        if _excluded("/".join(found[:depth]), globs):
            raise FolderProblem(
                f"'{resolved}' is excluded by this library's settings, so it is not scanned."
            )
    # A marker is a file (`holds_store_marker`); a folder of that name is not one.
    try:
        own_storage = any((current / marker).is_file() for marker in STORE_MARKERS)
    except OSError:
        # Listed by its parent and not to be entered (no rights on the share,
        # or the share dropped just now). `is_file` passes that on, and
        # unguarded it ended the hot-folder pass for every library after
        # this one.
        raise FolderProblem(f"'{resolved}' cannot be read right now.") from None
    if own_storage:
        raise FolderProblem(f"'{resolved}' is FrameFound's own storage, which is never catalogued.")
    return resolved


async def folder_on_disk(library: Library, folder: str) -> str:
    """`find_folder` for a library, off the event loop."""
    return await anyio.to_thread.run_sync(
        find_folder, Path(library.root_path), folder, list(library.exclude_globs)
    )


async def unreachable(db: AsyncSession, library: Library) -> str | None:
    """Why this library's files cannot be read right now (the share is not
    mounted), or None when they can (storage/reachability.py)."""
    known = (
        await db.execute(
            select(func.count()).select_from(Asset).where(Asset.library_id == library.id)
        )
    ).scalar_one()
    return await anyio.to_thread.run_sync(unreachable_reason, Path(library.root_path), known)


def covers(scanning: str | None, wanted: str | None) -> bool:
    """Whether a scan of `scanning` reads everything a scan of `wanted`
    would. None is the whole library; folders are as the disk spells them."""
    if scanning is None:
        return True
    if wanted is None:
        return False
    return wanted == scanning or wanted.startswith(f"{scanning}/")


async def active_scans(db: AsyncSession, library_id: uuid.UUID | None = None) -> list[Scan]:
    """Scans waiting, under way or paused, oldest first: one library's, or
    every library's (the scanner runs them one at a time, whichever library
    they are of)."""
    query = select(Scan).where(Scan.status.in_(ACTIVE_STATUSES)).order_by(Scan.created_at)
    if library_id is not None:
        query = query.where(Scan.library_id == library_id)
    return list((await db.execute(query)).scalars().all())


async def active_scan_covering(
    db: AsyncSession, library_id: uuid.UUID, wanted: str | None
) -> Scan | None:
    """A scan of this library, waiting or under way, that already takes in
    `wanted` (None: the whole library). Asking for another would only make
    the scanner read the same folders twice."""
    active = await active_scans(db, library_id)
    return next((scan for scan in active if covers(scan.folder, wanted)), None)


def _walk(
    root: Path,
    include_exts: set[str],
    exclude_globs: list[str],
    unreadable: list[str] | None = None,
    start: str = "",
    announce: bool = True,
) -> Iterator[tuple[str, os.stat_result]]:
    """Yield (relative_posix_path, stat) for candidate files, depth-first,
    skipping hidden entries, excluded globs, and symlinked directories
    (symlinks could escape the validated root). Directories that cannot be
    listed are appended to `unreadable` as relative paths ('.' is the root).

    `start` walks one folder of the library (as `find_folder` spells it)
    instead of all of it; paths are still relative to `root`. `announce`
    off leaves the logging of an unreadable directory to the caller: the
    hot-folder pass walks every few minutes and says a thing once.
    """
    stack = [root / start if start else root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as listing:
                entries = list(listing)
            # FrameFound's own output (a data or proxy store somebody placed
            # inside a library's share) is never footage: seeing the marker
            # file in a folder's listing skips that folder and everything
            # under it.
            if holds_store_marker(entries):
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                rel = os.path.relpath(entry.path, root).replace(os.sep, "/")
                if _excluded(rel, exclude_globs):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif (
                    entry.is_file(follow_symlinks=False)
                    and extension_of(entry.name) in include_exts
                ):
                    try:
                        yield rel, entry.stat()
                    except OSError:
                        continue
        except OSError:
            if announce:
                log.warning("scan.dir_unreadable", path=str(current))
            if unreadable is not None:
                unreadable.append(os.path.relpath(current, root).replace(os.sep, "/"))
            continue


async def mark_library_unmounted(db: AsyncSession, library_id: uuid.UUID) -> int:
    result = await db.execute(
        update(Asset)
        .where(Asset.library_id == library_id, Asset.availability == "online")
        .values(availability="unmounted")
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def _index_new_file(
    db: AsyncSession,
    library: Library,
    root: Path,
    rel: str,
    st: os.stat_result,
    scan_time: datetime,
    rebound: list[uuid.UUID] | None = None,
) -> tuple[Asset | None, str]:
    """Insert a new asset — or re-bind a moved one (same size + partial hash,
    old path gone). Returns (asset needing processing | None, action).
    A re-bound row's id is added to `rebound`, for the caller to hand to
    `run_stages_given_up` once the row is saved.
    The action is "new", "moved", "damaged", "deferred" (could not be read
    just now), or "known": the catalogue turned out to hold this file at
    this path already, and nothing is to be done or queued.

    An empty file gets a row and nothing else (action "damaged"): there is
    nothing in it to hash or to process, and it is never looked up as a
    moved file. Every empty file has the same size and the same hash, so a
    match on those would hand one clip's transcripts and tags to another.
    """
    if st.st_size == 0:
        return None, await _catalogue_empty(db, library, rel, st, scan_time)
    abs_path = safe_join(root, rel)
    try:
        phash = await anyio.to_thread.run_sync(partial_hash, abs_path)
    except OSError:
        return None, "deferred"

    # Move detection is global, not per-library (ADR-0010). Media reorganised
    # across libraries, onto a different share, or restored onto new hardware
    # keeps its UUID — and therefore its transcripts, thumbnails, embeddings
    # and tags — instead of being discarded and rebuilt from scratch.
    matches = (
        (
            await db.execute(
                select(Asset).where(Asset.size_bytes == st.st_size, Asset.partial_hash == phash)
            )
        )
        .scalars()
        .all()
    )
    # A job that found this file where it was moved to can re-bind its row to
    # this very path while the hash above is being read (relocate.py), after
    # this scan took the path for one the catalogue does not hold. The row is
    # then already right. Looked for before any candidate is weighed: taken
    # for "a duplicate, its file is still there", it got a second row
    # inserted beside it, and a leftover row with the same bytes met first
    # was re-bound onto the path it holds. Either way the database refused
    # and the scan died there.
    for held in matches:
        if held.library_id == library.id and held.relative_path == rel:
            held.availability = "online"
            held.last_verified_at = scan_time
            return None, "known"

    # Prefer a candidate from this library: within one library the same bytes
    # at a vanished path is almost certainly the very same file.
    candidates = sorted(matches, key=lambda c: c.library_id != library.id)

    for candidate in candidates:
        old_root = root if candidate.library_id == library.id else None
        if old_root is None:
            source_library = await db.get(Library, candidate.library_id)
            if source_library is None:
                continue
            old_root = Path(source_library.root_path)
        try:
            old_abs = safe_join(old_root, candidate.relative_path)
        except PathValidationError:
            continue
        if old_abs.exists():
            continue  # still there — this is a genuine duplicate, not a move

        moved_libraries = candidate.library_id != library.id
        candidate.library_id = library.id
        candidate.relative_path = rel
        candidate.filename = Path(rel).name
        candidate.mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC)
        candidate.availability = "online"
        candidate.last_verified_at = scan_time
        if moved_libraries:
            log.info(
                "scan.moved_across_libraries",
                asset_id=str(candidate.id),
                into=library.name,
                path=rel,
            )
        if rebound is not None:
            rebound.append(candidate.id)
        return None, "moved"

    media_type = media_type_for(rel)
    if media_type is None:  # pragma: no cover - filtered by the walk already
        return None, "deferred"
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=Path(rel).name,
        extension=extension_of(rel),
        mime_type=guess_mime(rel),
        media_type=media_type,
        size_bytes=st.st_size,
        mtime=datetime.fromtimestamp(st.st_mtime, tz=UTC),
        partial_hash=phash,
        availability="online",
        processing_status="pending",
        last_verified_at=scan_time,
    )
    db.add(asset)
    await db.flush()
    return asset, "new"


async def run_stages_given_up(
    db: AsyncSession, asset_ids: Sequence[uuid.UUID], enqueue: Enqueue
) -> None:
    """Queue again the stages that gave up on files this scanner has just
    re-bound (relocate.py `run_stages_given_up`). A job that ran while its
    file was somewhere the catalogue did not know was skipped, and nothing
    else comes back for it: the row being put right is the moment to."""
    # Imported when used: relocate.py imports this module.
    from framefound.scanner import relocate

    await relocate.run_stages_given_up(db, asset_ids, enqueue)


def _damaged_status() -> str:
    # Imported when used, not at the top: the processing package registers
    # every Celery task as it loads, and its tasks import the scanner.
    from framefound.processing.integrity import DAMAGED_STATUS

    return DAMAGED_STATUS


async def _catalogue_empty(
    db: AsyncSession, library: Library, rel: str, st: os.stat_result, scan_time: datetime
) -> str:
    """Give an empty file its row, marked damaged, so it can be reported.
    Nothing is queued for it. Returns the action: "damaged", or "deferred"
    for a name FrameFound does not read."""
    media_type = media_type_for(rel)
    if media_type is None:
        return "deferred"
    db.add(
        Asset(
            library_id=library.id,
            relative_path=rel,
            filename=Path(rel).name,
            extension=extension_of(rel),
            mime_type=guess_mime(rel),
            media_type=media_type,
            size_bytes=0,
            mtime=datetime.fromtimestamp(st.st_mtime, tz=UTC),
            partial_hash=None,
            availability="online",
            processing_status=_damaged_status(),
            damaged=ZERO_LENGTH_REASON,
            last_verified_at=scan_time,
        )
    )
    await db.flush()
    log.warning("scan.zero_length", library=library.name, path=rel)
    return "damaged"


async def _apply_change(
    db: AsyncSession,
    root: Path,
    asset: Asset,
    st: os.stat_result,
    scan_time: datetime,
) -> Asset | None:
    """Bring a row up to date with a file whose size or date changed.
    Returns the asset, or None when the file could not be read just now.

    The caller queues it for processing unless `asset.damaged` is set: a
    file that is now empty is marked damaged here and has nothing to
    process. Any other content is new content, so an earlier verdict of
    damage is dropped with the old bytes and the file starts again as
    pending. That is how a clip that arrived empty becomes an ordinary one
    when it is copied again.
    """
    if st.st_size == 0:
        asset.partial_hash = None
        asset.damaged = ZERO_LENGTH_REASON
        asset.processing_status = _damaged_status()
        log.warning("scan.zero_length", asset_id=str(asset.id), path=asset.relative_path)
    else:
        abs_path = safe_join(root, asset.relative_path)
        try:
            asset.partial_hash = await anyio.to_thread.run_sync(partial_hash, abs_path)
        except OSError:
            return None
        asset.damaged = None
        asset.processing_status = "pending"
    asset.size_bytes = st.st_size
    asset.mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC)
    asset.content_hash = None  # stale; recomputed on demand
    # The old content's count: the probe sets a new one where it keeps one,
    # and a count left from a shorter file would cut the new one short.
    asset.frame_count = None
    asset.availability = "online"
    asset.last_verified_at = scan_time
    return asset


def _settled(st: os.stat_result, now_epoch: float, min_quiet_seconds: float) -> bool:
    """At rest, by the rule for its kind: an empty file is given far longer,
    because only time tells a placeholder from a failed copy (stability.py)."""
    if st.st_size == 0:
        return empty_and_abandoned(st.st_size, st.st_mtime, now_epoch)
    return looks_at_rest(st.st_size, st.st_mtime, now_epoch, min_quiet_seconds)


async def _proxies_under(db: AsyncSession, library: Library, folder: str) -> list[Asset]:
    """What the pairing pass checks after a scan of one folder: the
    proxy-shaped videos under it and the rows already paired there. A proxy
    sits beside its original, so both are inside what was walked."""
    rows = (
        (
            await db.execute(
                select(Asset).where(
                    Asset.library_id == library.id,
                    Asset.media_type == "video",
                    # Exact on both databases: a bare LIKE ignores capitals
                    # on SQLite and not on PostgreSQL (media/folders.py).
                    *folders.under(folder),
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        row
        for row in rows
        if row.proxy_of_id is not None or is_proxy_path(row.relative_path, library)
    ]


async def _give_way(
    db: AsyncSession, scan: Scan, library: Library, between_batches: BetweenBatches | None
) -> None:
    """Let the scanner's loop do its short, regular work before the next
    batch. A failure there must not cost the scan: it is logged, whatever it
    left half-done is rolled back, and the scan goes on. Nothing of the scan
    itself is unsaved at this point (each batch commits as it ends)."""
    if between_batches is None:
        return
    try:
        await between_batches()
    except Exception:
        log.warning("scan.between_batches_failed", library=library.name, exc_info=True)
        await db.rollback()
        # A rollback expires every row the session holds; these two are read
        # for the rest of the scan.
        await db.refresh(scan)
        await db.refresh(library)


async def _await_while_paused(
    db: AsyncSession,
    scan: Scan,
    library: Library,
    between_batches: BetweenBatches | None = None,
) -> str:
    """Block while paused; return the current status once actionable."""
    while True:
        await _give_way(db, scan, library, between_batches)
        await db.commit()
        await db.refresh(scan)
        if scan.status != "paused":
            return scan.status
        await anyio.sleep(PAUSE_POLL_SECONDS)


async def _name_too_fresh(deferred: Deferred, rels: Sequence[str], library: Library) -> None:
    """Tell the scan's caller of the files a batch left out for having just
    changed. From a thread: what the scanner does with a name is look at the
    file on the share. A name the caller could not take is logged and the
    rest are still told; none of it costs the scan, which has nothing
    unsaved at this point."""

    def tell() -> int:
        failed = 0
        for rel in rels:
            try:
                deferred(rel)
            except Exception:
                failed += 1
        return failed

    failed = await anyio.to_thread.run_sync(tell)
    if failed:
        log.warning(
            "scan.too_fresh_not_handed_on", library=library.name, files=failed, of=len(rels)
        )


async def _fail(db: AsyncSession, scan: Scan, error: str) -> None:
    scan.status = "failed"
    scan.error = error[:500]
    scan.finished_at = _now()
    await db.commit()


async def run_scan(
    db: AsyncSession,
    scan: Scan,
    library: Library,
    enqueue: Enqueue,
    *,
    batch_size: int = BATCH_SIZE,
    min_quiet_seconds: float = 60.0,
    between_batches: BetweenBatches | None = None,
    deferred: Deferred | None = None,
) -> None:
    """Execute one scan/reconciliation over a library, or over one folder of
    it (`scan.folder`). Safe to re-run.

    `deferred` is told each file the scan left out because it changed within
    the last `min_quiet_seconds` (an empty one: the last five minutes) and
    may still be being copied. A scan looks once, so by itself it can only
    count such a file and leave it for the next scan, which for a folder
    somebody asked for is the scheduled one, hours away. The scanner passes a
    function that puts the file in the watch queue, whose two looks take it
    in once it has stopped changing. Called from a thread, after each batch
    is saved.

    `between_batches` is awaited before every batch, and every two seconds
    while the scan is paused. The scanner has one loop, and a scan of a large
    share holds it for as long as the walk takes; without this, footage
    copied into a hot folder during a whole-library scan waited for the scan
    to end before anyone looked at it. It shares this scan's session, so it
    runs between the scan's own commits and never beside them.
    """
    root = Path(library.root_path)
    scan.started_at = _now()
    scan.status = "running"
    await db.commit()

    reason = await unreachable(db, library)
    if reason is not None:
        if scan.folder is not None:
            # Marking a library unmounted, and bringing it back when the
            # share returns, is the whole-library scan's job: the schedule
            # retries that one, and nothing retries this.
            await _fail(db, scan, f"{reason} Nothing was changed.")
            log.warning(
                "scan.folder_unreachable", library=library.name, folder=scan.folder, reason=reason
            )
            return
        affected = await mark_library_unmounted(db, library.id)
        await _fail(db, scan, f"{reason} Existing entries were kept.")
        log.warning("scan.unmounted", library=library.name, assets_flagged=affected, reason=reason)
        return

    exclude_globs = list(library.exclude_globs)
    folder: str | None = None
    if scan.folder is not None:
        try:
            folder = await folder_on_disk(library, scan.folder)
        except FolderProblem as problem:
            # Not there is not the same as emptied: nothing under it is
            # flagged missing on the strength of a folder name.
            await _fail(db, scan, f"{problem} Nothing was changed.")
            log.warning(
                "scan.folder_refused", library=library.name, folder=scan.folder, reason=str(problem)
            )
            return
        scan.folder = folder  # as the disk spells it, which is what was walked

    unreadable: list[str] = []
    walker = _walk(root, include_extensions(library), exclude_globs, unreadable, start=folder or "")
    scan_time = scan.started_at
    to_enqueue: list[uuid.UUID] = []
    rebound: list[uuid.UUID] = []

    while True:
        status = await _await_while_paused(db, scan, library, between_batches)
        if status == "cancelled":
            scan.finished_at = _now()
            await db.commit()
            log.info("scan.cancelled", library=library.name)
            return

        batch = await anyio.to_thread.run_sync(lambda: list(islice(walker, batch_size)))
        if not batch:
            break

        rels = [rel for rel, _ in batch]
        existing_rows = (
            await db.execute(
                select(Asset).where(Asset.library_id == library.id, Asset.relative_path.in_(rels))
            )
        ).scalars()
        existing = {a.relative_path: a for a in existing_rows}
        now_epoch = time.time()
        too_fresh: list[str] = []

        for rel, st in batch:
            scan.files_seen += 1
            asset = existing.get(rel)
            if asset is None:
                if not _settled(st, now_epoch, min_quiet_seconds):
                    scan.files_deferred += 1
                    too_fresh.append(rel)
                    continue
                new_asset, action = await _index_new_file(
                    db, library, root, rel, st, scan_time, rebound
                )
                if action in ("new", "damaged"):
                    scan.files_new += 1
                elif action == "moved":
                    scan.files_moved += 1
                elif action != "known":  # known: seen, and nothing else
                    scan.files_deferred += 1
                if new_asset is not None and not is_proxy_path(rel, library):
                    # Editing proxies wait for the pairing pass at the end:
                    # their original may be in a later batch, and a proxy
                    # queued now would be transcribed and embedded before
                    # anyone knew it was one.
                    to_enqueue.append(new_asset.id)
            else:
                if differs(asset.size_bytes, asset.mtime, st.st_size, st.st_mtime):
                    if not _settled(st, now_epoch, min_quiet_seconds):
                        scan.files_deferred += 1
                        too_fresh.append(rel)
                        # Seen, on disk: without this the missing check at
                        # the end marked a file being copied over as gone.
                        asset.last_verified_at = scan_time
                        continue
                    updated = await _apply_change(db, root, asset, st, scan_time)
                    if updated is None:
                        scan.files_deferred += 1
                        asset.last_verified_at = scan_time
                    else:
                        scan.files_changed += 1
                        if updated.damaged is not None:
                            pass  # now empty: reported, and nothing to process
                        elif updated.proxy_of_id is not None:
                            updated.processing_status = PAIRED_PROXY_STATUS
                        elif not is_proxy_path(rel, library):
                            to_enqueue.append(updated.id)
                else:
                    asset.last_verified_at = scan_time
                    if asset.availability != "online":
                        asset.availability = "online"

        await db.commit()  # progress counters + batch rows become visible
        for asset_id in to_enqueue:
            enqueue(asset_id)
        to_enqueue.clear()
        if rebound:
            await run_stages_given_up(db, rebound, enqueue)
            rebound.clear()
        if deferred is not None and too_fresh:
            await _name_too_fresh(deferred, too_fresh, library)

    # Anything online that this scan never touched is gone from disk: flag,
    # never delete — the catalog survives NAS hiccups and human mistakes.
    # Except beneath a directory the walk could not list: its files were not
    # seen, which is not the same as not being there.
    if "." in unreadable or len(unreadable) > MAX_UNREADABLE_EXCLUSIONS:
        scan.files_missing = 0
        log.warning(
            "scan.missing_check_skipped", library=library.name, unreadable_dirs=len(unreadable)
        )
    else:
        conditions = [
            Asset.library_id == library.id,
            Asset.availability == "online",
            (Asset.last_verified_at.is_(None)) | (Asset.last_verified_at < scan_time),
        ]
        # Folders are compared exactly (`folders.under`), so `To Sort` and
        # `to sort` are two folders here as they are on the share. A bare
        # LIKE ignores capitals on SQLite, which the tests run on, and not on
        # PostgreSQL: a scan of `To Sort` flagged `to sort` missing in the
        # tests and not in production.
        if folder is not None:
            # Only what was walked: a file outside the folder was not looked
            # for, which is not the same as not being there.
            conditions.extend(folders.under(folder))
        for prefix in unreadable:
            conditions.append(~and_(*folders.under(prefix)))
        missing = await db.execute(update(Asset).where(*conditions).values(availability="missing"))
        scan.files_missing = int(missing.rowcount or 0)  # type: ignore[attr-defined]
    # After the missing check, so an original deleted since the last scan has
    # already been flagged and releases its proxy back into the catalogue.
    await db.commit()
    plan, pairing_queue = await reconcile_proxies(
        db, library, None if folder is None else await _proxies_under(db, library, folder)
    )
    for asset_id in pairing_queue:
        to_enqueue.append(asset_id)
    if plan.changes:
        log.info(
            "scan.proxies", library=library.name, paired=len(plan.link), released=len(plan.unlink)
        )
    scan.status = "completed"
    scan.finished_at = _now()
    if folder is None:
        # The schedule counts from the last whole-library scan. A scan of
        # one folder must not push that back: every "scan To Sort now" would
        # otherwise buy the rest of the share another whole interval unread.
        library.last_scan_at = scan.finished_at
    await db.commit()
    for asset_id in to_enqueue:
        enqueue(asset_id)
    log.info(
        "scan.completed",
        library=library.name,
        folder=folder,
        seen=scan.files_seen,
        new=scan.files_new,
        changed=scan.files_changed,
        moved=scan.files_moved,
        missing=scan.files_missing,
        deferred=scan.files_deferred,
    )
