"""Hot folders: where new footage lands, listed every few minutes.

On Dec 10, 142 files were copied into GELCO's `To Sort` from another computer
and nothing noticed until somebody pressed Scan now, twice. The watcher is no
help there: it hears what the operating system reports, and neither FSEvents
nor inotify promises to report a change another machine made on a network
share (watcher.py). The scheduled scan would have, at the end of its six
hours.

So each library names the folders new footage is copied into
(`Library.hot_folders`, `To Sort` unless changed), and the scanner lists them
on a short timer whatever the watcher says. A listing is cheap: one directory
read per folder of the tree, and no file is opened. Whatever it finds that
the catalogue does not hold, or holds with another size or date, is offered
to the watch queue. From there nothing is new. The two-observation stability
gate decides when a copy has finished, and the code that catalogues a file
the watcher saw catalogues this one (`_drain_watch_queue`).

The walk applies the rules a scan applies (hidden entries, the library's
exclusions, FrameFound's own stores) and stops at `MAX_FILES_PER_FOLDER`.
A folder that is not there, or a share that is down, is skipped and tried
again next time; it is logged when that starts and when it ends, not every
few minutes in between. The same goes for a folder that cannot be listed for
a reason nobody planned for: it is said once and the other folders and
libraries still get their pass.
"""

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

import structlog
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Library
from framefound.media.folders import under
from framefound.scanner.scan import (
    FolderProblem,
    _walk,
    differs,
    find_folder,
    include_extensions,
)
from framefound.scanner.watcher import WatchQueue
from framefound.storage.reachability import unreachable_reason

log = structlog.get_logger()

# A hot folder is where a shoot waits to be sorted: hundreds of files, not a
# whole archive. Past this many the rest is left to the scheduled scan, so a
# library root named as a hot folder by mistake cannot turn a listing every
# few minutes into a walk of the share.
MAX_FILES_PER_FOLDER = 5000


@dataclass(frozen=True)
class Listing:
    """One hot folder as it is on disk right now."""

    folder: str  # as the disk spells it
    files: list[tuple[str, int, float]]  # (path relative to the root, size, mtime)
    truncated: bool  # more than MAX_FILES_PER_FOLDER; the rest was not listed
    unreadable: list[str]  # folders inside it that could not be listed


def list_folder(
    root: Path, folder: str, include_exts: set[str], exclude_globs: list[str]
) -> Listing:
    """List one hot folder and what is under it. Blocking (a listing over SMB
    can take seconds), so it runs in a thread. Raises FolderProblem when the
    folder is not there or is one the scanner leaves alone."""
    resolved = find_folder(root, folder, exclude_globs)
    unreadable: list[str] = []
    walker = _walk(root, include_exts, exclude_globs, unreadable, start=resolved, announce=False)
    files = [(rel, st.st_size, st.st_mtime) for rel, st in islice(walker, MAX_FILES_PER_FOLDER + 1)]
    return Listing(
        folder=resolved,
        files=files[:MAX_FILES_PER_FOLDER],
        truncated=len(files) > MAX_FILES_PER_FOLDER,
        unreadable=unreadable,
    )


def _offer_all(queue: WatchQueue, library_id: uuid.UUID, root: Path, rels: list[str]) -> None:
    # Each offer stats the file and opens it for one byte (its first
    # observation), which over SMB is a round trip or two: in a thread.
    for rel in rels:
        queue.offer(library_id, root, str(root / rel))


def _names(setting: object) -> list[str]:
    """The folder names in a library's setting, once each, whatever an old
    row or a hand edit left there."""
    if not isinstance(setting, list):
        return []
    seen: dict[str, None] = {}
    for name in setting:
        if isinstance(name, str) and name.strip("/ "):
            seen.setdefault(name.strip("/ "))
    return list(seen)


def _unplanned(fault: Exception) -> str:
    """A fault nobody planned for, as the reason in the log. The same fault
    gives the same words, so it is said once and not at every pass."""
    what = f"{type(fault).__name__}: {fault}"[:200]
    return f"Could not be listed ({what}). It is tried again at the next pass."


