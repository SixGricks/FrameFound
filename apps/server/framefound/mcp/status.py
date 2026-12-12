"""MCP tools about what processing is doing: `processing_status`.

Two things the connector could not say before this. In November every
transcription was failing and the only sign was a list on the Processing
page. On Dec 10 Claude sorted 142 new files without being able to see which
had arrived, which still waited for a proxy or a transcript, or that one of
them (MVI_5243) had come over as 0 bytes; twice it asked the person at the
keyboard to press Scan now and then waited, blind.

`processing_status` is that page as one short answer, for everything, one
library, or one folder of it: files by state, what is still to do, what the
queues hold, any stage that is failing with its error and fix, damaged
files with the reason, the last scan, and the newest arrivals with what
each still waits for.

It reads the catalogue and the job history: no file is opened and no
folder is walked, so the counts are the same while a share is down. One
thing is asked of the disk, because the catalogue cannot know it: whether
each library's folder can be read at all. While a share is not mounted the
hot-folder pass skips that library, and "new files are picked up within
minutes" would be a promise nothing keeps; the answer says the library
cannot be read instead. That look is one directory entry, off the event
loop, and is given up after `SHARE_CHECK_S` seconds, because a dead SMB
mount can hold a `stat` for a minute. What the tool cannot count cheaply
and honestly it says it has not counted.

**Size.** The answer aims at 2 KB: a fix several failing stages share is
given once (processing/health.py), arrivals are grouped under what they
wait for, and the list of arrivals stops where the answer would pass its
budget, with a last line saying how many were left out and how to ask.
"""

import asyncio
import threading
import uuid
from collections.abc import Iterable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from sqlalchemy import case, exists, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.config import get_settings
from framefound.db.models import Asset, Derivative, Job, Library, Scan, Transcript, catalogued
from framefound.mcp import compact
from framefound.mcp.auth import open_session, principal
from framefound.media import folders
from framefound.processing import health
from framefound.processing.derivatives import is_sound_only
from framefound.storage.reachability import unreachable_reason

DEFAULT_ARRIVALS = 10
MAX_ARRIVALS = 50
# The whole answer, in bytes of UTF-8: this much at the default `limit`,
# more for each arrival asked for beyond it, and never past the ceiling.
# Only the list of arrivals is cut to fit; the rest is bounded by its own
# counts (nine stages, DAMAGED_SHOWN, LIBRARIES_SHOWN).
ANSWER_BYTES = 2000
ANSWER_BYTES_MAX = 4000
BYTES_AN_ARRIVAL = 64
# How long a library's share is given to say whether it can be read.
SHARE_CHECK_S = 2.0
# The answer is meant to stay near 2 KB: the rest are counted, and the
# Processing page lists them.
DAMAGED_SHOWN = 5
LIBRARIES_SHOWN = 6
FOLDERS_SHOWN = 12
NAME_CHARS = 56
ACTIVE_SCAN = ("pending", "running", "paused")
# A job row still "running" after this long is one whose worker died; the
# scanner closes those out (ORPHAN_JOB_AGE in scanner/__main__.py), and
# until it has they are not work in progress.
RUNNING_MAX_AGE = timedelta(hours=6)

# The queues, as the Processing page's tiles name them.
QUEUE_WORDS = {
    "metadata": "reading details",
    "visuals": "thumbnails",
    "frames": "frames and motion",
    "vision": "visual analysis",
    "transcribe": "transcription",
    "media": "proxies",
    "exports": "exports",
    "default": "legacy queue",
    "local_ai": "local AI",
}
TASK_WORDS = {
    "extract_metadata": "reading details",
    "generate_derivatives": "thumbnails",
    "generate_proxy": "proxy",
    "sample_frames": "frames",
    "embed_frames": "visual index",
    "transcribe_asset": "transcription",
    "analyze_motion": "shot motion",
    "describe_shots": "shot description",
    "verify_content_hash": "fingerprint",
}
SCAN_ENDINGS = {"completed": "finished", "failed": "failed", "cancelled": "was cancelled"}


@dataclass(frozen=True)
class _Scope:
    library: Library | None  # None: every library
    folder: str  # inside the library; "" is all of it
    where: tuple[Any, ...]  # the conditions on Asset that mean "in scope"

    @property
    def title(self) -> str:
        if self.library is None:
            return "All libraries"
        return f"{self.library.name} / {self.folder}" if self.folder else self.library.name


