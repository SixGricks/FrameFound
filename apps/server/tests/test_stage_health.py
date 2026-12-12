"""Stage health (framefound/processing/health.py): a stage that fails on
everything it is given is reported, with its error and the fix where one is
known, and stops being reported by itself once it works again.

Written for 2026-11: PyAV 19 removed an argument faster-whisper passes,
every transcription failed until the fix of Dec 1, the Nov 2-4 interviews
had no transcripts, and the only sign was a list on the Processing page
that nobody had a reason to open. Before this there was no alert of any
kind for a failing stage: `stage_alerts` did not exist.

The job rows are written straight into the database, as the worker's task
shell leaves them (one per attempt; processing/tasks.py `_with_asset`).
"""

import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Derivative, Job, Library
from framefound.processing import health

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
AV_ERROR = "open() got an unexpected keyword argument 'metadata_errors'"


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'health.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "health-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        library = Library(name="GELCO", root_path="/Volumes/GELCO")
        session.add(library)
        await session.flush()
        session.info["library_id"] = library.id
        yield session
    await engine.dispose()
    get_settings.cache_clear()


async def _library(db: AsyncSession, name: str) -> uuid.UUID:
    """A second library beside the fixture's GELCO."""
    library = Library(name=name, root_path=f"/Volumes/{name}")
    db.add(library)
    await db.flush()
    return uuid.UUID(str(library.id))


async def _file(
    db: AsyncSession, library: uuid.UUID | None = None, media_type: str = "video"
) -> Asset:
    extension = "jpg" if media_type == "image" else "mp4"
    name = f"MVI_{uuid.uuid4().hex[:6]}.{extension.upper()}"
    asset = Asset(
        library_id=library or db.info["library_id"],
        relative_path=f"To Sort/{name}",
        filename=name,
        extension=extension,
        media_type=media_type,
        audio_codec="aac" if media_type == "video" else None,
        size_bytes=1000,
        mtime=NOW,
        availability="online",
        processing_status="ready",
    )
    db.add(asset)
    await db.flush()
    return asset


async def _history(
    db: AsyncSession,
    outcomes: str,
    *,
    stage: str = "transcribe_asset",
    newest: datetime = NOW - timedelta(minutes=5),
    step: timedelta = timedelta(minutes=2),
    error: str = AV_ERROR,
    attempts: int = 1,
    library: uuid.UUID | None = None,
    media_type: str = "video",
    files: list[Asset] | None = None,
) -> list[Asset]:
    """A stage's history, oldest first, one file a letter: `F` a file whose
    job failed (`attempts` times), `S` one whose job succeeded; then one
    row each of the kinds that count neither way for `x` (skipped), `a`
    (abandoned) and `r` (still running). The last letter's job started at
    `newest`, each earlier one `step` before the one after it. The files
    are new ones in `library` (GELCO unless given), or `files`: the same
    files given to the stage again, as a retry sweep does."""
    again = files
    files = []
    for index, letter in enumerate(outcomes):
        started = newest - step * (len(outcomes) - 1 - index)
        asset = again[index] if again else await _file(db, library, media_type)
        files.append(asset)
        status = {
            "F": "failed",
            "S": "succeeded",
            "x": "skipped",
            "a": "abandoned",
            "r": "running",
        }[letter]
        for attempt in range(attempts if letter == "F" else 1):
            db.add(
                Job(
                    task_name=stage,
                    asset_id=asset.id,
                    status=status,
                    error=error if letter == "F" else None,
                    started_at=started + timedelta(seconds=attempt),
                    finished_at=None if letter == "r" else started + timedelta(seconds=30),
                )
            )
    await db.flush()
    return files


# --- when a stage is failing ----------------------------------------------------


