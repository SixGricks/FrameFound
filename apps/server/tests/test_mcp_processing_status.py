"""`processing_status` through the connector (framefound/mcp/status.py).

Two things Claude could not see before it. On Dec 10, 142 files were copied
into GELCO's To Sort: nothing said which had arrived or what each still
waited for, MVI_5243 had come over as 0 bytes with no warning, and twice the
person at the keyboard was asked to press Scan now. And for the whole of
November every transcription failed while the connector had nothing to say.

The catalogue rows are written straight into the database, as the scanner
and the workers would leave them. Before this tool there was nothing to
call: every test here failed with "Unknown tool".
"""

import os
import re
import shutil
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_mcp import _text, connect, env, serving  # noqa: F401 - pytest fixture

from framefound.db.models import Asset, Derivative, Job, Library, Scan, Transcript
from framefound.mcp import status

AV_ERROR = "open() got an unexpected keyword argument 'metadata_errors'"


def _now() -> datetime:
    return datetime.now(UTC)


def _root(name: str) -> Path:
    """Where the library `name` is mounted in this test: a folder with
    something in it, as a mounted share has."""
    return Path(os.environ["FRAMEFOUND_MEDIA_ROOT"]) / name.lower()


async def _gelco(env: dict, name: str = "GELCO", **settings: Any) -> uuid.UUID:  # noqa: F811
    (_root(name) / "To Sort").mkdir(parents=True, exist_ok=True)
    async with env["factory"]() as db:
        library = Library(name=name, root_path=str(_root(name)), **settings)
        db.add(library)
        await db.commit()
        return uuid.UUID(str(library.id))


async def _file(
    env: dict,  # noqa: F811
    library_id: uuid.UUID,
    path: str,
    *,
    minutes_ago: float = 60,
    made: tuple[str, ...] = (),
    heard: bool = False,
    **fields: Any,
) -> uuid.UUID:
    """A catalogued video at `path`, with the derivatives in `made` ready
    (`proxy!` for one that failed) and a transcript when `heard`."""
    values: dict[str, Any] = {
        "extension": path.rsplit(".", 1)[-1].lower(),
        "media_type": "video",
        "video_codec": "h264",
        "audio_codec": "aac",
        "size_bytes": 2_500_000_000,
        "availability": "online",
        "processing_status": "ready",
        **fields,
    }
    async with env["factory"]() as db:
        asset = Asset(
            library_id=library_id,
            relative_path=path,
            filename=path.rsplit("/", 1)[-1],
            mtime=_now(),
            first_indexed_at=_now() - timedelta(minutes=minutes_ago),
            **values,
        )
        db.add(asset)
        await db.flush()
        for kind in made:
            db.add(
                Derivative(
                    asset_id=asset.id,
                    kind=kind.rstrip("!"),
                    relative_path=f"derivatives/{asset.id}/{kind.rstrip('!')}",
                    media_format="mp4",
                    status="failed" if kind.endswith("!") else "ready",
                )
            )
        if heard:
            db.add(Transcript(asset_id=asset.id, language="en", model_name="small"))
        await db.commit()
        return uuid.UUID(str(asset.id))


async def _failed_transcriptions(env: dict, library_id: uuid.UUID, files: int) -> None:  # noqa: F811
    for index in range(files):
        asset_id = await _file(env, library_id, f"Lehigh CC/2026/Interview/MVI_49{index:02}.MP4")
        async with env["factory"]() as db:
            db.add(
                Job(
                    task_name="transcribe_asset",
                    asset_id=asset_id,
                    status="failed",
                    error=AV_ERROR,
                    started_at=_now() - timedelta(minutes=20 + index),
                    finished_at=_now(),
                )
            )
            await db.commit()


@asynccontextmanager
async def _asking(env: dict) -> AsyncIterator[Callable[..., Awaitable[Any]]]:  # noqa: F811
    """`ask(**arguments)` calls the tool with the read-only token: it needs
    no other scope. One connection for the whole test, because the app's MCP
    transport can be started only once."""
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:

        async def ask(**arguments: Any) -> Any:
            return await session.call_tool("processing_status", arguments)

        yield ask


# --- seeing files arrive -----------------------------------------------------------


