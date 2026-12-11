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

It reads the catalogue and the job history and nothing else: no file is
opened and no folder is listed, so it answers the same while a share is
down. What it cannot count cheaply and honestly it says it has not counted.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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

MAX_ARRIVALS = 50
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
) -> list[str]:
    damaged = (*scope.where, Asset.damaged.is_not(None))
    total = int(
        (await db.execute(select(func.count()).select_from(Asset).where(*damaged))).scalar_one()
    )
    if not total:
        return []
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
    return lines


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


async def _scans(
    db: AsyncSession, scope: _Scope, libraries: dict[uuid.UUID, Library], now: datetime
) -> list[str]:
    """One line a library: its last scan, whether one is waiting or
    running, and where new files get in without one."""
    if scope.library is not None:
        chosen = [scope.library]
    else:
        chosen = sorted(libraries.values(), key=lambda lib: lib.name.lower())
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
        return f"damaged ({asset.damaged})"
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
    proxies = bool(library and library.generate_proxies) or "proxy" in made
    if asset.media_type in ("image", "video"):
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
) -> tuple[int, list[str]]:
    """The newest files, newest first, and how many: a line each, under a
    line saying what the files below it still wait for. Files copied in
    together are mostly in one state, and saying it once over them rather
    than on every line is what keeps ten arrivals to a few hundred bytes."""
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
        return 0, []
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
    lines: list[str] = []
    above = ""
    for asset in newest:
        library = libraries.get(asset.library_id)
        state = _waits(asset, library, made.get(asset.id, {}), asset.id in heard)
        if state != above:
            lines.append(f"{state}:")
            above = state
        lines.append(
            f"  {compact.short_id(asset.id)} {_shorten(_name(asset, scope, libraries))} | "
            f"{_ago(now, asset.first_indexed_at)}"
        )
    return len(newest), lines


# --- the tool ------------------------------------------------------------------


def register(server: MCPServer) -> None:
    @server.tool()
    async def processing_status(
        library: str | None = None, folder: str | None = None, limit: int = 10
    ) -> CallToolResult:
        """What processing is doing, in one short answer: for everything, for
        one `library` (name or id), or for one `folder` of it (its path from
        the library's top, such as "To Sort"; what is beneath it counts too).

        Says how many files are in each state; how many proxies, transcripts
        and shot analyses are still to do; what the queues hold and what is
        running; any stage that is failing, with the error and the fix where
        one is known; damaged files with the reason; the last scan, whether
        one is waiting or running, and the hot folders (To Sort unless
        changed: listed every few minutes, so a file copied into one is
        catalogued without a scan); and the `limit` newest arrivals
        (up to 50), newest first, each under a line saying what it still
        waits for: being read at all, or else its thumbnail, proxy,
        transcript or shot analysis. Frames and the visual index are not
        looked at per file, so "waits for nothing" does not promise those.

        Use it to watch files copied into a hot folder arrive, or to find
        out why a transcript or proxy is not there yet, instead of asking
        someone to open the Processing page. It reads the catalogue only and
        needs no scope beyond read."""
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
            lines += await _damaged(db, scope, libraries)
            lines += await _scans(db, scope, libraries, now)
            shown, arrivals = await _arrivals(db, scope, libraries, limit, now)
        if arrivals:
            lines.append(
                f"Newest arrivals, {shown} shown, each under what it still waits for "
                "| id file | catalogued"
            )
            lines += arrivals
        return compact.table(f"{scope.title}: {states}", lines)