async def test_five_files_failing_one_after_another_raise_an_alert(db: AsyncSession) -> None:
    """What November needed: every transcription failed and nothing said so."""
    await _history(db, "SSFFFFF")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.stage == "transcribe_asset"
    assert alert.label == "Transcribing speech"
    assert (alert.failed, alert.of, alert.in_a_row) == (5, 7, 5)
    assert alert.window_hours == 24
    # The first failure of the run: five files, two minutes apart, the
    # newest five minutes ago.
    assert alert.since == NOW - timedelta(minutes=13)
    assert alert.error == AV_ERROR


async def test_four_files_failing_in_a_row_are_not_yet_an_alert(db: AsyncSession) -> None:
    """Four bad files in a card is a bad card; the banner is for a stage
    that fails whatever it is given."""
    await _history(db, "SSFFFF")
    assert await health.stage_alerts(db, now=NOW) == []


async def test_most_of_a_days_batch_failing_raises_an_alert(db: AsyncSession) -> None:
    """Six of ten failed, never five in a row: a stage that mostly fails
    must not hide behind the odd file that gets through."""
    await _history(db, "FFFSSFSFSF")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.failed, alert.of, alert.in_a_row) == (6, 10, 1)
    assert alert.window_hours == 24


async def test_half_of_a_days_batch_failing_is_not_most_of_it(db: AsyncSession) -> None:
    await _history(db, "FFSSFSFSSF")
    assert await health.stage_alerts(db, now=NOW) == []


async def test_a_batch_is_the_last_day_and_no_more(db: AsyncSession) -> None:
    """The same six of ten spread over two days leave five files in the
    last 24 hours, which is not a batch to judge."""
    await _history(db, "FFFSSFSFSF", step=timedelta(hours=5))
    assert await health.stage_alerts(db, now=NOW) == []


async def test_rows_without_an_outcome_count_neither_way(db: AsyncSession) -> None:
    """A skipped row is a hand-back or a no-op, an abandoned or running one
    has no verdict. They must neither make an alert nor break a run: a
    remote worker handing jobs back wrote hundreds of skipped rows a day."""
    await _history(db, "FFFFxxxxaarr")
    assert await health.stage_alerts(db, now=NOW) == []

    # The fifth failure, with skipped rows on both sides of it.
    await _history(db, "Fxxa", newest=NOW - timedelta(minutes=1), step=timedelta(seconds=10))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.failed, alert.of, alert.in_a_row) == (5, 5, 5)


async def test_one_file_retried_nine_times_is_one_failure(db: AsyncSession) -> None:
    """A failed job is retried and each retry writes a row: one unreadable
    recording leaves nine failed transcription rows. Counted as rows, that
    is a banner on every page about one file, for as long as nothing else
    is transcribed."""
    await _history(db, "SF", attempts=9)
    assert await health.stage_alerts(db, now=NOW) == []

    # Five files, three rows each, is five in a row and not fifteen.
    await _history(db, "FFFF", attempts=3, newest=NOW - timedelta(minutes=1))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.in_a_row == 5
    assert (alert.failed, alert.of) == (5, 6)


# --- when it clears -------------------------------------------------------------


async def test_the_alert_clears_once_five_files_in_a_row_succeed(db: AsyncSession) -> None:
    """After the fix the day's totals still say "most failed". The alert
    must go by itself once files go through, not a day later."""
    await _history(db, "FFFFFF", newest=NOW - timedelta(hours=2))
    assert len(await health.stage_alerts(db, now=NOW)) == 1

    # Four through: six of ten have failed today, so it is still up.
    await _history(db, "SSSS", newest=NOW - timedelta(minutes=30))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.failed, alert.of, alert.in_a_row) == (6, 10, 0)
    assert alert.since is None

    await _history(db, "S", newest=NOW - timedelta(minutes=20))
    assert await health.stage_alerts(db, now=NOW) == []

    # One bad file afterwards does not bring the morning's failures back.
    await _history(db, "F", newest=NOW - timedelta(minutes=10))
    assert await health.stage_alerts(db, now=NOW) == []


