"""`framefound ops ingest_times`: how long each ingest stage took on a batch.

Phase 2 of the December work is about speed, and the brief asks for times a
stage before and after. The benchmark tool timed searches only; nothing said
how long transcription or a proxy took on the Dec 10 files. Every job row
has held those times all along. These tests pin what is read from them.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, AuditLog, Job, Library
from framefound.ops import ingest_times as tool

BASE = datetime(2026, 12, 10, 22, 0, tzinfo=UTC)


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'times.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "times-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
    get_settings.cache_clear()


async def _library(db: AsyncSession, name: str = "GELCO", zone: str | None = None) -> Library:
    library = Library(name=name, root_path=f"/Volumes/{name}", time_zone=zone)
    db.add(library)
    await db.flush()
    return library


async def _file(db: AsyncSession, library: Library, rel: str, **kwargs: object) -> Asset:
    fields: dict = {
        "media_type": "video",
        "availability": "online",
        "processing_status": "ready",
        "duration_s": 120.0,
        "size_bytes": 2_000_000_000,
        "first_indexed_at": BASE,
        "captured_at": datetime(2026, 12, 10, 14, 20, tzinfo=UTC),
        **kwargs,
    }
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=PurePosixPath(rel).name,
        extension=PurePosixPath(rel).suffix.lstrip(".").lower(),
        mtime=BASE,
        **fields,
    )
    db.add(asset)
    await db.flush()
    return asset


def _job(
    asset: Asset, stage: str, seconds: float, *, after_s: float = 60, status: str = "succeeded"
) -> Job:
    start = BASE + timedelta(seconds=after_s)
    return Job(
        task_name=stage,
        asset_id=asset.id,
        status=status,
        started_at=start,
        finished_at=start + timedelta(seconds=seconds),
    )


def _stage(report: tool.Report, kind: str, stage: str) -> tool.StageTimes:
    [part] = [p for p in report.kinds if p.kind == kind]
    [entry] = [s for s in part.stages if s.stage == stage]
    return entry


async def test_each_stage_is_timed_from_its_job_rows(db: AsyncSession) -> None:
    """Three interviews: transcription took 60, 120 and 300 s on two minutes
    of footage each. The table says so, and how that sits against the
    footage's own length."""
    gelco = await _library(db)
    for index, seconds in enumerate((60, 120, 300)):
        clip = await _file(db, gelco, f"Coatesville/2026/Interview/MVI_52{index}.MP4")
        db.add(_job(clip, "transcribe_asset", seconds))
        db.add(_job(clip, "extract_metadata", 2))
    await db.commit()

    report = await tool.measure(db, library_name="gelco")
    speech = _stage(report, "video", "transcribe_asset")
    assert (speech.files, speech.median_s, speech.p95_s, speech.max_s, speech.total_s) == (
        3,
        120,
        300,
        300,
        480,
    )
    assert speech.times_real_time == pytest.approx(360 / 480)
    # Reading a file's details is not set against its length.
    assert _stage(report, "video", "extract_metadata").times_real_time is None
    text = tool.render(report)
    assert "GELCO: 3 files (every file)" in text
    assert "Videos: 3 files, 6.0 GB, 6 min 00 s of footage" in text
    [line] = [x for x in text.splitlines() if x.strip().startswith("Transcribing speech")]
    assert line.split()[2:] == [
        "3",
        "2",
        "min",
        "00",
        "s",
        "5",
        "min",
        "00",
        "s",
        "5",
        "min",
        "00",
        "s",
        "8",
        "min",
        "00",
        "s",
        "0.8x",
    ]


async def test_the_run_that_worked_is_the_one_timed(db: AsyncSession) -> None:
    """Transcription failed for a month and then worked. The failed tries
    are counted, and the time is the successful run's, the newest one."""
    gelco = await _library(db)
    clip = await _file(db, gelco, "To Sort/MVI_5249.MP4")
    for attempt in range(4):
        db.add(_job(clip, "transcribe_asset", 1, after_s=attempt, status="failed"))
    db.add(_job(clip, "transcribe_asset", 200, after_s=100))
    db.add(_job(clip, "transcribe_asset", 90, after_s=900))
    db.add(_job(clip, "generate_proxy", 0.1, status="skipped"))
    running = _job(clip, "describe_shots", 0, status="running")
    running.finished_at = None
    db.add(running)
    await db.commit()

    report = await tool.measure(db, library_name="GELCO")
    speech = _stage(report, "video", "transcribe_asset")
    assert (speech.files, speech.total_s, speech.failed_attempts) == (1, 90, 4)
    assert report.still_running == 1
    text = tool.render(report)
    assert "4 failed attempt(s), not timed" in text
    assert "1 job(s) are still running and are not counted." in text
    # A stage that was only ever skipped has no row of its own.
    [part] = report.kinds
    assert [s.stage for s in part.stages] == ["transcribe_asset"]


