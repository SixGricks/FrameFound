"""A job re-binds a moved file while the scanner is indexing its new path.

Both write `relative_path`. The scanner used to insert a second row for the
path the job had just given the clip's row; the database refused, the scan
died and its row said "running" until the scanner was restarted. The same
meeting in the watch queue also threw away every other file due in that pass.
"""

# The `env` fixture is imported from test_relocate.py and named by each test.
# ruff: noqa: F811

import asyncio
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_relocate import Env, catalogue, env, move, put, row  # noqa: F401

from framefound.db.models import Asset, Job, Library, Scan
from framefound.processing import tasks as task_module
from framefound.scanner import __main__ as scanner
from framefound.scanner import scan as scan_engine
from framefound.scanner.watcher import WatchQueue


async def _stage(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    return None


def a_job_runs_while_the_scanner_reads(
    monkeypatch: pytest.MonkeyPatch, asset_id: uuid.UUID, name: str
) -> list[str]:
    """Make a worker's job for `asset_id` run from start to end at the moment
    the scanner is reading the file called `name` to hash it: after the
    scanner has decided the path is new to the catalogue, before it looks
    for the row a moved file belongs to. Returns the paths it happened at."""
    real_hash = scan_engine.partial_hash
    fired: list[str] = []

    def racing_hash(path: Path) -> str:
        if path.name == name and not fired:
            fired.append(str(path))
            # A thread and a loop of its own, as a worker is its own process.
            worker = threading.Thread(
                target=lambda: asyncio.run(
                    task_module._with_asset("generate_derivatives", asset_id, _stage)
                )
            )
            worker.start()
            worker.join()
        return real_hash(path)

    monkeypatch.setattr(scan_engine, "partial_hash", racing_hash)
    return fired


async def _clips(env: Env, name: str) -> list[tuple[uuid.UUID, str, str]]:
    async with env.factory() as db:
        rows = (
            await db.execute(
                select(Asset.id, Asset.relative_path, Asset.availability)
                .where(Asset.filename == name)
                .order_by(Asset.relative_path)
            )
        ).all()
    return [(found.id, found.relative_path, found.availability) for found in rows]


@pytest.mark.parametrize("leftover", [None, "met first", "met second"])
async def test_a_job_re_binding_a_file_while_the_scanner_indexes_it_does_not_end_the_scan(
    env: Env, monkeypatch: pytest.MonkeyPatch, leftover: str | None
) -> None:
    """The Dec 10 order of things: clips sorted out of `To Sort` while their
    jobs wait, and a scan of where they went. The scan reads what the
    catalogue holds for its batch, then hashes each new file; a job that
    re-binds the clip's row to that same path in between left the scanner
    inserting a second row for it. The database refused, the scan died, and
    its row said "running" until the scanner was restarted."""
    # Catalogued already, so the scan has nothing of its own unsaved when the
    # job writes (SQLite takes one writer at a time; PostgreSQL does not care).
    await catalogue(env, "Coatesville/2025/Drone/old.mp4", b"sorted long ago")
    other: uuid.UUID | None = None
    if leftover == "met first":
        # The same bytes on a row whose own file is long gone. Met before the
        # clip's row, it must not be re-bound onto the path that row holds.
        other = await catalogue(env, "Archive/DJI_0027.MP4", on_disk=False, availability="missing")
    asset_id = await catalogue(env, "To Sort/DJI_0027.MP4")
    if leftover == "met second":
        other = await catalogue(env, "Zarchive/DJI_0027.MP4", on_disk=False, availability="missing")
    move(env, "To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")
    fired = a_job_runs_while_the_scanner_reads(monkeypatch, asset_id, "DJI_0027.MP4")

    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        scan = Scan(library_id=library.id, status="pending")
        db.add(scan)
        await db.commit()
        await scan_engine.run_scan(db, scan, library, lambda _id: None)

    assert fired, "the job did not run while the scanner was reading the file"
    async with env.factory() as db:
        jobs = (await db.execute(select(Job.status, Job.error))).all()
    assert jobs == [("succeeded", None)], "the job found the file and re-bound the row"
    assert scan.status == "completed" and scan.error is None
    # The clip is one the catalogue already holds: seen, and nothing else.
    assert (scan.files_seen, scan.files_new, scan.files_moved) == (2, 0, 0)
    assert (scan.files_missing, scan.files_deferred) == (0, 0)
    expected = [(asset_id, "Coatesville/2026/Drone/DJI_0027.MP4", "online")]
    if other is not None:
        place = "Archive" if leftover == "met first" else "Zarchive"
        expected.append((other, f"{place}/DJI_0027.MP4", "missing"))
    assert await _clips(env, "DJI_0027.MP4") == sorted(expected, key=lambda clip: clip[1])


async def test_the_same_meeting_in_the_watch_queue_costs_no_other_file_its_turn(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watcher and the hot-folder pass catalogue through the same code.
    There the database's refusal also threw away every other file that had
    come due in the same pass: they had been taken off the queue already."""
    asset_id = await catalogue(env, "To Sort/DJI_0027.MP4")
    move(env, "To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")
    put(env.root / "Coatesville" / "2026" / "Drone" / "DJI_0099.MP4", b"brand new " * 300)
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    for name in ("DJI_0027.MP4", "DJI_0099.MP4"):
        queue.offer(env.library_id, env.root, str(env.root / "Coatesville/2026/Drone" / name))
    now[0] += 15.0
    fired = a_job_runs_while_the_scanner_reads(monkeypatch, asset_id, "DJI_0027.MP4")
    enqueued: list[uuid.UUID] = []

    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    assert fired
    assert await _clips(env, "DJI_0027.MP4") == [
        (asset_id, "Coatesville/2026/Drone/DJI_0027.MP4", "online")
    ]
    ((new_id, new_path, _),) = await _clips(env, "DJI_0099.MP4")
    assert new_path == "Coatesville/2026/Drone/DJI_0099.MP4"
    assert enqueued == [new_id], "the new file is queued once; the re-bound clip is not"
    assert (await row(env, asset_id)).processing_status == "pending", "left as the job left it"


async def test_one_file_that_cannot_be_taken_in_does_not_cost_the_others_their_turn(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every file that has come due is taken off the queue before the first
    is catalogued. When one of them failed, the rest were gone with it, and
    a file the watcher had heard of once was not heard of again."""
    for name in ("DJI_0101.MP4", "DJI_0102.MP4", "DJI_0103.MP4"):
        put(env.root / "To Sort" / name, name.encode() * 200)
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    for name in ("DJI_0101.MP4", "DJI_0102.MP4", "DJI_0103.MP4"):
        queue.offer(env.library_id, env.root, str(env.root / "To Sort" / name))
    now[0] += 15.0
    real = scan_engine._index_new_file

    async def breaks_on_the_second(
        db: AsyncSession, library: Library, root: Path, rel: str, *args: object
    ) -> object:
        if rel == "To Sort/DJI_0102.MP4":
            raise RuntimeError("the database went away for a moment")
        return await real(db, library, root, rel, *args)

    monkeypatch.setattr(scan_engine, "_index_new_file", breaks_on_the_second)
    enqueued: list[uuid.UUID] = []

    async with env.factory() as db:
        with pytest.raises(RuntimeError):
            # Still raised: whoever runs the pass rolls back what it left
            # half-done (the loop, or a scan between its batches).
            await scanner._drain_watch_queue(db, queue, enqueued.append)
    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    async with env.factory() as db:
        found = set((await db.execute(select(Asset.relative_path))).scalars())
    assert {"To Sort/DJI_0101.MP4", "To Sort/DJI_0103.MP4"} <= found
    assert "To Sort/DJI_0102.MP4" not in found, "the one that failed is not tried in a loop"
    assert len(enqueued) == 2