async def test_a_stage_that_still_fails_everything_is_not_forgotten(db: AsyncSession) -> None:
    """The scanner gives a file three turns and stops, so a broken stage
    goes quiet. Quiet is not mended: the Nov 2-4 failures must still be
    reported in December."""
    await _history(db, "SSFFFFFF", newest=datetime(2026, 11, 4, 16, 0, tzinfo=UTC))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.window_hours is None
    assert (alert.failed, alert.of, alert.in_a_row) == (6, 8, 6)
    assert alert.since == datetime(2026, 11, 4, 15, 50, tzinfo=UTC)
    [line] = health.alert_lines([alert])
    assert "6 of the last 8 files failed, 6 in a row since 2026-11-04 15:50 UTC" in line


async def test_a_run_longer_than_what_is_read_is_measured_to_its_start(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the newest rows of a stage are read. "Since when" is what says
    how much is missing, so a long run is followed back to where it began."""
    monkeypatch.setattr(health, "PROBE_ROWS", 8)
    first = NOW - timedelta(days=20)
    await _history(db, "SSS", newest=first - timedelta(hours=1))
    await _history(db, "F" * 30, newest=NOW - timedelta(hours=30), step=timedelta(hours=1))
    await _history(db, "F", newest=first, step=timedelta(0))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.in_a_row == 31
    assert alert.since == first
    assert not alert.more


async def test_the_days_count_is_only_given_for_a_whole_day(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saying "6 of 6 files failed in the last 24 hours" is a claim about
    the day. It was made when the day had begun with the stage working, and
    when the day held more rows than are read. Both are now counted as "the
    last N files", which is what was looked at."""
    await _history(db, "SSSSS", newest=NOW - timedelta(hours=3))
    await _history(db, "FFFFFF", newest=NOW - timedelta(minutes=5))
    [line] = health.alert_lines(await health.stage_alerts(db, now=NOW))
    assert "6 of the last 6 files failed, 6 in a row since 2026-12-11 11:45 UTC" in line

    # Twelve files failed today in another stage, and only eight rows are read.
    monkeypatch.setattr(health, "PROBE_ROWS", 8)
    await _history(db, "F" * 12, stage="extract_metadata", newest=NOW - timedelta(minutes=5))
    [reading, _] = await health.stage_alerts(db, now=NOW)
    assert reading.stage == "extract_metadata"
    assert health.counts(reading) == (
        "8 of the last 8 files failed, 12 in a row since 2026-12-11 11:33 UTC"
    )


# --- retries, lucky runs, and one library or kind failing ------------------------


async def _failed_posters(db: AsyncSession, files: list[Asset], error: str) -> None:
    """What the thumbnail stage leaves when ffmpeg cannot make a poster: the
    reason on the derivative, and a job that ended `succeeded`."""
    for asset in files:
        db.add(
            Derivative(
                asset_id=asset.id,
                kind="poster",
                relative_path=f"derivatives/{asset.id}/poster.jpeg",
                media_format="jpeg",
                status="failed",
                error=error,
            )
        )
    await db.flush()


async def test_a_retry_of_files_that_had_already_failed_is_not_a_new_run(
    db: AsyncSession,
) -> None:
    """Five recordings scattered through a batch of 105 cannot be decoded:
    5%, never two in a row, no alert. Then the scanner's transcript sweep
    hands the stage exactly those five again, one after another. The newest
    five rows were five files failing in a row, and the banner said the
    stage was failing, for good. A file the stage had already failed on
    before it last worked says nothing new about the stage."""
    bad: list[Asset] = []
    for batch in range(5):
        files = await _history(
            db,
            "S" * 10 + "F" + "S" * 10,
            newest=NOW - timedelta(hours=3) + timedelta(minutes=21 * batch),
            step=timedelta(minutes=1),
            error="Invalid data found when processing input",
        )
        bad.append(files[10])
    assert await health.stage_alerts(db, now=NOW) == []

    await _history(
        db,
        "FFFFF",
        files=bad,
        newest=NOW - timedelta(minutes=20),
        error="Invalid data found when processing input",
    )
    assert await health.stage_alerts(db, now=NOW) == []

    # Five files the stage has not met before, failing after them, are new.
    await _history(db, "FFFFF", newest=NOW - timedelta(minutes=5))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.in_a_row == 5
    assert alert.since == NOW - timedelta(minutes=13)


async def test_a_retry_of_files_no_poster_can_be_made_from_is_not_a_new_run(
    db: AsyncSession,
) -> None:
    """The same for thumbnails, where the failure is on the derivative: the
    visual repair sweep queues every ready file with no thumbnail an hour
    after it was indexed, so five odd clips in a batch came back together."""
    bad: list[Asset] = []
    for batch in range(5):
        files = await _history(
            db,
            "S" * 21,
            stage="generate_derivatives",
            newest=NOW - timedelta(hours=3) + timedelta(minutes=21 * batch),
            step=timedelta(minutes=1),
        )
        bad.append(files[10])
    await _failed_posters(db, bad, "The file could not be processed")
    assert await health.stage_alerts(db, now=NOW) == []

    await _history(
        db, "SSSSS", stage="generate_derivatives", files=bad, newest=NOW - timedelta(minutes=20)
    )
    assert await health.stage_alerts(db, now=NOW) == []
    # A month later, with nothing new processed, it is still not an alert.
    assert await health.stage_alerts(db, now=NOW + timedelta(days=30)) == []

    fresh = await _history(
        db, "SSSSS", stage="generate_derivatives", newest=NOW - timedelta(minutes=5)
    )
    await _failed_posters(db, fresh, "ffmpeg is not installed")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.label, alert.in_a_row) == ("Making thumbnails", 5)
    assert alert.error == "ffmpeg is not installed"


