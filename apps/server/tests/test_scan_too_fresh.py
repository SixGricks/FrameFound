"""A scan hands the files it finds too fresh to its caller, and the scanner
puts them in the watch queue, so a folder scan asked for a minute after a
copy no longer leaves the newest files for the next scheduled scan."""

import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db, make_library, scan_once, write_old  # noqa: F401 - fixture

from framefound.db.models import Asset, Scan
from framefound.scanner import __main__ as scanner
from framefound.scanner.hot import HotFolders
from framefound.scanner.scan import run_scan
from framefound.scanner.watcher import WatchQueue


def write_at(path: Path, content: bytes, when: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (when, when))


async def test_a_scan_says_which_files_it_left_out_for_having_just_changed(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A scan leaves a file alone when it changed within the last minute: it
    may still be being copied. It only counted such files, so nobody could
    come back for one. Now it names each to its caller, batch by batch and
    from a thread, because what the scanner does with a name is look at the
    file on the share."""
    root = tmp_path / "lib"
    write_old(root / "a.mp4", b"clip a")
    write_old(root / "b.mp4", b"clip b")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    just_now = time.time() - 20
    write_at(root / "b.mp4", b"clip b, being copied again", just_now)
    write_at(root / "new.mp4", b"only just landed", just_now)
    write_at(root / "empty.mp4", b"", just_now)
    write_old(root / "c.mp4", b"clip c")

    loop_thread = threading.current_thread()
    told: list[tuple[str, bool]] = []
    behind: list[int] = []
    scan = Scan(library_id=library.id, status="pending")
    db.add(scan)
    await db.commit()

    def deferred(rel: str) -> None:
        told.append((rel, threading.current_thread() is loop_thread))

    async def between_batches() -> None:
        behind.append(scan.files_deferred - len(told))

    enqueued: list[uuid.UUID] = []
    await run_scan(
        db,
        scan,
        library,
        enqueued.append,
        batch_size=1,
        between_batches=between_batches,
        deferred=deferred,
    )

    assert scan.status == "completed"
    assert (scan.files_seen, scan.files_new, scan.files_changed, scan.files_deferred) == (
        5,
        1,
        0,
        3,
    )
    assert sorted(rel for rel, _ in told) == ["b.mp4", "empty.mp4", "new.mp4"]
    assert not any(on_loop for _, on_loop in told), "told on the event loop"
    assert set(behind) == {0}, "each batch's files are named before the next batch starts"
    rows = dict((await db.execute(select(Asset.relative_path, Asset.size_bytes))).all())
    assert rows == {"a.mp4": 6, "b.mp4": 6, "c.mp4": 6}, "and the scan itself takes none of them"
    assert len(enqueued) == 1


async def test_a_caller_that_cannot_take_a_name_does_not_cost_the_scan(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.mp4", b"clip a")
    just_now = time.time() - 20
    write_at(root / "new1.mp4", b"only just landed", just_now)
    write_at(root / "new2.mp4", b"and another one", just_now)
    library = await make_library(db, root)
    told: list[str] = []

    def deferred(rel: str) -> None:
        told.append(rel)
        if len(told) == 1:
            raise OSError("the share blinked")

    scan = Scan(library_id=library.id, status="pending")
    db.add(scan)
    await db.commit()
    await run_scan(db, scan, library, lambda _id: None, deferred=deferred)

    assert scan.status == "completed"
    assert (scan.files_new, scan.files_deferred) == (1, 2)
    assert sorted(told) == ["new1.mp4", "new2.mp4"], "the one after the failure is still named"


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def test_a_file_too_fresh_for_a_folder_scan_is_catalogued_once_it_is_at_rest(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Told that new footage is in a course folder, Claude scans the folder
    within a minute of the copy. The scan counted the file as deferred and
    that was the last anyone looked: a folder scan runs once, the hot-folder
    pass lists only hot folders, and the next scheduled scan was hours away.
    Now the scan hands the file to the watch queue, which looks again every
    ten seconds and catalogues it when it has stopped changing."""
    root = tmp_path / "GELCO"
    (root / "To Sort").mkdir(parents=True)
    write_old(root / "Coatesville" / "2025" / "old.mp4", b"sorted long ago")
    library = await make_library(db, root)
    assert library.hot_folders == ["To Sort"]
    library.last_scan_at = datetime.now(UTC)  # the scheduled scan is hours away
    start = time.time()
    clock = Clock(start)
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = "Coatesville/2026/Drone/DJI_0027.MP4"
    write_at(root / clip, b"drone clip " * 400, start - 20)
    scan = Scan(library_id=library.id, status="pending", folder="Coatesville/2026")
    db.add(scan)
    await db.commit()

    async def between_batches() -> None:
        await scanner._take_in_new_files(db, queue, enqueued.append, folders)

    seen_at: float | None = None
    for step in range(0, 301, int(scanner.POLL_SECONDS)):
        clock.now = start + step
        await scanner._run_pending_scans(db, enqueued.append, between_batches, queue)
        await scanner._schedule_due_scans(db)
        await scanner._take_in_new_files(db, queue, enqueued.append, folders)
        catalogued = set((await db.execute(select(Asset.relative_path))).scalars())
        if seen_at is None and clip in catalogued:
            seen_at = clock.now

    await db.refresh(scan)
    assert (scan.status, scan.files_new, scan.files_deferred) == ("completed", 0, 1)
    assert seen_at is not None, "nobody looked at it again"
    assert seen_at - start <= 120
    asset = (await db.execute(select(Asset).where(Asset.relative_path == clip))).scalar_one()
    assert enqueued == [asset.id], "queued for processing once"
    assert len((await db.execute(select(Scan))).scalars().all()) == 1, "no other scan did it"