async def test_a_file_just_copied_in_heads_the_newest_arrivals(env: dict) -> None:  # noqa: F811
    """On Dec 10 the only way to learn that a copy had been catalogued was
    to search for it. The newest arrivals come first, each with what it
    still waits for."""
    gelco = await _gelco(env)
    done = await _file(
        env,
        gelco,
        "To Sort/DJI_0027.MP4",
        minutes_ago=200,
        made=("thumbnail", "proxy", "motion"),
        heard=True,
    )
    failed = await _file(
        env, gelco, "To Sort/MVI_5218.MP4", minutes_ago=31, made=("thumbnail", "proxy!")
    )
    still = await _file(
        env,
        gelco,
        "To Sort/day 2/IMG_0412.JPG",
        minutes_ago=9,
        media_type="image",
        video_codec=None,
        audio_codec=None,
    )
    new = await _file(
        env, gelco, "To Sort/MVI_5252.MP4", minutes_ago=2, processing_status="pending"
    )
    await _file(env, gelco, "Coatesville CC/2026/Drone/DJI_0001.MP4", minutes_ago=1)

    async with _asking(env) as ask:
        folder = await ask(library="gelco", folder="To Sort")
        library = await ask(library="GELCO", limit=1)

    assert not folder.is_error
    lines = _text(folder).splitlines()
    assert lines[0] == "GELCO / To Sort: 4 files: 3 ready, 1 pending"
    at = lines.index(
        "Newest arrivals, 4 shown, each under what it still waits for | id file | catalogued"
    )
    assert lines[at + 1 :] == [
        "waits to be read:",
        f"  {str(new)[:8]} MVI_5252.MP4 | 2 min ago",
        "waits for thumbnail:",
        f"  {str(still)[:8]} day 2/IMG_0412.JPG | 9 min ago",
        "waits for proxy (failed), transcript, shot analysis:",
        f"  {str(failed)[:8]} MVI_5218.MP4 | 31 min ago",
        "waits for nothing:",
        f"  {str(done)[:8]} DJI_0027.MP4 | 3 h ago",
    ]
    # Of the files already read: the proxy that failed, the one clip with
    # sound and no transcript, the one proxy whose shots are not analysed
    # (none here: the clip with a proxy has its motion track).
    assert (
        "Still to do, of the files already read: 1 proxy (1 failed last time), "
        "1 transcript, 0 shot analyses; thumbnails, frames and the visual index "
        "are not counted." in lines
    )

    # `limit` is how many arrivals; the whole library names the folder too.
    lines = _text(library).splitlines()
    assert lines[0] == "GELCO: 5 files: 4 ready, 1 pending"
    assert lines[-3].startswith("Newest arrivals, 1 shown")
    assert lines[-1].endswith(" Coatesville CC/2026/Drone/DJI_0001.MP4 | 1 min ago")


async def test_a_hot_folder_with_nothing_in_it_is_empty_not_unknown(env: dict) -> None:  # noqa: F811
    """To Sort is empty between shoots, and that is when it is asked about:
    "is my copy in yet?" must not be answered "no such folder"."""
    gelco = await _gelco(env, scan_interval_minutes=360)
    async with env["factory"]() as db:
        db.add(
            Scan(
                library_id=gelco,
                status="completed",
                created_at=_now() - timedelta(hours=3),
                finished_at=_now() - timedelta(hours=3),
                files_seen=5210,
                files_new=142,
            )
        )
        db.add(Scan(library_id=gelco, status="pending", folder="To Sort"))
        await db.commit()

    async with _asking(env) as ask:
        result = await ask(library="GELCO", folder="to sort/")
    assert not result.is_error
    lines = _text(result).splitlines()
    assert lines[0] == "GELCO / To Sort: no files catalogued"
    [scans] = [line for line in lines if line.startswith("GELCO: last scan")]
    assert "finished 3 h ago" in scans and "142 new" in scans
    assert "a scan of To Sort is waiting to start" in scans
    assert "New files in To Sort are picked up within minutes without a scan" in scans
    assert "the whole library is scanned every 6 h" in scans
    assert not any(line.startswith("Newest arrivals") for line in lines)