async def test_stills_and_videos_are_reported_apart(db: AsyncSession) -> None:
    gelco = await _library(db)
    clip = await _file(db, gelco, "To Sort/DJI_0027.MP4")
    still = await _file(
        db, gelco, "To Sort/DJI_0101.JPG", media_type="image", duration_s=None, size_bytes=9_000_000
    )
    db.add(_job(clip, "generate_derivatives", 14))
    db.add(_job(still, "generate_derivatives", 0.4))
    await db.commit()

    report = await tool.measure(db, library_name="GELCO")
    assert [(p.kind, p.files) for p in report.kinds] == [("video", 1), ("image", 1)]
    assert _stage(report, "video", "generate_derivatives").median_s == 14
    assert _stage(report, "image", "generate_derivatives").median_s == pytest.approx(0.4)
    assert "Stills: 1 file, 9 MB" in tool.render(report)


async def test_a_day_is_the_librarys_day(db: AsyncSession) -> None:
    """Dec 10 in New York runs to 05:00 UTC on the 11th. An evening
    interview belongs to the 10th; the next morning's clip does not."""
    gelco = await _library(db, zone="America/New_York")
    evening = await _file(
        db, gelco, "a/MVI_5249.MP4", captured_at=datetime(2026, 12, 11, 2, 15, tzinfo=UTC)
    )
    await _file(db, gelco, "a/MVI_5300.MP4", captured_at=datetime(2026, 12, 11, 14, 0, tzinfo=UTC))
    await _file(db, gelco, "a/untimed.MP4", captured_at=None)
    db.add(_job(evening, "extract_metadata", 1))
    await db.commit()

    report = await tool.measure(db, library_name="GELCO", captured_on="2026-12-10")
    assert report.files == 1
    assert report.chosen == "captured on 2026-12-10; dates in America/New_York"


async def test_a_folder_and_a_catalogued_window_narrow_the_batch(db: AsyncSession) -> None:
    gelco = await _library(db)
    await _file(db, gelco, "To Sort/a.MP4")
    await _file(db, gelco, "To Sort/sub/b.MP4")
    await _file(db, gelco, "To Sort 2/c.MP4")
    await _file(db, gelco, "To Sort/old.MP4", first_indexed_at=BASE - timedelta(days=30))
    await db.commit()

    in_folder = await tool.measure(db, library_name="GELCO", folder="To Sort/")
    assert in_folder.files == 3
    recent = await tool.measure(
        db, library_name="GELCO", folder="To Sort", indexed_after="2026-12-01"
    )
    assert recent.files == 2
    assert recent.chosen == (
        "folder To Sort, catalogued from 2026-12-01; "
        "dates in UTC, as the library has no time zone set"
    )


async def test_a_sort_log_names_the_batch_by_where_each_file_is_now(
    db: AsyncSession, tmp_path: Path
) -> None:
    """The Dec 10 files were sorted into course folders. The sort log's
    `to` column is where they are; a path on the share is cut down to the
    part inside the library, and one that has moved again is said."""
    gelco = await _library(db)
    kept = await _file(db, gelco, "Coatesville CC/2026/Drone/DJI_0027.MP4")
    await _file(db, gelco, "Coatesville CC/2026/Drone/DJI_0099.MP4")
    db.add(_job(kept, "generate_proxy", 48))
    await db.commit()
    log = tmp_path / "_sort_log_2026-12-10.csv"
    log.write_text(
        "from,to,reason\n"
        '"/Volumes/GELCO/To Sort/DJI_0027.MP4",'
        '"/Volumes/GELCO/Coatesville CC/2026/Drone/DJI_0027.MP4","gps, drone"\n'
        "/Volumes/GELCO/To Sort/MVI_5218.MP4,/Volumes/GELCO/Gone/MVI_5218.MP4,interview\n",
        encoding="utf-8",
    )

    report = await tool.measure(db, library_name="GELCO", paths=tool.paths_in(log))
    assert (report.files, report.not_found) == (1, ["Gone/MVI_5218.MP4"])
    assert _stage(report, "video", "generate_proxy").times_real_time == pytest.approx(2.5)
    assert "Not in the catalogue under that path: 1 (Gone/MVI_5218.MP4)." in tool.render(report)

    plain = tmp_path / "files.txt"
    plain.write_text("GELCO/Coatesville CC/2026/Drone/DJI_0099.MP4\n\n", encoding="utf-8")
    assert (await tool.measure(db, library_name="GELCO", paths=tool.paths_in(plain))).files == 1