def _utc(when: datetime) -> datetime:
    """SQLite hands a stored time back without its zone; it was UTC."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _ago(now: datetime, when: datetime | None) -> str:
    if when is None:
        return "at an unknown time"
    seconds = (now - _utc(when)).total_seconds()
    if seconds < 60:
        return "under a minute ago"
    if seconds < 90 * 60:
        return f"{int(seconds // 60)} min ago"
    if seconds < 48 * 3600:
        return f"{int(seconds // 3600)} h ago"
    return f"on {_utc(when):%Y-%m-%d}"


def _size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _count(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _every(minutes: int) -> str:
    return f"{minutes // 60} h" if minutes % 60 == 0 else f"{minutes} min"


def _shorten(text: str, limit: int = NAME_CHARS) -> str:
    """`text` with its middle taken out when it is long: the top folder and
    the file name are the parts that identify a path."""
    if len(text) <= limit:
        return text
    head = (limit - 1) // 3
    return text[:head] + "…" + text[-(limit - 1 - head) :]


# --- which files ---------------------------------------------------------------


async def _folders_inside(db: AsyncSession, library: Library, parent: str) -> list[str]:
    """The folders directly inside `parent` that the catalogue holds files
    under, by name."""
    name = folders.child_name(parent, db.get_bind().dialect.name)
    inside = (
        select(name.label("name"))
        .where(Asset.library_id == library.id, catalogued(), *folders.under(parent))
        .subquery()
    )
    rows = await db.execute(
        select(inside.c.name)
        .where(inside.c.name != "")
        .group_by(inside.c.name)
        .order_by(inside.c.name)
        .limit(FOLDERS_SHOWN + 1)
    )
    return [str(row[0]) for row in rows]


async def _holds(db: AsyncSession, library: Library, folder: str) -> bool:
    found = await db.execute(
        select(Asset.id).where(Asset.library_id == library.id, *folders.under(folder)).limit(1)
    )
    return found.first() is not None


async def _folder(db: AsyncSession, library: Library, asked: str) -> str:
    """`asked` as the catalogue spells it, or a ToolError saying what is
    there instead.

    The catalogue is the only thing asked: a folder is known by the files
    indexed under it. One exception, because it is the folder this tool is
    most asked about: a hot folder such as To Sort is empty between shoots,
    and "nothing here yet" is the true answer for it, not "no such folder".
    """
    try:
        wanted = folders.clean_folder(asked)
    except folders.FolderError as err:
        raise ToolError(
            f"{err} Give the folder's path from the top of {library.name}, such as "
            '"To Sort", or leave `folder` out for the whole library.'
        ) from None
    if not wanted or await _holds(db, library, wanted):
        return wanted
    # The same folder with other capitals: "to sort" for "To Sort".
    prefix = wanted + "/"
    spellings = [
        str(row[0])[:-1]
        for row in await db.execute(
            select(func.substr(Asset.relative_path, 1, len(prefix)))
            .where(
                Asset.library_id == library.id,
                func.lower(func.substr(Asset.relative_path, 1, len(prefix))) == prefix.lower(),
            )
            .distinct()
            .limit(3)
        )
    ]
    if len(spellings) == 1:
        return spellings[0]
    if spellings:
        raise ToolError(
            f"{library.name} has more than one folder spelled like {wanted!r}: "
            f"{', '.join(spellings)}. Ask again with one of them exactly."
        )
    for hot in library.hot_folders or []:
        if wanted.lower() == hot.lower() or wanted.lower().startswith(hot.lower() + "/"):
            return hot + wanted[len(hot) :]

    # Say what is there, at the deepest folder of the path that exists.
    parents = [path for _name, path in folders.crumbs(wanted)][:-1]
    parent = ""
    for candidate in reversed(parents):
        if await _holds(db, library, candidate):
            parent = candidate
            break
    names = await _folders_inside(db, library, parent)
    where = f'Inside "{parent}"' if parent else f"At the top of {library.name}"
    listed = ", ".join(names[:FOLDERS_SHOWN]) + (" and more" if len(names) > FOLDERS_SHOWN else "")
    raise ToolError(
        f"Nothing is catalogued under {wanted!r} in {library.name}. "
        f"{where} there {'are' if names else 'is'}: {listed or 'nothing catalogued yet'}. "
        "Give the folder's path from the top of the library, or leave `folder` out. "
        "A folder that was only just made is not catalogued until it is scanned "
        "(the scan tool reads one folder now)."
    )


async def _scope(db: AsyncSession, library: str | None, folder: str | None) -> _Scope:
    from framefound.mcp.server import _libraries, _library_id

    try:
        library_id = await _library_id(db, library)
    except ToolError as err:
        raise ToolError(
            f"{err}. Ask again with one of those names, or leave `library` out for all of them."
        ) from None
    asked = (folder or "").strip("/")
    if library_id is None:
        if asked:
            names = ", ".join(sorted(lib.name for lib in (await _libraries(db)).values()))
            raise ToolError(
                f"A folder is a path inside one library, so say which library {asked!r} "
                f"is in: processing_status(library=..., folder=...). Libraries: {names or 'none'}"
            )
        return _Scope(None, "", (catalogued(),))
    found = await db.get(Library, library_id)
    if found is None:  # deleted between the two reads
        raise ToolError(f"The library {library!r} is no longer there. overview lists them.")
    spelled = await _folder(db, found, folder or "")
    return _Scope(
        found, spelled, (catalogued(), Asset.library_id == found.id, *folders.under(spelled))
    )


# --- what to say about them ----------------------------------------------------


async def _states(db: AsyncSession, scope: _Scope) -> str:
    """How many files, and in which states: `150 files: 148 ready, 1 damaged,
    1 pending; 2 of them offline (...)`."""
    rows = (
        await db.execute(
            select(Asset.processing_status, Asset.availability, func.count())
            .where(*scope.where)
            .group_by(Asset.processing_status, Asset.availability)
        )
    ).all()
    by_status: dict[str, int] = {}
    offline = 0
    for status, availability, count in rows:
        by_status[status] = by_status.get(status, 0) + int(count)
        if availability != "online":
            offline += int(count)
    total = sum(by_status.values())
    if not total:
        return "no files catalogued"
    states = ", ".join(
        f"{count:,} {status.replace('_', ' ')}"
        for status, count in sorted(by_status.items(), key=lambda item: (-item[1], item[0]))
    )
    away = f"; {offline:,} of them offline (missing, or their share is away)" if offline else ""
    return f"{total:,} file{'' if total == 1 else 's'}: {states}{away}"


def _made(kind: str, status: str = "ready") -> Any:
    return exists().where(
        Derivative.asset_id == Asset.id, Derivative.kind == kind, Derivative.status == status
    )


async def _still_to_do(db: AsyncSession, scope: _Scope) -> str:
    """What the files already read still wait for, where one cheap query
    can say so truthfully. The tests are the scanner's sweeps' own
    (scanner/__main__.py) and the transcript requeue's: no ready proxy, no
    transcript row, a proxy and no motion track.
    """
    usable = (
        *scope.where,
        Asset.availability == "online",
        Asset.processing_status == "ready",
        Library.enabled.is_(True),
    )

    async def count(*conditions: Any, flagged: Any) -> tuple[int, int]:
        row = (
            await db.execute(
                select(func.count(), func.coalesce(func.sum(case((flagged, 1), else_=0)), 0))
                .select_from(Asset)
                .join(Library, Library.id == Asset.library_id)
                .where(*usable, *conditions)
            )
        ).one()
        return int(row[0]), int(row[1])

    video = Asset.media_type == "video"
    proxies, proxies_failed = await count(
        video,
        Library.generate_proxies.is_(True),
        ~_made("proxy"),
        flagged=_made("proxy", "failed"),
    )
    transcripts, transcripts_failed = await count(
        or_(Asset.media_type == "audio", Asset.audio_codec.is_not(None)),
        Library.transcribe_enabled.is_(True),
        ~exists().where(Transcript.asset_id == Asset.id),
        flagged=exists().where(
            Job.task_name == "transcribe_asset",
            Job.asset_id == Asset.id,
            Job.status == "failed",
        ),
    )
    shots, _ = await count(video, _made("proxy"), ~_made("motion"), flagged=false())

    def part(count: str, failed: int, how: str) -> str:
        return count + (f" ({failed:,} {how})" if failed else "")

    return (
        "Still to do, of the files already read: "
        + ", ".join(
            (
                part(_count(proxies, "proxy", "proxies"), proxies_failed, "failed last time"),
                part(
                    _count(transcripts, "transcript", "transcripts"),
                    transcripts_failed,
                    "failed before",
                ),
                _count(shots, "shot analysis", "shot analyses"),
            )
        )
        + "; thumbnails, frames and the visual index are not counted."
    )


async def _queues(db: AsyncSession, scope: _Scope, now: datetime) -> str:
    from framefound.api.v1.system import queue_depths

    depths = await queue_depths(db, get_settings())
    if any(depth < 0 for depth in depths.values()):
        waiting = "Queues: the broker could not be reached, so what is waiting is not known."
    else:
        busy = [
            f"{QUEUE_WORDS.get(name, name)} {depth:,}" for name, depth in depths.items() if depth
        ]
        waiting = f"Queues, all libraries: {', '.join(busy) if busy else 'nothing waiting'}."

    running = (
        select(Job.task_name, func.count())
        .where(Job.status == "running", Job.started_at > now - RUNNING_MAX_AGE)
        .group_by(Job.task_name)
    )
    if scope.library is not None:
        running = running.join(Asset, Asset.id == Job.asset_id).where(*scope.where)
    at_work = [
        f"{TASK_WORDS.get(task, task.replace('_', ' '))} {int(count):,}"
        for task, count in sorted((await db.execute(running)).all(), key=lambda row: str(row[0]))
    ]
    return (
        f"{waiting} Running now{'' if scope.library is None else ' here'}: "
        + (", ".join(at_work) if at_work else "nothing")
        + "."
    )


async def _damaged(
    db: AsyncSession, scope: _Scope, libraries: dict[uuid.UUID, Library]
) -> tuple[list[str], set[uuid.UUID]]:
    """The damaged files, newest first, and the ids of the ones listed.

    Not one that has since been deleted or moved away: a scan marks its row
    missing and leaves the reason on it, and it would be reported for good
    (the same rule as the Processing page, api/v1/system.py). A file whose
    share is away is still listed."""
    damaged = (*scope.where, Asset.damaged.is_not(None), Asset.availability != "missing")
    total = int(
        (await db.execute(select(func.count()).select_from(Asset).where(*damaged))).scalar_one()
    )
    if not total:
        return [], set()
    shown = (
        (
            await db.execute(
                select(Asset)
                .where(*damaged)
                .order_by(Asset.first_indexed_at.desc(), Asset.id)
                .limit(DAMAGED_SHOWN)
            )
        )
        .scalars()
        .all()
    )
    lines = [
        f"Damaged: {_count(total, 'file', 'files')}, not processed. "
        "A fresh copy over the same name is read again by itself."
    ]
    lines += [
        f"  {compact.short_id(asset.id)} {_shorten(_name(asset, scope, libraries))}: "
        f"{asset.damaged} ({_size(asset.size_bytes)})"
        for asset in shown
    ]
    if total > len(shown):
        lines.append(f"  and {total - len(shown):,} more: the Processing page lists them.")
    return lines, {uuid.UUID(str(asset.id)) for asset in shown}


def _name(asset: Asset, scope: _Scope, libraries: dict[uuid.UUID, Library] | None = None) -> str:
    """The file as a path from the top of what was asked about."""
    if scope.library is None:
        library = (libraries or {}).get(asset.library_id)
        return f"{library.name}: {asset.relative_path}" if library else asset.relative_path
    if scope.folder:
        return asset.relative_path[len(scope.folder) + 1 :]
    return asset.relative_path


def _scan_words(scan: Scan) -> str:
    return f"of {scan.folder}" if scan.folder else "of the whole library"


# The looks under way, by library folder. A look at a dead mount can block
# for a long time; a second question about the same folder waits on the
# same look, so at most one thread a library is ever held up.
_share_looks: dict[str, "Future[str | None]"] = {}


def _look_at_share(root: str, known: int) -> "Future[str | None]":
    """`unreachable_reason` for `root`, started in a thread of its own that
    nothing waits for at exit."""
    under_way = _share_looks.get(root)
    if under_way is not None and not under_way.done():
        return under_way
    look: Future[str | None] = Future()
    look.set_running_or_notify_cancel()

    def run() -> None:
        try:
            look.set_result(unreachable_reason(Path(root), known))
        except BaseException as err:  # the answer must arrive, whatever it is
            look.set_exception(err)

    _share_looks[root] = look
    threading.Thread(target=run, name="share-check", daemon=True).start()
    return look


async def _unreadable(db: AsyncSession, chosen: Sequence[Library]) -> dict[uuid.UUID, str]:
    """For each of `chosen` whose files cannot be read right now, the
    sentence that says so. The test is the scanner's own (an absent folder,
    or an empty one the catalogue holds files from: storage/reachability.py),
    for every library at once and for `SHARE_CHECK_S` seconds at most.
    """
    asked = [library for library in chosen if library.enabled]
    if not asked:
        return {}
    known = {
        uuid.UUID(str(library_id)): int(count)
        for library_id, count in await db.execute(
            select(Asset.library_id, func.count())
            .where(Asset.library_id.in_([library.id for library in asked]))
            .group_by(Asset.library_id)
        )
    }
    looks = {
        library.id: _look_at_share(library.root_path, known.get(library.id, 0)) for library in asked
    }
    loop = asyncio.get_running_loop()
    deadline = loop.time() + SHARE_CHECK_S
    while not all(look.done() for look in looks.values()) and loop.time() < deadline:
        await asyncio.sleep(0.01)
    said: dict[uuid.UUID, str] = {}
    for library in asked:
        look = looks[library.id]
        if not look.done():
            said[library.id] = (
                f"{library.name} could not be checked: its share did not answer within "
                f"{SHARE_CHECK_S:g} seconds. Nothing new is picked up while the share "
                "is not answering; check that it is mounted on the server."
            )
            continue
        reason = None if look.exception() is not None else look.result()
        if reason:
            said[library.id] = (
                f"{library.name} cannot be read right now: {reason.replace(' — ', ': ')} "
                "Nothing new is picked up until the share is mounted on the server."
            )
    return said


async def unreadable_lines(db: AsyncSession, libraries: Iterable[Library]) -> list[str]:
    """A line for each library (the first `LIBRARIES_SHOWN` by name) whose
    share is not mounted, for `overview`'s `health`: the same sentence
    `processing_status` gives in place of its hot-folder promise."""
    chosen = sorted(libraries, key=lambda lib: lib.name.lower())[:LIBRARIES_SHOWN]
    said = await _unreadable(db, chosen)
    return [said[library.id] for library in chosen if library.id in said]


async def _scans(
    db: AsyncSession, scope: _Scope, libraries: dict[uuid.UUID, Library], now: datetime
) -> list[str]:
    """One line a library: its last scan, whether one is waiting or
    running, and where new files get in without one, or that the library
    cannot be read and nothing gets in at all."""
    if scope.library is not None:
        chosen = [scope.library]
    else:
        chosen = sorted(libraries.values(), key=lambda lib: lib.name.lower())
    unreadable = await _unreadable(db, chosen[:LIBRARIES_SHOWN])
    lines = []
    for library in chosen[:LIBRARIES_SHOWN]:
        if not library.enabled:
            lines.append(f"{library.name} is switched off: nothing scans it.")
            continue
        active = (
            (
                await db.execute(
                    select(Scan)
                    .where(Scan.library_id == library.id, Scan.status.in_(ACTIVE_SCAN))
                    .order_by(Scan.created_at)
                )
            )
            .scalars()
            .all()
        )
        last = (
            await db.execute(
                select(Scan)
                .where(Scan.library_id == library.id, Scan.status.not_in(ACTIVE_SCAN))
                .order_by(Scan.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if last is None:
            before = "never scanned"
        else:
            before = (
                f"last scan ({_scan_words(last)}) "
                f"{SCAN_ENDINGS.get(last.status, last.status)} "
                f"{_ago(now, last.finished_at or last.created_at)}"
            )
            if last.status == "failed":
                before += f": {last.error or 'no reason recorded'}"
            else:
                before += (
                    f": {last.files_seen:,} seen, {last.files_new:,} new, "
                    f"{last.files_missing:,} missing"
                )
                if last.files_deferred:
                    before += f", {last.files_deferred:,} too fresh and being watched"
        if not active:
            current = "none waiting or running"
        else:
            states = {"pending": "is waiting to start", "paused": "is paused"}
            first = active[0]
            current = f"a scan {_scan_words(first)} {states.get(first.status, 'is running')}"
            if first.status == "running":
                current += f" ({first.files_seen:,} seen so far)"
            if len(active) > 1:
                current += f", {len(active) - 1} more behind it"
        if library.id in unreadable:
            lines.append(f"{library.name}: {before}; {current}. {unreadable[library.id]}")
            continue
        hot = [name for name in (library.hot_folders or []) if name]
        if scope.library is None:
            # A line for every library has to stay short; asked about one
            # library, the answer spells out what its hot folders mean.
            lines.append(
                f"{library.name}: {before}; {current}; hot folders: {', '.join(hot) or 'none'}."
            )
            continue
        arrive = (
            f"New files in {', '.join(hot)} are picked up within minutes without a scan"
            if hot
            else "No hot folder is set, so new files wait for a scan"
        )
        if library.scan_interval_minutes:
            arrive += (
                f"; the whole library is scanned every {_every(library.scan_interval_minutes)}"
            )
        else:
            arrive += "; no scan is scheduled"
        lines.append(f"{library.name}: {before}; {current}. {arrive}.")
    if len(chosen) > LIBRARIES_SHOWN:
        lines.append(f"{len(chosen) - LIBRARIES_SHOWN} more libraries: ask for one by name.")
    return lines


def _waits(asset: Asset, library: Library | None, made: dict[str, str], heard: bool) -> str:
    """What one file still waits for: being read at all, or else thumbnail,
    proxy, transcript and shot analysis, the four the catalogue can tell
    apart for one file."""
    if asset.damaged:
        return "damaged"
    status = asset.processing_status
    if asset.availability != "online":
        return f"{status.replace('_', ' ')}, file {asset.availability}"
    if status == "pending":
        return "waits to be read"
    if status == "processing":
        return "being read now"
    if status != "ready":
        return status.replace("_", " ")
    waits: list[str] = []

    def want(kind: str, word: str) -> None:
        state = made.get(kind)
        if state != "ready":
            waits.append(f"{word} (failed)" if state == "failed" else word)

    video = asset.media_type == "video"
    # A voice memo saved as .mp4: sound under a video's name. It gets a
    # waveform and never a thumbnail (processing/derivatives.py).
    sound_only = is_sound_only(asset)
    proxies = bool(library and library.generate_proxies) or "proxy" in made
    if asset.media_type == "image" or (video and not sound_only):
        want("thumbnail", "thumbnail")
    if video and proxies:
        want("proxy", "proxy")
    has_audio = asset.media_type == "audio" or asset.audio_codec is not None
    if has_audio and library is not None and library.transcribe_enabled and not heard:
        waits.append("transcript")
    if video and proxies:
        want("motion", "shot analysis")
    return "waits for " + (", ".join(waits) if waits else "nothing")


async def _arrivals(
    db: AsyncSession,
    scope: _Scope,
    libraries: dict[uuid.UUID, Library],
    limit: int,
    now: datetime,
    explained: set[uuid.UUID],
) -> list[tuple[str, list[str]]]:
    """The newest files, grouped by what they still wait for: a heading
    and a line a file, newest first within a group, the groups in the
    order of their newest file. Files copied in together are mostly in one
    state, and saying it once over them rather than on every line is what
    keeps ten arrivals to a few hundred bytes. A damaged file's reason is
    on its line only when the Damaged block above did not list it
    (`explained`), so no reason is printed twice."""
    newest: Sequence[Asset] = (
        (
            await db.execute(
                select(Asset)
                .where(*scope.where)
                .order_by(Asset.first_indexed_at.desc(), Asset.id)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not newest:
        return []
    ids = [asset.id for asset in newest]
    made: dict[uuid.UUID, dict[str, str]] = {}
    for asset_id, kind, status in await db.execute(
        select(Derivative.asset_id, Derivative.kind, Derivative.status).where(
            Derivative.asset_id.in_(ids)
        )
    ):
        made.setdefault(uuid.UUID(str(asset_id)), {})[str(kind)] = str(status)
    heard = {
        uuid.UUID(str(asset_id))
        for (asset_id,) in await db.execute(
            select(Transcript.asset_id).where(Transcript.asset_id.in_(ids))
        )
    }
    groups: dict[str, list[str]] = {}
    for asset in newest:
        library = libraries.get(asset.library_id)
        state = _waits(asset, library, made.get(asset.id, {}), asset.id in heard)
        line = (
            f"  {compact.short_id(asset.id)} {_shorten(_name(asset, scope, libraries))} | "
            f"{_ago(now, asset.first_indexed_at)}"
        )
        if asset.damaged and asset.id not in explained:
            line += f" | {asset.damaged}"
        groups.setdefault(state, []).append(line)
    return list(groups.items())


def _size_of(lines: Iterable[str]) -> int:
    """The bytes `lines` add to an answer, each with its line break."""
    return sum(len(line.encode()) + 1 for line in lines)


def _fit(
    groups: Sequence[tuple[str, list[str]]], room: int, scope: _Scope, limit: int
) -> list[str]:
    """The arrivals as lines that fit in `room` bytes: all of them, or as
    many as fit above a last line saying how many were left out and how to
    ask for them."""
    total = sum(len(files) for _state, files in groups)

    def title(shown: int) -> str:
        return (
            f"Newest arrivals, {shown} shown, each under what it still waits for "
            "| id file | catalogued"
        )

    everything = [title(total)]
    for state, files in groups:
        everything += [f"{state}:", *files]
    if _size_of(everything) <= room:
        return everything

    ways = []
    if limit < MAX_ARRIVALS:
        ways.append(f"a higher limit= (up to {MAX_ARRIVALS})")
    if scope.library is None:
        ways.append("library= for one library")
    elif not scope.folder:
        ways.append("folder= for one folder")
    how = f"ask again with {' or '.join(ways)}" if ways else "ask for a folder deeper inside"

    def cut(left_out: int) -> str:
        if left_out == total:
            return f"The {total} newest arrivals are left out to keep this answer short: {how}."
        return f"{left_out} more left out to keep this answer short: {how}."

    room -= _size_of([title(total), cut(total)])
    kept: list[str] = []
    shown = 0
    for state, files in groups:
        for index, line in enumerate(files):
            added = [line] if index else [f"{state}:", line]
            if _size_of(added) > room:
                break
            room -= _size_of(added)
            kept += added
            shown += 1
        else:
            continue
        break
    return ([title(shown), *kept] if shown else []) + [cut(total - shown)]


# --- the tool ------------------------------------------------------------------


def register(server: MCPServer) -> None:
    @server.tool()
    async def processing_status(
        library: str | None = None, folder: str | None = None, limit: int = DEFAULT_ARRIVALS
    ) -> CallToolResult:
        """What processing is doing, in one short answer: for everything, for
        one `library` (name or id), or for one `folder` of it (its path from
        the library's top, such as "To Sort"; what is beneath it counts too).

        Says how many files are in each state; how many proxies, transcripts
        and shot analyses are still to do; what the queues hold and what is
        running; any stage that is failing, with the error and the fix where
        one is known; damaged files with the reason; the last scan, whether
        one is waiting or running, and the hot folders (To Sort unless
        changed: listed every few minutes while the library's share is
        mounted, so a file copied into one is catalogued without a scan;
        when the share cannot be read the answer says so, and nothing new
        is picked up until it is mounted); and the `limit` newest arrivals
        (up to 50), grouped under what they still wait for: being read at
        all, or else thumbnail, proxy, transcript or shot analysis. Frames
        and the visual index are not looked at per file, so "waits for
        nothing" does not promise those. The answer is kept near 2 KB: when
        the arrivals do not all fit, the last line says how many were left
        out and how to ask for them.

        Use it to watch files copied into a hot folder arrive, or to find
        out why a transcript or proxy is not there yet, instead of asking
        someone to open the Processing page. It reads the catalogue, and
        looks only at whether each library's folder is there. It needs no
        scope beyond read."""
        from framefound.mcp.server import _libraries

        principal()
        limit = max(1, min(limit, MAX_ARRIVALS))
        now = datetime.now(UTC)
        async with open_session() as db:
            scope = await _scope(db, library, folder)
            libraries = await _libraries(db)
            states = await _states(db, scope)
            lines = [await _still_to_do(db, scope), await _queues(db, scope, now)]
            failing = health.alert_lines(await health.stage_alerts(db, now=now))
            lines += failing or ["No stage is failing."]
            damaged, explained = await _damaged(db, scope, libraries)
            lines += damaged
            lines += await _scans(db, scope, libraries, now)
            arrivals = await _arrivals(db, scope, libraries, limit, now, explained)
        header = f"{scope.title}: {states}"
        if arrivals:
            budget = min(
                ANSWER_BYTES_MAX,
                ANSWER_BYTES + BYTES_AN_ARRIVAL * max(0, limit - DEFAULT_ARRIVALS),
            )
            lines += _fit(arrivals, budget - _size_of([header, *lines]), scope, limit)
        return compact.table(header, lines)