async def test_files_the_last_scan_left_for_later_are_counted(env: dict) -> None:  # noqa: F811
    """A scan passes over a file still being copied. Its line said "3 new"
    and nothing of the two it left, so a copy in progress looked missed."""
    gelco = await _gelco(env)
    async with env["factory"]() as db:
        db.add(
            Scan(
                library_id=gelco,
                status="completed",
                created_at=_now() - timedelta(minutes=2),
                finished_at=_now() - timedelta(minutes=2),
                files_seen=5,
                files_new=3,
                files_deferred=2,
            )
        )
        db.add(
            Scan(
                library_id=gelco,
                status="completed",
                created_at=_now() - timedelta(hours=9),
                finished_at=_now() - timedelta(hours=9),
                files_seen=5,
            )
        )
        await db.commit()
    async with _asking(env) as ask:
        lines = _text(await ask(library="GELCO")).splitlines()
    [scans] = [line for line in lines if line.startswith("GELCO: last scan")]
    assert "5 seen, 3 new, 0 missing, 2 too fresh and being watched" in scans


# --- what is wrong -----------------------------------------------------------------


async def test_a_damaged_file_is_reported_with_its_reason(env: dict) -> None:  # noqa: F811
    """MVI_5243 came over as 0 bytes and sat in To Sort with no warning."""
    gelco = await _gelco(env)
    broken = await _file(
        env,
        gelco,
        "To Sort/MVI_5243.MP4",
        minutes_ago=4,
        size_bytes=0,
        processing_status="damaged",
        damaged="zero length",
    )
    await _file(env, gelco, "To Sort/MVI_5244.MP4", made=("thumbnail",))

    async with _asking(env) as ask:
        folder = _text(await ask(library="GELCO", folder="To Sort"))
        everything = _text(await ask())

    heading = (
        "Damaged: 1 file, not processed. A fresh copy over the same name is read again by itself."
    )
    lines = folder.splitlines()
    assert lines[0] == "GELCO / To Sort: 2 files: 1 damaged, 1 ready"
    assert lines[lines.index(heading) + 1] == f"  {str(broken)[:8]} MVI_5243.MP4: zero length (0 B)"
    # Among the arrivals the reason is not printed a second time.
    at = lines.index("damaged:")
    assert lines[at + 1] == f"  {str(broken)[:8]} MVI_5243.MP4 | 4 min ago"
    assert folder.count("zero length") == 1
    # Asked about everything, the line says which library and where.
    lines = everything.splitlines()
    assert (
        lines[lines.index(heading) + 1]
        == f"  {str(broken)[:8]} GELCO: To Sort/MVI_5243.MP4: zero length (0 B)"
    )