async def test_the_slowest_files_are_named_when_asked(db: AsyncSession) -> None:
    gelco = await _library(db)
    for name, seconds in (("a.MP4", 10), ("b.MP4", 400), ("c.MP4", 90)):
        db.add(_job(await _file(db, gelco, f"To Sort/{name}"), "generate_proxy", seconds))
    await db.commit()

    report = await tool.measure(db, library_name="GELCO", slowest=2)
    assert _stage(report, "video", "generate_proxy").slowest == [
        ("To Sort/b.MP4", 400),
        ("To Sort/c.MP4", 90),
    ]
    assert "6 min 40 s  To Sort/b.MP4" in tool.render(report)


async def test_the_wait_in_the_queue_shows_in_catalogued_to_done(db: AsyncSession) -> None:
    """A stage's time is the worker's. A clip that waited two hours for a
    ten-second stage took two hours to be ready, and that is said apart."""
    gelco = await _library(db)
    clip = await _file(db, gelco, "To Sort/MVI_5218.MP4")
    db.add(_job(clip, "transcribe_asset", 10, after_s=7200))
    await db.commit()

    report = await tool.measure(db, library_name="GELCO")
    [part] = report.kinds
    assert part.to_done_median_s == 7210
    assert "Catalogued to last stage done: median 2 h 00 min" in tool.render(report)


async def test_nothing_is_written_and_a_wrong_name_or_date_gets_a_next_step(
    db: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    gelco = await _library(db)
    clip = await _file(db, gelco, "To Sort/MVI_5218.MP4")
    db.add(_job(clip, "transcribe_asset", 10))
    await db.commit()

    assert await tool.main(["--library", "GELCO", "--folder", "To Sort"]) == 0
    assert "Transcribing speech" in capsys.readouterr().out
    assert await tool.main(["--library", "GELCO", "--folder", "Nowhere"]) == 1
    assert "Nothing matched." in capsys.readouterr().out
    assert (await db.execute(select(func.count()).select_from(AuditLog))).scalar_one() == 0
    assert (await db.execute(select(func.count()).select_from(Job))).scalar_one() == 1

    with pytest.raises(tool.CannotReport, match="No library named 'Gelko'. Libraries: GELCO."):
        await tool.measure(db, library_name="Gelko")
    with pytest.raises(tool.CannotReport, match="--captured-on 'Dec 10' is not a date"):
        await tool.measure(db, library_name="GELCO", captured_on="Dec 10")
    with pytest.raises(tool.CannotReport, match="--indexed-after 'soon' is not a date or a time"):
        await tool.measure(db, library_name="GELCO", indexed_after="soon")


async def test_a_large_batch_is_measured_in_one_pass(db: AsyncSession) -> None:
    """Each file's last finish was found by reading every job again for
    every file: 2,000 files with nine stages each took over nine seconds,
    on the API's event loop. One pass now; this many must be quick."""
    import time

    gelco = await _library(db)
    for index in range(1500):
        clip = await _file(db, gelco, f"Batch/CLIP_{index:04d}.MP4")
        for stage in tool.STAGES:
            db.add(_job(clip, stage, 5))
    await db.commit()

    began = time.perf_counter()
    report = await tool.measure(db, library_name="GELCO")
    took = time.perf_counter() - began
    [videos] = report.kinds
    assert videos.files == 1500 and videos.to_done_median_s == 65
    print(f"measured in {took:.2f} s")
    assert took < 4, f"{took:.1f} s for 1,500 files"
