"""A stage that gave up on a file that had moved runs again once the row is
re-bound, whoever re-binds it: a scan, the watch queue, or a later job."""

# The `env` fixture is imported from test_relocate.py and named by each test.
# ruff: noqa: F811

import re
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_relocate import Env, catalogue, env, move, row, run_job  # noqa: F401 - fixture

from framefound.config import get_settings
from framefound.db.models import Asset, Job, Library, Scan
from framefound.processing import tasks as task_module
from framefound.scanner import __main__ as scanner
from framefound.scanner import relocate
from framefound.scanner.scan import run_scan
from framefound.scanner.watcher import WatchQueue
from framefound.storage.stores import INCOMING_MARKER


async def _stage(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    return None


async def stage_job(env: Env, stage: str, asset_id: uuid.UUID) -> Job:
    """One job of a real stage through the task shell (the stage itself is a
    stand-in), and the row it left."""
    await task_module._with_asset(stage, asset_id, _stage)
    async with env.factory() as db:
        jobs = (
            (await db.execute(select(Job).where(Job.asset_id == asset_id, Job.task_name == stage)))
            .scalars()
            .all()
        )
    return sorted(jobs, key=lambda job: (job.started_at, job.finished_at))[-1]


def record_queueing(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every (stage, asset id) handed to a queue from here on."""
    queued: list[tuple[str, str]] = []
    for stage in relocate.STAGES:

        def delay(asset_id: str, *args: Any, _stage: str = stage, **kwargs: Any) -> None:
            queued.append((_stage, asset_id))

        monkeypatch.setattr(getattr(task_module, stage), "delay", delay)
    return queued


async def scan_and_queue(env: Env, enqueued: list[uuid.UUID]) -> Scan:
    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        scan = Scan(library_id=library.id, status="pending")
        db.add(scan)
        await db.commit()
        await run_scan(db, scan, library, enqueued.append)
        return scan


def searches_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FRAMEFOUND_RELOCATE_MAX_DIRS", "4")
    get_settings.cache_clear()


def test_the_stages_named_here_are_the_ones_the_task_shell_runs() -> None:
    """The list is kept beside the search because the shell's module is not
    the scanner's to change. A stage added there and not here would be one
    more that nothing runs again; a name that is no task would fail only on
    the day it was needed."""
    source = Path(task_module.__file__).read_text(encoding="utf-8")
    run_by_the_shell = set(re.findall(r'_with_asset\(\s*"(\w+)"', source))
    assert set(relocate.STAGES) == run_by_the_shell
    for stage in relocate.STAGES:
        assert getattr(task_module, stage).name == f"framefound.{stage}"
    assert relocate.METADATA_STAGE == task_module.METADATA_TASK


async def test_a_stage_that_gave_up_on_a_moved_file_runs_once_a_scan_has_re_bound_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four rejected clips are deleted from `To Sort` and the fifth is sorted
    into its folder. The four searches that find nothing use up what a
    worker allows itself, so the fifth clip's proxy job is skipped without a
    search. The next scan re-bound the row, and that was all: no sweep
    queues a proxy, so the clip had none until somebody pressed Reprocess."""
    recorded = relocate._search

    def slow_share(wanted: Any, clock_: Any) -> Any:
        searched = recorded(wanted, clock_)
        if searched.rel is None and wanted.walk:
            env.clock.now += 20.0
            searched = replace(searched, seconds=20.0)
        return searched

    monkeypatch.setattr(relocate, "_search", slow_share)
    deleted = []
    for number in range(4):
        name = f"To Sort/MVI_530{number}.MP4"
        deleted.append(
            await catalogue(env, name, bytes([number + 1]) * 3000, processing_status="ready")
        )
        (env.root / name).unlink()
        assert (await stage_job(env, "generate_proxy", deleted[-1])).status == "skipped"
    moved = await catalogue(env, "To Sort/DJI_0032.MP4", b"c" * 3000, processing_status="ready")
    move(env, "To Sort/DJI_0032.MP4", "Lehigh/2026/Drone/DJI_0032.MP4")
    job = await stage_job(env, "generate_proxy", moved)
    assert job.status == "skipped" and "was not searched" in (job.error or "")
    assert (await row(env, moved)).availability == "missing"

    queued = record_queueing(monkeypatch)
    enqueued: list[uuid.UUID] = []
    scan = await scan_and_queue(env, enqueued)

    assert (scan.status, scan.files_moved) == ("completed", 1)
    after = await row(env, moved)
    assert (after.relative_path, after.availability) == (
        "Lehigh/2026/Drone/DJI_0032.MP4",
        "online",
    )
    assert queued == [("generate_proxy", str(moved))], "the stage that gave up, once"
    assert moved not in enqueued, "the metadata stage had run: nothing starts from the top"
    assert not any(asset_id in {str(gone) for gone in deleted} for _, asset_id in queued), (
        "a clip that is really gone is never re-bound, so nothing is queued for it"
    )


async def test_when_the_metadata_stage_gave_up_only_it_is_queued_again(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metadata stage queues the stages that follow it, so queueing them
    as well would run each twice."""
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0059.MP4")
    move(env, "To Sort/DJI_0059.MP4", "Lehigh/2026/Drone/DJI_0059.MP4")
    for stage in ("extract_metadata", "generate_derivatives", "sample_frames"):
        job = await stage_job(env, stage, asset_id)
        assert job.status == "skipped" and (job.error or "").startswith(relocate.GONE)

    queued = record_queueing(monkeypatch)
    enqueued: list[uuid.UUID] = []
    scan = await scan_and_queue(env, enqueued)

    assert scan.files_moved == 1
    assert enqueued.count(asset_id) == 1, "through the scanner's own way of queueing an asset"
    assert queued == []


async def test_only_a_stage_whose_last_job_gave_up_for_want_of_the_file_is_queued_again(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0060.MP4", processing_status="ready")
    sorted_to = "Lehigh/2026/Drone/DJI_0060.MP4"
    move(env, "To Sort/DJI_0060.MP4", sorted_to)
    for stage in ("generate_derivatives", "generate_proxy", "sample_frames", "embed_frames"):
        assert (await stage_job(env, stage, asset_id)).status == "skipped"
    # What happened to each since. Derivatives: run again by hand and done.
    # Frames: skipped again, for another reason. Vectors: one is running.
    async with env.factory() as db:
        later = time.time() + 5
        when = datetime.fromtimestamp(later, tz=UTC)
        db.add_all(
            [
                Job(
                    task_name="generate_derivatives",
                    asset_id=asset_id,
                    status="succeeded",
                    started_at=when,
                    finished_at=when,
                ),
                Job(
                    task_name="sample_frames",
                    asset_id=asset_id,
                    status="skipped",
                    error="Damaged file, not processed: cut short",
                    started_at=when,
                    finished_at=when,
                ),
                Job(task_name="embed_frames", asset_id=asset_id, status="running", started_at=when),
                # Not a stage of the shell at all.
                Job(
                    task_name="detect_faces",
                    asset_id=asset_id,
                    status="skipped",
                    error=relocate.GONE,
                    started_at=when,
                    finished_at=when,
                ),
            ]
        )
        await db.commit()

    queued = record_queueing(monkeypatch)
    enqueued: list[uuid.UUID] = []
    scan = await scan_and_queue(env, enqueued)

    assert scan.files_moved == 1
    assert queued == [("generate_proxy", str(asset_id))]
    assert asset_id not in enqueued


async def test_a_file_the_watch_queue_re_binds_gets_its_stage_back_too(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0061.MP4", processing_status="ready")
    sorted_to = move(env, "To Sort/DJI_0061.MP4", "Lehigh/2026/Drone/DJI_0061.MP4")
    assert (await stage_job(env, "generate_proxy", asset_id)).status == "skipped"
    now = [time.time()]
    queue = WatchQueue(lambda: now[0])
    queue.offer(env.library_id, env.root, str(sorted_to))
    now[0] += 15.0

    queued = record_queueing(monkeypatch)
    enqueued: list[uuid.UUID] = []
    async with env.factory() as db:
        await scanner._drain_watch_queue(db, queue, enqueued.append)

    assert (await row(env, asset_id)).relative_path == "Lehigh/2026/Drone/DJI_0061.MP4"
    assert queued == [("generate_proxy", str(asset_id))]
    assert asset_id not in enqueued


async def test_a_queue_that_is_down_does_not_cost_the_scan(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0062.MP4", processing_status="ready")
    move(env, "To Sort/DJI_0062.MP4", "Lehigh/2026/Drone/DJI_0062.MP4")
    assert (await stage_job(env, "generate_proxy", asset_id)).status == "skipped"

    def down(asset_id: str) -> None:
        raise ConnectionError("the broker is away")

    monkeypatch.setattr(task_module.generate_proxy, "delay", down)
    scan = await scan_and_queue(env, [])

    assert (scan.status, scan.files_moved) == ("completed", 1)


async def test_a_job_that_finds_the_file_queues_the_stages_that_gave_up_before_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each worker process keeps its own memory of where files went. The
    proxy worker's search stops short and its job is skipped; the thumbnail
    worker has already found a clip of the shoot in that folder, looks there
    first and re-binds the row. No scan ever sees a move after that, so the
    job that re-binds is the one that has to queue the proxy again."""
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0064.MP4", processing_status="ready")
    move(env, "To Sort/DJI_0064.MP4", "Lehigh/2026/Drone/DJI_0064.MP4")
    job = await stage_job(env, "generate_proxy", asset_id)
    assert job.status == "skipped" and "stopped after 4 folders" in (job.error or "")

    another_process = relocate.Memory(env.clock)
    another_process.landed(env.library_id, "Lehigh/2026/Drone")
    monkeypatch.setattr(relocate, "memory", another_process)
    queued = record_queueing(monkeypatch)
    job = await stage_job(env, "generate_derivatives", asset_id)

    assert job.status == "succeeded"
    assert (await row(env, asset_id)).relative_path == "Lehigh/2026/Drone/DJI_0064.MP4"
    assert queued == [("generate_proxy", str(asset_id))], "and not the stage that is running"


async def test_the_metadata_stage_finding_the_file_leaves_the_rest_to_its_own_chain(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    searches_cut_short(monkeypatch)
    asset_id = await catalogue(env, "To Sort/DJI_0065.MP4", processing_status="ready")
    move(env, "To Sort/DJI_0065.MP4", "Lehigh/2026/Drone/DJI_0065.MP4")
    assert (await stage_job(env, "generate_proxy", asset_id)).status == "skipped"

    another_process = relocate.Memory(env.clock)
    another_process.landed(env.library_id, "Lehigh/2026/Drone")
    monkeypatch.setattr(relocate, "memory", another_process)
    queued = record_queueing(monkeypatch)
    job = await stage_job(env, "extract_metadata", asset_id)

    assert job.status == "succeeded"
    assert queued == [], "the real stage queues what follows it when it ends"


# --- relocate-3: footage kept twice ---------------------------------------------


async def test_footage_kept_twice_and_then_sorted_gets_its_stage_once_a_scan_re_binds_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A card backup inside the library and the working copy in `To Sort`,
    both catalogued; the working copy is sorted before its job runs. The job
    takes the row for what a copy-then-delete leaves and does not search
    (the rule stays: searching would cost every real leftover a full walk).
    The scan re-binds the row, and now the stage that gave up runs again."""
    content = b"interview kept twice " * 100
    backup = await catalogue(env, "Card backups/2026-12-10/MVI_5218.MP4", content)
    working = await catalogue(env, "To Sort/MVI_5218.MP4", content, processing_status="ready")
    move(env, "To Sort/MVI_5218.MP4", "Coatesville/2026/Ground/MVI_5218.MP4")
    job = await stage_job(env, "generate_proxy", working)
    assert job.status == "skipped" and "what a copy leaves" in (job.error or "")
    assert env.searches == []

    queued = record_queueing(monkeypatch)
    enqueued: list[uuid.UUID] = []
    scan = await scan_and_queue(env, enqueued)

    assert scan.files_moved == 1
    after = await row(env, working)
    assert (after.relative_path, after.availability) == (
        "Coatesville/2026/Ground/MVI_5218.MP4",
        "online",
    )
    kept = await row(env, backup)
    assert (kept.relative_path, kept.availability) == (
        "Card backups/2026-12-10/MVI_5218.MP4",
        "online",
    )
    assert queued == [("generate_proxy", str(working))]
    assert working not in enqueued


# --- compliance-v-1, the search's half ----------------------------------------------


async def test_a_folder_named_like_a_store_marker_does_not_stop_the_search(env: Env) -> None:
    """A store is marked by a file. A folder of a marker's name at the top
    of the library (a timeline written to that path made one) had the search
    take the whole library for FrameFound's own storage and look nowhere."""
    (env.root / INCOMING_MARKER).mkdir()
    (env.root / INCOMING_MARKER / "note.xml").write_text("<xmeml/>")
    (env.root / "Coatesville" / INCOMING_MARKER).mkdir()
    asset_id = await catalogue(env, "To Sort/DJI_0070.MP4")
    sorted_to = move(env, "To Sort/DJI_0070.MP4", "Coatesville/2026/Drone/DJI_0070.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