async def test_a_failing_stage_is_named_with_its_error_and_fix(env: dict) -> None:  # noqa: F811
    """Every transcription failed for a month and Claude found out from a
    web page. Now the status says so, and `overview` does at first call."""
    gelco = await _gelco(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        quiet = _text(await session.call_tool("processing_status", {}))
        await _failed_transcriptions(env, gelco, files=6)
        # A stage is failing wherever it is asked about: the workers are shared.
        elsewhere = _text(await session.call_tool("processing_status", {"library": "Intel"}))
        here = _text(await session.call_tool("processing_status", {"library": "GELCO"}))
        overview = (await session.call_tool("overview", {})).structured_content

    assert "No stage is failing." in quiet
    assert "No stage is failing." not in elsewhere
    [failing] = [line for line in elsewhere.splitlines() if " is failing: " in line]
    assert failing.startswith(
        "Transcribing speech is failing: 6 of 6 files failed in the last 24 hours, 6 in a row"
    )
    assert f'Error: "{AV_ERROR}"' in failing
    assert "Fix: PyAV 19 removed an argument faster-whisper passes" in failing
    assert "`framefound ops requeue_transcripts --library <name>`" in failing
    assert failing in here.splitlines()
    assert "6 transcripts (6 failed before)" in here
    assert overview["health"] == [failing, INTEL_AWAY]


async def test_the_answer_stays_under_2_kb_for_a_folder_of_150_files(env: dict) -> None:  # noqa: F811
    """Short answers are the point: the Dec 10 calls returned 30-115 KB
    each. A full folder with a damaged file in it and a stage failing is
    the long case, and it must still fit."""
    gelco = await _gelco(env, scan_interval_minutes=360)
    async with env["factory"]() as db:
        for index in range(148):
            name = f"DJI_20261210{index:06}_{index:04}_D.MP4"
            db.add(
                Asset(
                    library_id=gelco,
                    relative_path=f"To Sort/{name}",
                    filename=name,
                    extension="mp4",
                    media_type="video",
                    audio_codec="aac",
                    size_bytes=1_800_000_000,
                    mtime=_now(),
                    first_indexed_at=_now() - timedelta(minutes=5 + index),
                    availability="online",
                    processing_status="ready" if index > 3 else "pending",
                )
            )
        db.add(
            Scan(
                library_id=gelco,
                status="completed",
                finished_at=_now() - timedelta(minutes=40),
                files_seen=12_480,
                files_new=142,
            )
        )
        await db.commit()
    await _file(
        env,
        gelco,
        "To Sort/MVI_5243.MP4",
        size_bytes=0,
        processing_status="damaged",
        damaged="zero length",
    )
    await _file(env, gelco, "To Sort/MVI_5249.MP4", made=("thumbnail", "proxy"), heard=True)
    await _failed_transcriptions(env, gelco, files=6)

    async with _asking(env) as ask:
        text = _text(await ask(library="GELCO", folder="To Sort"))
        most = _text(await ask(library="GELCO", folder="To Sort", limit=500))
    assert text.startswith("GELCO / To Sort: 150 files: 145 ready, 4 pending, 1 damaged")
    assert "Newest arrivals, 10 shown" in text
    assert "zero length" in text and "Transcribing speech is failing" in text
    assert len(text.encode()) < 2048, len(text.encode())
    # However many are asked for, a call looks at no more than fifty, and
    # shows as many of them as fit under 4 KB with a count of the rest.
    shown = int(re.search(r"Newest arrivals, (\d+) shown", most).group(1))  # type: ignore[union-attr]
    left_out = re.search(r"\n(\d+) more left out to keep this answer short", most)
    assert shown + (int(left_out.group(1)) if left_out else 0) == 50
    assert shown >= 40
    assert len(most.encode()) < 4096, len(most.encode())


async def test_an_unreachable_queue_is_said_and_a_reachable_one_is_counted(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The test machine has no broker. The Processing page shows that as a
    dash; an answer that just left the queues out would read as "idle"."""
    gelco = await _gelco(env)
    asset_id = await _file(env, gelco, "To Sort/MVI_5252.MP4")
    async with env["factory"]() as db:
        db.add(Job(task_name="transcribe_asset", asset_id=asset_id, status="running"))
        # Left "running" by a worker that died: not work in progress.
        db.add(
            Job(
                task_name="generate_proxy",
                asset_id=asset_id,
                status="running",
                started_at=_now() - timedelta(hours=9),
            )
        )
        await db.commit()

    class Broker:
        async def llen(self, name: str) -> int:
            return {"transcribe": 12, "media": 3}.get(name, 0)

        async def aclose(self) -> None:
            return None

    async with _asking(env) as ask:
        unreachable = _text(await ask(library="GELCO"))
        monkeypatch.setattr("redis.asyncio.from_url", lambda *args, **kwargs: Broker())
        reachable = _text(await ask())

    assert (
        "Queues: the broker could not be reached, so what is waiting is not known. "
        "Running now here: transcription 1."
    ) in unreachable
    [queues] = [line for line in reachable.splitlines() if line.startswith("Queues")]
    assert queues.startswith("Queues, all libraries: ")
    assert "transcription 12" in queues and "Running now: transcription 1." in queues


# --- how long the answer is --------------------------------------------------------

LOW_SPACE = "Only 3.2 GB free for previews; generation pauses below 5 GB"
CUT_NOTE = re.compile(r"\n(\d+) more left out to keep this answer short: ask again with (.+)\.$")


async def _failing(
    env: dict,  # noqa: F811
    library_id: uuid.UUID,
    stage: str,
    error: str,
    files: int = 5,
) -> None:
    """`files` clips, outside To Sort, whose newest `stage` job failed."""
    for index in range(files):
        asset_id = await _file(
            env, library_id, f"Lehigh CC/2026/Drone/{stage}_{index:02}.MP4", minutes_ago=900
        )
        async with env["factory"]() as db:
            db.add(
                Job(
                    task_name=stage,
                    asset_id=asset_id,
                    status="failed",
                    error=error,
                    started_at=_now() - timedelta(minutes=20 + index),
                    finished_at=_now(),
                )
            )
            await db.commit()


async def _damaged_files(env: dict, library_id: uuid.UUID, files: int) -> None:  # noqa: F811
    reasons = (
        "zero length",
        "no moov atom (the index a player needs): the recording was not finished, "
        "or the copy stopped before its end",
        "cut short: it ends at least 3.0 KB early; the copy stopped partway",
    )
    for index in range(files):
        await _file(
            env,
            library_id,
            f"To Sort/MVI_52{index:02}.MP4",
            minutes_ago=3 + index,
            size_bytes=0,
            processing_status="damaged",
            damaged=reasons[index % len(reasons)],
        )


async def test_a_fix_three_stages_share_is_printed_once_and_the_answer_fits(
    env: dict,  # noqa: F811
) -> None:
    """A full preview disk makes three stages fail with one error. With
    three damaged files in To Sort the default answer was 2.9 KB, the same
    190-byte fix sentence in it three times; `overview`, which every
    conversation calls first, carried all three too."""
    gelco = await _gelco(env, scan_interval_minutes=360)
    for stage in ("generate_derivatives", "generate_proxy", "sample_frames"):
        await _failing(env, gelco, stage, LOW_SPACE)
    await _damaged_files(env, gelco, 3)
    for index in range(12):
        await _file(env, gelco, f"To Sort/DJI_00{index:02}.MP4", minutes_ago=40 + index)

    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        text = _text(await session.call_tool("processing_status", {"library": "GELCO"}))
        overview = (await session.call_tool("overview", {})).structured_content

    assert len(text.encode()) < 2048, len(text.encode())
    assert text.count("The disk that holds previews is below its free-space floor") == 1
    failing = [line for line in text.splitlines() if " is failing: " in line]
    assert [line.split(" is failing")[0] for line in failing] == [
        "Making thumbnails",
        "Making video proxies",
        "Sampling frames",
    ]
    assert failing[1].endswith("Fix: the same as for Making thumbnails.")
    assert failing[2].endswith("Fix: the same as for Making thumbnails.")
    # The three damaged files are named once each, with their reasons.
    assert text.count("zero length") == 1 and text.count("no moov atom") == 1

    # overview keeps the error and the fix, as the brief asks, once a cause.
    assert overview["health"] == [*failing, INTEL_AWAY]
    assert "".join(overview["health"]).count("FRAMEFOUND_MIN_FREE_GB") == 1
    assert len("\n".join(overview["health"]).encode()) < 1024


async def test_when_much_is_wrong_the_arrivals_stop_with_a_note_of_how_many_more(
    env: dict,  # noqa: F811
) -> None:
    """Five failing stages and 50 damaged files: the answer was 4.1 KB at
    the default limit, with nothing cut and no line saying more existed.
    What is wrong is all still said; the arrivals give way."""
    gelco = await _gelco(env, scan_interval_minutes=360)
    for number, stage in enumerate(
        ("extract_metadata", "generate_proxy", "sample_frames", "embed_frames", "analyze_motion")
    ):
        await _failing(env, gelco, stage, f"Stage error number {'x' * number} of its own kind")
    await _failed_transcriptions(env, gelco, files=6)
    await _damaged_files(env, gelco, 50)

    async with _asking(env) as ask:
        text = _text(await ask(library="GELCO"))
        more = _text(await ask(library="GELCO", limit=30))
        folder = _text(await ask(library="GELCO", folder="To Sort", limit=50))

    assert text.count(" is failing: ") == 6
    assert "Damaged: 50 files, not processed." in text
    assert "and 45 more: the Processing page lists them." in text
    # Six failing stages alone pass 2 KB; with the arrivals this was 4.1 KB.
    assert len(text.encode()) < 3072, len(text.encode())
    last = text.splitlines()[-1]
    assert last == (
        "The 10 newest arrivals are left out to keep this answer short: ask again with "
        "a higher limit= (up to 50) or folder= for one folder."
    )
    # Asking as the note says gets more of them, and still a count of the rest.
    shown = int(re.search(r"Newest arrivals, (\d+) shown", more).group(1))  # type: ignore[union-attr]
    note = CUT_NOTE.search(more)
    assert note is not None and shown + int(note.group(1)) == 30
    assert note.group(2) == "a higher limit= (up to 50) or folder= for one folder"
    assert shown > 0
    for answer in (more, folder):
        assert len(answer.encode()) < 4096, len(answer.encode())
    assert folder.splitlines()[-1].endswith("ask for a folder deeper inside.")


async def test_arrivals_in_turn_about_states_are_grouped_not_headed_one_by_one(
    env: dict,  # noqa: F811
) -> None:
    """A heading was started at every change of state, so ten arrivals that
    alternated took twenty lines."""
    gelco = await _gelco(env)
    ready, waiting = [], []
    for index in range(10):
        if index % 2:
            waiting.append(
                await _file(
                    env,
                    gelco,
                    f"To Sort/MVI_60{index:02}.MP4",
                    minutes_ago=2 + index,
                    processing_status="pending",
                )
            )
        else:
            ready.append(
                await _file(
                    env,
                    gelco,
                    f"To Sort/MVI_60{index:02}.MP4",
                    minutes_ago=2 + index,
                    made=("thumbnail", "proxy", "motion"),
                    heard=True,
                )
            )
    async with _asking(env) as ask:
        lines = _text(await ask(library="GELCO", folder="To Sort")).splitlines()
    at = lines.index(
        "Newest arrivals, 10 shown, each under what it still waits for | id file | catalogued"
    )
    below = lines[at + 1 :]
    assert [line for line in below if line.endswith(":")] == [
        "waits for nothing:",
        "waits to be read:",
    ]
    assert len(below) == 12
    # Newest first within a group.
    assert [line.split()[0] for line in below[1:6]] == [str(asset)[:8] for asset in ready]
    assert [line.split()[0] for line in below[7:]] == [str(asset)[:8] for asset in waiting]


async def test_a_sound_only_file_named_as_video_waits_for_no_thumbnail(env: dict) -> None:  # noqa: F811
    """A voice memo saved as .mp4 has no picture to make a thumbnail of. It
    gets a waveform (processing/derivatives.py), and listing a thumbnail
    for it would say it waits for something that will never come."""
    gelco = await _gelco(env, transcribe_enabled=True)
    memo = await _file(
        env,
        gelco,
        "To Sort/voice_memo.mp4",
        minutes_ago=5,
        video_codec=None,
        audio_codec="aac",
        made=("waveform", "proxy", "motion"),
        heard=True,
    )
    clip = await _file(
        env, gelco, "To Sort/MVI_7001.MP4", minutes_ago=6, made=("proxy", "motion"), heard=True
    )
    async with _asking(env) as ask:
        lines = _text(await ask(library="GELCO", folder="To Sort")).splitlines()
    assert lines[lines.index("waits for nothing:") + 1].startswith(f"  {str(memo)[:8]} ")
    assert lines[lines.index("waits for thumbnail:") + 1].startswith(f"  {str(clip)[:8]} ")


async def test_a_damaged_file_that_was_deleted_or_moved_is_not_reported_for_good(
    env: dict,  # noqa: F811
) -> None:
    """The empty MVI_5243 was thrown away, or moved to its course folder.
    A scan marks the old row missing and leaves the reason on it (an empty
    file is never paired as a move), so the file stayed under "Damaged" for
    good, and a moved one was counted twice."""
    gelco = await _gelco(env)
    gone = await _file(
        env,
        gelco,
        "To Sort/MVI_5243.MP4",
        size_bytes=0,
        processing_status="damaged",
        damaged="zero length",
        availability="missing",
    )
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        deleted = _text(await session.call_tool("processing_status", {"library": "GELCO"}))
        moved_to = await _file(
            env,
            gelco,
            "Metedeconk/2026/Ground/MVI_5243.MP4",
            minutes_ago=1,
            size_bytes=0,
            processing_status="damaged",
            damaged="zero length",
        )
        moved = _text(await session.call_tool("processing_status", {"library": "GELCO"}))
        # The empty file is put back under its old name: the scan sets the
        # row online again, and it is listed again by itself.
        async with env["factory"]() as db:
            await db.execute(
                Asset.__table__.update().where(Asset.id == gone).values(availability="online")
            )
            await db.commit()
        back = _text(await session.call_tool("processing_status", {"library": "GELCO"}))

    assert "Damaged:" not in deleted
    lines = moved.splitlines()
    at = lines.index(
        "Damaged: 1 file, not processed. A fresh copy over the same name is read again by itself."
    )
    assert lines[at + 1] == (
        f"  {str(moved_to)[:8]} Metedeconk/2026/Ground/MVI_5243.MP4: zero length (0 B)"
    )
    assert not lines[at + 2].startswith("  ")
    assert "Damaged: 2 files, not processed." in back


# --- a library whose share is not mounted -------------------------------------------

AWAY = (
    "GELCO cannot be read right now: Library folder is not reachable. "
    "Nothing new is picked up until the share is mounted on the server."
)
EMPTY = (
    "GELCO cannot be read right now: Library folder is empty, but the catalogue holds "
    "4 files from it: the network share is almost certainly not mounted. "
    "Nothing new is picked up until the share is mounted on the server."
)
PROMISE = "picked up within minutes"


async def test_a_library_whose_share_is_not_mounted_is_not_promised_new_files(
    env: dict,  # noqa: F811
) -> None:
    """The GELCO share drops off the server, the commonest reason new files
    do not appear. The hot-folder pass skips a library it cannot read, and
    the answer still said "New files in To Sort are picked up within
    minutes without a scan" with nothing to say the library was away."""
    gelco = await _gelco(env, scan_interval_minutes=360)
    for index in range(4):
        await _file(env, gelco, f"To Sort/MVI_52{index:02}.MP4")
    root = _root("GELCO")

    async with _asking(env) as ask:
        mounted = _text(await ask(library="GELCO"))
        # How an unmounted share looks under /Volumes: the folder is gone.
        root.rename(root.with_name("gelco-away"))
        away = [
            _text(await ask(library="GELCO")),
            _text(await ask(library="GELCO", folder="To Sort")),
            _text(await ask()),
        ]
        # And on Linux: the mountpoint is there, with nothing in it.
        root.mkdir()
        empty = [
            _text(await ask(library="GELCO")),
            _text(await ask(library="GELCO", folder="To Sort")),
        ]
        shutil.rmtree(root)
        root.with_name("gelco-away").rename(root)
        again = _text(await ask(library="GELCO"))

    # With the share there the answer is what it was.
    for text in (mounted, again):
        assert (
            "GELCO: never scanned; none waiting or running. New files in To Sort are picked "
            "up within minutes without a scan; the whole library is scanned every 6 h."
        ) in text.splitlines()
        assert "cannot be read" not in text
    for text in away:
        assert f"GELCO: never scanned; none waiting or running. {AWAY}" in text.splitlines()
        assert PROMISE not in text and "hot folders: To Sort" not in text
    for text in empty:
        assert f"GELCO: never scanned; none waiting or running. {EMPTY}" in text.splitlines()
        assert PROMISE not in text


# The fixture's own library has no folder on this disk, and overview says so.
INTEL_AWAY = (
    "Intel cannot be read right now: Library folder is not reachable. "
    "Nothing new is picked up until the share is mounted on the server."
)


async def test_overview_names_a_library_whose_share_is_not_mounted(env: dict) -> None:  # noqa: F811
    """overview is the first call of a conversation, and a share that has
    dropped off the server is the commonest reason nothing new appears."""
    gelco = await _gelco(env)
    await _file(env, gelco, "To Sort/MVI_5200.MP4")
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        mounted = (await session.call_tool("overview", {})).structured_content
        _root("GELCO").rename(_root("GELCO").with_name("gelco-away"))
        away = (await session.call_tool("overview", {})).structured_content
    assert mounted["health"] == [INTEL_AWAY]
    assert away["health"] == [AWAY, INTEL_AWAY]


async def test_overview_can_carry_the_same_line_for_an_unmounted_library(env: dict) -> None:  # noqa: F811
    """`unreadable_lines` is what `overview` adds to its `health`: one line
    a library that cannot be read, none for one that can or is switched
    off."""
    gelco = await _gelco(env)
    await _gelco(env, name="Archive", enabled=False)
    await _file(env, gelco, "To Sort/MVI_5200.MP4")
    shutil.rmtree(_root("Archive"))
    async with env["factory"]() as db:
        libraries = (await db.execute(Library.__table__.select())).all()
        chosen = [await db.get(Library, row.id) for row in libraries]
        # Intel, the fixture's library, has no folder on this disk.
        assert await status.unreadable_lines(db, chosen) == [
            "Intel cannot be read right now: Library folder is not reachable. "
            "Nothing new is picked up until the share is mounted on the server."
        ]
        _root("GELCO").rename(_root("GELCO").with_name("gelco-away"))
        assert await status.unreadable_lines(db, chosen) == [
            AWAY,
            "Intel cannot be read right now: Library folder is not reachable. "
            "Nothing new is picked up until the share is mounted on the server.",
        ]


async def test_a_share_that_does_not_answer_does_not_hold_the_answer_up(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `stat` on a dead SMB mount can block for a minute. The look is
    given two seconds; after that the answer says the share could not be
    checked, and a second question does not start a second look."""
    await _gelco(env)
    release = threading.Event()
    looks: list[str] = []

    def stuck(root: Path, known: int) -> str | None:
        looks.append(str(root))
        release.wait(30)
        return None

    monkeypatch.setattr(status, "unreachable_reason", stuck)
    monkeypatch.setattr(status, "SHARE_CHECK_S", 0.3)
    try:
        async with _asking(env) as ask:
            started = time.monotonic()
            first = _text(await ask(library="GELCO"))
            second = _text(await ask(library="GELCO"))
            took = time.monotonic() - started
    finally:
        release.set()
    for text in (first, second):
        assert (
            "GELCO could not be checked: its share did not answer within 0.3 seconds. "
            "Nothing new is picked up while the share is not answering; check that it is "
            "mounted on the server." in text
        )
        assert PROMISE not in text
    assert looks == [str(_root("GELCO"))]
    assert took < 10


# --- asking for something that is not there ----------------------------------------


async def test_an_unknown_library_is_refused_with_the_names_of_the_real_ones(
    env: dict,  # noqa: F811
) -> None:
    """A wrong name must not be answered with an empty status, which reads
    as "nothing has arrived"."""
    await _gelco(env)
    async with _asking(env) as ask:
        result = await ask(library="Gelco 2026")
    assert result.is_error
    assert _text(result).endswith(
        "No library called 'Gelco 2026'. Libraries: GELCO, Intel. Ask again with one of "
        "those names, or leave `library` out for all of them."
    )


async def test_an_unknown_folder_is_refused_with_what_is_there_instead(env: dict) -> None:  # noqa: F811
    """A misspelt folder is the same trap: the answer names the folders
    that are there, so the next call can be right."""
    gelco = await _gelco(env)
    for name in ("Drone", "Ground", "Interview"):
        await _file(env, gelco, f"Coatesville CC/2026/{name}/a.mp4")
    await _file(env, gelco, "Leghigh/2026/Drone/b.mp4")

    async with _asking(env) as ask:
        deep = await ask(library="GELCO", folder="Coatesville CC/2026/Photos")
        top = await ask(library="GELCO", folder="Lehigh")
        capitals = await ask(library="GELCO", folder="/coatesville cc/2026/drone/")
        outside = await ask(library="GELCO", folder="../Intel")

    assert deep.is_error
    assert _text(deep).endswith(
        "Nothing is catalogued under 'Coatesville CC/2026/Photos' in GELCO. "
        'Inside "Coatesville CC/2026" there are: Drone, Ground, Interview. '
        "Give the folder's path from the top of the library, or leave `folder` out. "
        "A folder that was only just made is not catalogued until it is scanned "
        "(the scan tool reads one folder now)."
    )
    assert top.is_error
    assert "At the top of GELCO there are: Coatesville CC, Leghigh." in _text(top)
    # Other capitals are the same folder, spelled back as the disk has it.
    assert _text(capitals).startswith("GELCO / Coatesville CC/2026/Drone: 1 file: 1 ready")
    assert outside.is_error


async def test_a_folder_needs_its_library(env: dict) -> None:  # noqa: F811
    """`folder` alone used to have no meaning to guess at: two libraries
    can both have a To Sort."""
    await _gelco(env)
    async with _asking(env) as ask:
        result = await ask(folder="To Sort")
    assert result.is_error
    assert "say which library" in _text(result)
    assert "GELCO, Intel" in _text(result)
