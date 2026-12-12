"""The watch queue meets a file the catalogue already holds as it is.

A scan took it in while it waited for its second look, or a job re-bound its
row to that path. It is marked seen and nothing is queued; only a file whose
size or date differ is processed again.
"""

# The `env` fixture is imported from test_relocate.py and named by each test.
# ruff: noqa: F811

import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from test_relocate import Env, catalogue, env, move, put, row  # noqa: F401 - fixture

from framefound.db.models import Asset, Library, Scan
from framefound.processing import tasks as task_module
from framefound.scanner import __main__ as scanner
from framefound.scanner.scan import run_scan
from framefound.scanner.watcher import WatchQueue


async def _stage(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    return None


async def test_a_file_a_scan_took_in_while_it_waited_in_the_watch_queue_is_not_processed_twice(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hot-folder pass (or the watcher) offers a new file to the queue, and
    a scan of the folder catalogues it before the ten seconds are up. The
    queue then met a row that was already right, took it for a changed file,
    hashed it again, reset it to pending, dropped its content hash and queued
    the whole pipeline a second time."""
    put(env.root / "To Sort" / "MVI_5260.MP4", b"new interview " * 500)
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    queue.offer(env.library_id, env.root, str(env.root / "To Sort/MVI_5260.MP4"))
    enqueued: list[uuid.UUID] = []
    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        scan = Scan(library_id=library.id, status="pending", folder="To Sort")
        db.add(scan)
        await db.commit()
        await run_scan(db, scan, library, enqueued.append)
        asset = (
            await db.execute(select(Asset).where(Asset.relative_path == "To Sort/MVI_5260.MP4"))
        ).scalar_one()
        assert enqueued == [asset.id]
        # Its jobs ran before the gate let the candidate through.
        asset.processing_status = "ready"
        asset.content_hash = "f" * 64
        asset.last_verified_at = datetime.now(UTC) - timedelta(hours=1)
        await db.commit()
        asset_id = asset.id

    now[0] += 15.0
    # A logger is fixed to the processors in force at its first use, and other
    # tests have used the scanner's by now; a fresh one can be captured.
    monkeypatch.setattr(scanner, "log", structlog.get_logger())
    with capture_logs() as logs:
        async with env.factory() as db:
            await scanner._drain_watch_queue(db, queue, enqueued.append)

    assert enqueued == [asset_id], "queued once, by the scan"
    after = await row(env, asset_id)
    assert after.processing_status == "ready"
    assert after.content_hash == "f" * 64
    assert after.last_verified_at is not None
    assert datetime.now(UTC) - after.last_verified_at.replace(tzinfo=UTC) < timedelta(minutes=1)
    assert [entry["action"] for entry in logs if entry["event"] == "watcher.processed"] == ["known"]


async def test_a_row_a_job_re_bound_is_not_taken_for_a_changed_file_by_the_watch_queue(
    env: Env,
) -> None:
    """The watcher hears of a clip at the folder it was sorted into, and a
    job for the clip finds it there and re-binds its row before the queue's
    ten seconds are up. The row is right; the queue reset a finished clip to
    pending and ran every stage again."""
    asset_id = await catalogue(
        env, "To Sort/MVI_5248.MP4", processing_status="ready", content_hash="f" * 64
    )
    move(env, "To Sort/MVI_5248.MP4", "Metedeconk/2026/Interview/MVI_5248.MP4")
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    queue.offer(env.library_id, env.root, str(env.root / "Metedeconk/2026/Interview/MVI_5248.MP4"))
    await task_module._with_asset("generate_derivatives", asset_id, _stage)
    assert (await row(env, asset_id)).relative_path == "Metedeconk/2026/Interview/MVI_5248.MP4"

    now[0] += 15.0
    enqueued: list[uuid.UUID] = []
    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    assert enqueued == []
    after = await row(env, asset_id)
    assert after.processing_status == "ready"
    assert after.content_hash == "f" * 64


async def test_an_unchanged_file_flagged_missing_comes_back_online_through_the_watch_queue(
    env: Env,
) -> None:
    asset_id = await catalogue(
        env, "To Sort/DJI_0031.MP4", processing_status="ready", availability="missing"
    )
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    queue.offer(env.library_id, env.root, str(env.root / "To Sort/DJI_0031.MP4"))
    now[0] += 15.0
    enqueued: list[uuid.UUID] = []
    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    after = await row(env, asset_id)
    assert after.availability == "online"
    assert after.processing_status == "ready"
    assert enqueued == []


async def test_a_file_that_did_change_is_still_processed_again_by_the_watch_queue(
    env: Env,
) -> None:
    asset_id = await catalogue(
        env, "To Sort/DJI_0032.MP4", processing_status="ready", content_hash="f" * 64
    )
    put(env.root / "To Sort" / "DJI_0032.MP4", b"copied again, complete this time " * 80)
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    queue.offer(env.library_id, env.root, str(env.root / "To Sort/DJI_0032.MP4"))
    now[0] += 15.0
    enqueued: list[uuid.UUID] = []
    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    after = await row(env, asset_id)
    assert enqueued == [asset_id]
    assert after.processing_status == "pending"
    assert after.content_hash is None
    assert after.size_bytes == len(b"copied again, complete this time " * 80)