async def test_a_retry_whose_first_attempt_is_older_than_the_rows_read_is_still_a_retry(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the newest rows of a stage are read. In a batch larger than
    that, the first failure of a retried file lies further back, and the
    retry must not pass for a file the stage has just met."""
    monkeypatch.setattr(health, "PROBE_ROWS", 12)
    bad = await _history(db, "FFFFF", newest=NOW - timedelta(hours=5))
    await _history(db, "S" * 20, newest=NOW - timedelta(hours=3))
    await _history(db, "FFFFF", files=bad, newest=NOW - timedelta(minutes=20))
    assert await health.stage_alerts(db, now=NOW) == []


async def test_most_of_a_batch_failing_is_not_hidden_by_one_lucky_run(db: AsyncSession) -> None:
    """26 of 34 files failed in 70 minutes, with five in a row getting
    through in the middle. Those five wiped the 20 failures before them,
    and the nine files after were one short of a batch: no alert, with
    three files in four failing."""
    await _history(db, "F" * 20 + "SSSSS" + "FFSFFSFFS")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.failed, alert.of) == (26, 34)
    assert alert.window_hours == 24


async def test_a_library_whose_every_file_fails_is_reported_and_named(db: AsyncSession) -> None:
    """Two libraries processed at once: every one of GELCO's 30 files
    fails, between three of Intel's that succeed. Never five in a row and a
    quarter of the day's files, so nothing was said about a library that
    got no transcripts at all."""
    intel = await _library(db, "Intel")
    start = NOW - timedelta(hours=4)
    for index in range(30):
        at = start + timedelta(minutes=6 * index)
        await _history(db, "F", newest=at)
        await _history(db, "SSS", library=intel, newest=at + timedelta(minutes=4))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.stage == "transcribe_asset"
    assert alert.where == "in GELCO"
    assert (alert.failed, alert.of, alert.in_a_row) == (30, 30, 30)
    [line] = health.alert_lines([alert])
    assert line.startswith(
        "Transcribing speech is failing in GELCO: 30 of 30 files failed in the last 24 hours"
    )


async def test_successes_in_another_library_do_not_clear_a_librarys_alert(
    db: AsyncSession,
) -> None:
    """40 files of one import failed. Five files of any other library then
    went through and every sign of the 40 was gone."""
    await _history(db, "F" * 40, newest=NOW - timedelta(minutes=30), step=timedelta(minutes=1))
    intel = await _library(db, "Intel")
    await _history(db, "SSSSS", library=intel, newest=NOW - timedelta(minutes=5))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.where == "in GELCO"
    assert (alert.failed, alert.of, alert.in_a_row) == (40, 40, 40)

    # Five of the library's own files going through is what clears it.
    await _history(db, "SSSSS", newest=NOW - timedelta(minutes=1), step=timedelta(seconds=10))
    assert await health.stage_alerts(db, now=NOW) == []


async def test_a_stage_failing_in_every_library_is_not_pinned_on_one(db: AsyncSession) -> None:
    """The workers are shared: when both libraries fail, or the other has
    not been given a file since the failures began, no library is named."""
    intel = await _library(db, "Intel")
    await _history(db, "SSSSS", library=intel, newest=NOW - timedelta(days=20))
    await _history(db, "FFFFF", newest=NOW - timedelta(minutes=30))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.where == ""
    assert health.alert_lines([alert])[0].startswith("Transcribing speech is failing: ")

    await _history(db, "FFFFF", library=intel, newest=NOW - timedelta(minutes=5))
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.where == ""
    assert alert.in_a_row == 10


async def test_stills_going_through_do_not_clear_an_alert_about_videos(db: AsyncSession) -> None:
    """Posters come from ffmpeg and stills go through Pillow. With ffmpeg
    broken, six photographs in a row cleared the alert while every video of
    the batch had no thumbnail."""
    videos = await _history(
        db,
        "S" * 80,
        stage="generate_derivatives",
        newest=NOW - timedelta(minutes=30),
        step=timedelta(minutes=1),
    )
    await _failed_posters(db, videos, "ffmpeg is not installed")
    await _history(
        db,
        "SSSSSS",
        stage="generate_derivatives",
        media_type="image",
        newest=NOW - timedelta(minutes=5),
    )
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.where == "for videos"
    assert (alert.failed, alert.of) == (80, 80)
    [line] = health.alert_lines([alert])
    assert line.startswith("Making thumbnails is failing for videos: 80 of 80 files failed")


# --- the error, grouped, and the fix --------------------------------------------


def test_what_differs_from_file_to_file_is_taken_out_of_an_error() -> None:
    same = {
        health.group_error(text)
        for text in (
            "[Errno 2] No such file or directory: '/Volumes/GELCO/To Sort/MVI_5243.MP4'",
            "[Errno 13] No such file or directory: "
            "'/Volumes/GELCO/Coatesville CC/2026/Ground/MVI_5218.MP4'",
        )
    }
    assert same == {"[Errno <n>] No such file or directory: '<path>'"}
    assert (
        health.group_error("/Volumes/GELCO/To Sort/MVI_5243.MP4: Invalid data found (at 1024)")
        == "<path>: Invalid data found (at <n>)"
    )
    assert (
        health.group_error("Asset 3f2b8c1e-9a4d-4c2b-8f1e-0a1b2c3d4e5f: frame 5745 of 5746 lost")
        == "Asset <id>: frame <n> of <n> lost"
    )
    assert health.group_error("DJI_0027.MP4 has no audio stream") == "<file> has no audio stream"
    assert health.group_error("first line\nTraceback (most recent call last)") == "first line"
    assert health.group_error(None) == "no error recorded"
    assert len(health.group_error("x" * 600)) == health.ERROR_CHARS
    # The errors with a known fix read the same afterwards, so they match.
    assert health.group_error(AV_ERROR) == AV_ERROR
    for known in health.KNOWN_ERRORS:
        assert health.group_error(known.contains) == known.contains


async def test_errors_that_differ_only_by_path_or_number_are_one_error(db: AsyncSession) -> None:
    """300 files each failing with its own path in the message used to read
    as 300 different errors on the Processing page."""
    files = await _history(db, "FFFFFF")
    jobs = (await db.execute(Job.__table__.select())).all()
    assert len(jobs) == len(files)
    for index, asset in enumerate(files[:5]):
        await db.execute(
            Job.__table__.update()
            .where(Job.asset_id == asset.id)
            .values(error=f"Only {index}.{index} GB free on /Volumes/Store/{asset.filename}")
        )
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.error == "Only <n> GB free on <path>"
    assert (alert.error_files, alert.failed) == (5, 6)
    [line] = health.alert_lines([alert])
    assert 'Error (on 5 of them): "Only <n> GB free on <path>"' in line


async def test_the_pyav_failure_comes_with_its_fix(db: AsyncSession) -> None:
    """December's fault, and what docs/mac.md says to do about it."""
    await _history(db, "FFFFF")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.cause == "pyav-19"
    assert alert.fix is not None
    for words in (
        "PyAV 19 removed an argument faster-whisper passes",
        "`framefound update`",
        "PyAV below 19",
        "`framefound ops requeue_transcripts --library <name>`",
        "--apply",
    ):
        assert words in alert.fix
    [line] = health.alert_lines([alert])
    assert line.startswith(
        "Transcribing speech is failing: 5 of 5 files failed in the last 24 hours, "
        "5 in a row since 2026-12-11 11:47 UTC. "
        f'Error: "{AV_ERROR}". Fix: PyAV 19 removed'
    )


async def test_an_error_nobody_has_met_says_where_to_look(db: AsyncSession) -> None:
    await _history(db, "FFFFF", stage="sample_frames", error="No frame could be extracted")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.fix is None and alert.cause is None
    [line] = health.alert_lines([alert])
    assert line.startswith("Sampling frames is failing: 5 of 5 files failed")
    assert line.endswith(
        "No fix is recorded for this error. The Processing page lists the newest failures."
    )


async def test_no_list_is_promised_for_a_stage_whose_failures_are_not_failed_jobs(
    db: AsyncSession,
) -> None:
    """A thumbnail or proxy that could not be made is written on the file
    it would have been, and its job ends `succeeded`. The Processing page
    lists failed jobs, so "The Processing page lists each failure" sent the
    reader to a list that held none of them."""
    files = await _history(db, "SSSSSS", stage="generate_derivatives")
    await _failed_posters(db, files, "ffmpeg exited 1: moov atom not found")
    [alert] = await health.stage_alerts(db, now=NOW)
    assert health.what_to_do(alert) == "No fix is recorded for this error."
    [line] = health.alert_lines([alert])
    assert line.endswith('Error: "ffmpeg exited <n>: moov atom not found". ' + health.NO_FIX)
    assert "Processing page" not in line


async def test_a_fix_several_stages_share_is_given_once(db: AsyncSession) -> None:
    """A full preview disk stops three stages with one error. The same 190
    bytes of fix were printed on each line, in every `overview`."""
    low = "Only 3.2 GB free for previews; generation pauses below 5 GB"
    for stage in ("generate_derivatives", "generate_proxy", "sample_frames"):
        await _history(db, "FFFFF", stage=stage, error=low)
    await _history(db, "FFFFF")  # and one with a cause, and a fix, of its own
    lines = health.alert_lines(await health.stage_alerts(db, now=NOW))
    assert [line.split(" is failing")[0] for line in lines] == [
        "Making thumbnails",
        "Making video proxies",
        "Sampling frames",
        "Transcribing speech",
    ]
    assert "Fix: The disk that holds previews is below its free-space floor" in lines[0]
    assert lines[1].endswith("Fix: the same as for Making thumbnails.")
    assert lines[2].endswith("Fix: the same as for Making thumbnails.")
    assert "".join(lines).count("FRAMEFOUND_MIN_FREE_GB") == 1
    assert "Fix: PyAV 19 removed" in lines[3]


async def test_a_full_preview_disk_is_named_as_the_cause(db: AsyncSession) -> None:
    await _history(
        db,
        "FFFFF",
        stage="generate_derivatives",
        error="Only 3.2 GB free for previews; generation pauses below 5 GB",
    )
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.cause == health.LOW_SPACE
    assert alert.fix is not None and "FRAMEFOUND_MIN_FREE_GB" in alert.fix


# --- thumbnails and proxies -----------------------------------------------------


async def test_a_proxy_ffmpeg_could_not_make_is_a_failure(db: AsyncSession) -> None:
    """When ffmpeg fails, the reason goes on the derivative and the job ends
    `succeeded`. From the job rows alone "ffmpeg is not installed" on every
    clip is a healthy stage."""
    files = await _history(db, "SSSSS", stage="generate_proxy")
    for asset in files:
        db.add(
            Derivative(
                asset_id=asset.id,
                kind="proxy",
                relative_path=f"proxies/{asset.id}.mp4",
                media_format="mp4",
                status="failed",
                error="ffmpeg is not installed",
            )
        )
    await db.flush()
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.stage == "generate_proxy"
    assert alert.label == "Making video proxies"
    assert (alert.failed, alert.in_a_row, alert.error) == (5, 5, "ffmpeg is not installed")


async def test_a_clip_no_decoder_here_can_read_is_not_a_failing_stage(db: AsyncSession) -> None:
    """Blackmagic RAW gets no proxy on this install, by design, and every
    such clip is marked failed with that reason. A card of BRAW must not
    put a banner up, nor count as proof that proxies work."""
    files = await _history(db, "FFFFSSSSSSS", stage="generate_proxy", error="disk error")
    for asset in files[4:]:
        db.add(
            Derivative(
                asset_id=asset.id,
                kind="proxy",
                relative_path=f"proxies/{asset.id}.mp4",
                media_format="mp4",
                status="failed",
                error="BRAW proxies arrive with the GPU upgrade",
            )
        )
    await db.flush()
    assert await health.stage_alerts(db, now=NOW) == []

    # With the BRAW clips counting neither way, a fifth real failure before
    # them makes five in a row.
    await _history(
        db, "F", stage="generate_proxy", error="disk error", newest=NOW - timedelta(hours=1)
    )
    [alert] = await health.stage_alerts(db, now=NOW)
    assert (alert.failed, alert.of, alert.in_a_row) == (5, 5, 5)


# --- the list of stages ---------------------------------------------------------


def test_every_stage_that_writes_job_rows_is_checked() -> None:
    """A stage with no entry in `STAGES` is never looked at, which is how a
    new one would fail in silence again."""
    source = (Path(health.__file__).parent / "tasks.py").read_text(encoding="utf-8")
    written = set(re.findall(r'_with_asset\(\s*"(\w+)"', source))
    written |= set(re.findall(r'task_name="(\w+)"', source))
    assert written, "processing/tasks.py no longer names its stages the way this test reads"
    assert written == set(health.STAGES), (
        "processing/health.py STAGES must list exactly the stages tasks.py records jobs for"
    )


async def test_several_failing_stages_come_in_pipeline_order(db: AsyncSession) -> None:
    await _history(db, "FFFFF")
    await _history(db, "FFFFF", stage="extract_metadata", error="The file could not be processed")
    alerts = await health.stage_alerts(db, now=NOW)
    assert [alert.stage for alert in alerts] == ["extract_metadata", "transcribe_asset"]
    assert await health.stage_alerts(db) != []  # and with the clock's own "now"