class HotFolders:
    """The hot-folder pass, and what it remembers between passes: when it
    last ran, what was wrong with each folder, and what it last offered (so
    the log says a thing when it changes, not every pass)."""

    def __init__(self, every_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.every_seconds = every_seconds
        self._clock = clock
        self._last: float | None = None
        self._problems: dict[tuple[uuid.UUID, str], str] = {}
        self._offered: dict[tuple[uuid.UUID, str], frozenset[str]] = {}

    def due(self) -> bool:
        return self._last is None or self._clock() - self._last >= self.every_seconds

    async def poll_if_due(self, db: AsyncSession, queue: WatchQueue) -> None:
        """Called on every turn of the scanner's loop; lists the folders
        when the interval has passed."""
        if not self.due():
            return
        # Marked before the work, so a pass that fails is tried again at the
        # next interval and not on every five-second turn of the loop.
        self._last = self._clock()
        await self.poll(db, queue)

    async def poll(self, db: AsyncSession, queue: WatchQueue) -> int:
        """List every enabled library's hot folders once and offer what is
        new or changed to `queue`. Returns how many files were offered."""
        libraries = (
            (
                await db.execute(
                    select(Library).where(Library.enabled.is_(True)).order_by(Library.name)
                )
            )
            .scalars()
            .all()
        )
        offered = 0
        for library in libraries:
            folders = _names(library.hot_folders)
            if not folders:
                continue
            root = Path(library.root_path)
            try:
                # 1: an empty root counts as a share that did not mount. A new
                # library with nothing in it has no hot folder to list either.
                down = await asyncio.to_thread(unreachable_reason, root, 1)
            except Exception as fault:
                self._report(library, "", _unplanned(fault), serious=True)
                continue
            self._report(library, "", down, serious=True)
            if down is not None:
                continue
            for folder in folders:
                # One folder or one library that cannot be listed must not
                # cost the others their pass: they are listed in name order,
                # and a fault here used to end the pass for every library
                # after this one, at every interval. A database error is the
                # exception. The session is shared with the scanner's loop
                # and with a scan between its batches, it has to be rolled
                # back, and only the caller knows what else it holds
                # (scan.py `_give_way`).
                try:
                    offered += await self._poll_folder(db, queue, library, root, folder)
                except SQLAlchemyError:
                    raise
                except Exception as fault:
                    self._report(library, folder, _unplanned(fault), serious=True)
        return offered

    async def _poll_folder(
        self, db: AsyncSession, queue: WatchQueue, library: Library, root: Path, folder: str
    ) -> int:
        try:
            listing = await asyncio.to_thread(
                list_folder, root, folder, include_extensions(library), list(library.exclude_globs)
            )
        except FolderProblem as problem:
            # Most libraries have no `To Sort`, and that is not a fault.
            self._report(library, folder, str(problem), serious=False)
            return 0
        partial = None
        if listing.truncated:
            partial = (
                f"More than {MAX_FILES_PER_FOLDER} files; the first {MAX_FILES_PER_FOLDER} "
                "were listed and the rest wait for the scheduled scan."
            )
        elif listing.unreadable:
            partial = f"Could not list {', '.join(sorted(listing.unreadable)[:5])}."
        self._report(library, folder, partial, serious=True)

        # One query for everything the catalogue holds under the folder.
        rows = (
            await db.execute(
                select(
                    Asset.id,
                    Asset.relative_path,
                    Asset.size_bytes,
                    Asset.mtime,
                    Asset.availability,
                ).where(
                    Asset.library_id == library.id,
                    # Exact on both databases: a bare LIKE ignores capitals
                    # on SQLite and not on PostgreSQL (media/folders.py).
                    *under(listing.folder),
                )
            )
        ).all()
        known = {row.relative_path: row for row in rows}
        fresh: list[str] = []
        back: list[uuid.UUID] = []
        for rel, size, mtime in listing.files:
            row = known.get(rel)
            if row is None or differs(row.size_bytes, row.mtime, size, mtime):
                fresh.append(rel)
            elif row.availability != "online":
                back.append(row.id)
        if back:
            # Listed just now, unchanged, and flagged missing or unmounted:
            # it is there. The same correction a scan makes when it sees one.
            await db.execute(
                update(Asset)
                .where(Asset.id.in_(back))
                .values(availability="online", last_verified_at=datetime.now(UTC))
            )
            await db.commit()
            log.info(
                "hot.back_online", library=library.name, folder=listing.folder, files=len(back)
            )
        key = (library.id, folder)
        if fresh:
            await asyncio.to_thread(_offer_all, queue, library.id, root, fresh)
        waiting = frozenset(fresh)
        if waiting != self._offered.get(key, frozenset()):
            if fresh:
                log.info(
                    "hot.offered", library=library.name, folder=listing.folder, files=len(fresh)
                )
            self._offered[key] = waiting
        return len(fresh)

    def _report(self, library: Library, folder: str, problem: str | None, *, serious: bool) -> None:
        """Log what is wrong with a folder ('' is the library's root) when
        it goes wrong or changes, and once more when it is right again."""
        key = (library.id, folder)
        before = self._problems.get(key)
        if problem == before:
            return
        where = folder or "(the library's root)"
        if problem is None:
            del self._problems[key]
            log.info("hot.folder_ok", library=library.name, folder=where)
            return
        self._problems[key] = problem
        say = log.warning if serious else log.info
        say("hot.folder_problem", library=library.name, folder=where, reason=problem)
