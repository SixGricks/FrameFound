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

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from test_mcp import _text, connect, env, serving  # noqa: F401 - pytest fixture

from framefound.db.models import Asset, Derivative, Job, Library, Scan, Transcript

AV_ERROR = "open() got an unexpected keyword argument 'metadata_errors'"


def _now() -> datetime:
    return datetime.now(UTC)


async def _gelco(env: dict, **settings: Any) -> uuid.UUID:  # noqa: F811
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path="/Volumes/GELCO", **settings)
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
    at = lines.index("damaged (zero length):")
    assert lines[at + 1] == f"  {str(broken)[:8]} MVI_5243.MP4 | 4 min ago"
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
    assert overview["health"] == [failing]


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
    # However many are asked for, a call lists at most fifty.
    assert "Newest arrivals, 50 shown" in most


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
