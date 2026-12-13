"""Redo transcripts with the model now chosen (ai/speech_redo.py, ADR-0027).

The report says what would be redone and what is left alone; the run waits
for the overnight window, hands the transcription worker a few clips at a
time, and never lets another engine write over a transcript.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
from sqlalchemy import select, update
from test_local_models_api import URL, Site, message
from test_speech_engine import Processor

from framefound.ai import speech_redo, transcription
from framefound.api.v1 import local_models as api
from framefound.db.models import Asset, Job, Library, Transcript, TranscriptSegment
from framefound.local_models import handlers

site = page_tests.site

REDO = f"{URL}/speech/redo"
OLD = "faster-whisper/base"
NOW = "faster-whisper/small"  # what the processor writes with the settings as they are


async def a_library(place: Site, name: str = "GELCO") -> uuid.UUID:
    async with place.factory() as db:
        library = Library(name=name, root_path=str(place.tmp / name))
        db.add(library)
        await db.commit()
        return library.id


async def a_transcript(
    place: Site,
    library_id: uuid.UUID,
    name: str,
    *,
    by: str = OLD,
    corrected: bool = False,
    online: bool = True,
    seconds: float = 600.0,
) -> uuid.UUID:
    async with place.factory() as db:
        clip = Asset(
            library_id=library_id,
            relative_path=f"Interview/{name}",
            filename=name,
            extension="mp4",
            media_type="video",
            size_bytes=1,
            mtime=datetime(2026, 12, 10),  # noqa: DTZ001 - as the scanner stores it
            audio_codec="aac",
            video_codec="h264",
            processing_status="ready",
            availability="online" if online else "offline",
            duration_s=seconds,
        )
        db.add(clip)
        await db.flush()
        transcript = Transcript(
            asset_id=clip.id,
            language="en",
            model_name=by,
            full_text="George Lee Company built this.",
            segment_count=1,
            processed_at=datetime(2026, 6, 1, tzinfo=UTC),
            corrected_at=datetime(2026, 12, 11, tzinfo=UTC) if corrected else None,
        )
        db.add(transcript)
        await db.flush()
        db.add(
            TranscriptSegment(
                transcript_id=transcript.id,
                start_ms=0,
                end_ms=2000,
                text="George Lee Company built this.",
            )
        )
        await db.commit()
        return clip.id


async def a_mixed_library(place: Site) -> dict[str, uuid.UUID]:
    library = await a_library(place)
    return {
        "old": await a_transcript(place, library, "MVI_5249.MP4"),
        "corrected": await a_transcript(place, library, "MVI_5248.MP4", corrected=True),
        "sidecar": await a_transcript(place, library, "MVI_5219.MP4", by="sidecar/srt"),
        "offline": await a_transcript(place, library, "MVI_5200.MP4", online=False),
        "already": await a_transcript(place, library, "MVI_5100.MP4", by=NOW),
        "library": library,
    }


class Worker:
    """What the run hands to the transcription worker, and whether its queue is busy."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.given: list[tuple[uuid.UUID, str, bool]] = []
        self.busy = False

        async def busy() -> bool:
            return self.busy

        monkeypatch.setattr(speech_redo, "queue_busy", busy)
        monkeypatch.setattr(
            speech_redo,
            "hand_over",
            lambda *given: self.given.append(given),  # type: ignore[arg-type]
        )


async def made_again(place: Site, asset_id: uuid.UUID, by: str = NOW) -> None:
    """The worker saved a new transcript for this clip."""
    async with place.factory() as db:
        await db.execute(
            update(Transcript)
            .where(Transcript.asset_id == asset_id)
            .values(
                model_name=by,
                version=2,
                corrected_at=None,
                processed_at=datetime.now(UTC) + timedelta(seconds=5),
            )
        )
        await db.commit()


async def redo_job(place: Site) -> dict[str, Any]:
    speech = (await place.overview())["speech"]
    assert speech["redo"] is not None
    return {**speech["redo"], "result": speech["redo_result"]}


async def test_the_report_says_what_would_be_redone_and_what_is_left_alone(site: Site) -> None:
    clips = await a_mixed_library(site)
    report = (await site.client.get(REDO)).json()
    assert report["written_by"] == NOW and report["engine"] == "processor"
    assert (report["clips"], report["audio_seconds"]) == (1, 600.0)
    assert (report["already"], report["corrected"], report["sidecar"], report["offline"]) == (
        1,
        1,
        1,
        1,
    )
    assert report["libraries"] == [{"name": "GELCO", "clips": 1}]
    # No try has been run, so nobody knows how fast it is: no estimate is made up.
    assert report["estimated_seconds"] is None
    # It is noon: the run would start with the overnight window.
    assert report["starts_at"] is not None

    included = (await site.client.get(REDO, params={"include_corrected": "true"})).json()
    assert (included["clips"], included["corrected"]) == (2, 0)

    other = await a_library(site, "Weddings")
    elsewhere = (await site.client.get(REDO, params={"library_id": str(other)})).json()
    assert elsewhere["clips"] == 0
    here = (await site.client.get(REDO, params={"library_id": str(clips["library"])})).json()
    assert here["clips"] == 1
    gone = await site.client.get(REDO, params={"library_id": str(uuid.uuid4())})
    assert gone.status_code == 404 and message(gone) == api.NO_SUCH_LIBRARY
    # Asking changed nothing.
    assert (await site.overview())["speech"]["redo"] is None


async def test_the_estimate_comes_from_the_newest_try_of_that_model(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_mixed_library(site)
    monkeypatch.setattr(transcription, "_provider", Processor())

    async def tried(*_args: Any, **_more: Any) -> dict[str, Any]:
        return {"kind": "speech", "written_by": NOW, "audio_seconds": 60.0, "seconds": 5.0}

    from framefound.ai import speech_sample

    monkeypatch.setattr(speech_sample, "run", tried)
    assert (await site.client.post(f"{URL}/speech/test")).status_code == 202
    await site.drain()
    report = (await site.client.get(REDO)).json()
    # Ten minutes of sound at twelve times real time.
    assert report["estimated_seconds"] == 50.0


async def test_nothing_to_redo_is_refused_and_a_second_run_is_too(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    Worker(monkeypatch)
    library = await a_library(site)
    await a_transcript(site, library, "MVI_5100.MP4", by=NOW)
    nothing = await site.client.post(REDO, json={})
    assert nothing.status_code == 409 and message(nothing) == api.NOTHING_TO_REDO

    await a_transcript(site, library, "MVI_5249.MP4")
    asked = await site.client.post(REDO, json={})
    assert asked.status_code == 202, asked.text
    assert asked.json()["clips"] == 1
    again = await site.client.post(REDO, json={})
    assert again.status_code == 409 and message(again) == api.REDO_RUNNING


async def test_a_run_is_refused_when_the_settings_changed_since_the_report(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    Worker(monkeypatch)
    library = await a_library(site)
    await a_transcript(site, library, "MVI_5249.MP4")
    shown = (await site.client.get(REDO)).json()["written_by"]
    stale = await site.client.post(REDO, json={"written_by": "mlx-whisper/0.4.3/demo@5555555"})
    assert stale.status_code == 409 and message(stale) == api.REDO_CHANGED
    assert (await site.overview())["speech"]["redo"] is None
    assert (await site.client.post(REDO, json={"written_by": shown})).status_code == 202
    assert "local_models.transcripts_redo" in await site.events()


async def test_a_run_waits_for_the_window_then_hands_clips_over_until_none_is_left(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Worker(monkeypatch)
    clips = await a_mixed_library(site)
    assert (await site.client.post(REDO, json={})).status_code == 202
    await site.drain()
    job = await redo_job(site)
    assert job["state"] == "waiting" and job["message"] == handlers.REDO_WAITS_FOR_TONIGHT
    assert worker.given == []  # nothing by day

    site.clock.at = datetime(2026, 11, 12, 22, 0)  # noqa: DTZ001 - the Mac's wall clock
    await site.drain()
    assert worker.given == [(clips["old"], NOW, False)]
    job = await redo_job(site)
    assert job["state"] == "waiting" and job["message"] == "0 of 1 redone."
    assert (job["done"], job["total"]) == (0, 1)

    # It comes back before the worker has finished: the clip is not handed over twice
    # while the queue still holds it.
    worker.busy = True
    site.clock.at += speech_redo.TICK
    await site.drain()
    assert len(worker.given) == 1
    assert handlers.REDO_QUEUE_BUSY in (await redo_job(site))["message"]

    await made_again(site, clips["old"])
    worker.busy = False
    site.clock.at += speech_redo.TICK
    await site.drain()
    job = await redo_job(site)
    assert job["state"] == "done", job
    assert job["result"] == {
        "kind": "speech_redo",
        "redone": 1,
        "not_redone": 0,
        "written_by": NOW,
    }
    assert len(worker.given) == 1


async def test_the_window_closing_stops_the_handing_over_until_the_next_night(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Worker(monkeypatch)
    library = await a_library(site)
    for index in range(speech_redo.BATCH + 3):
        await a_transcript(site, library, f"MVI_{index:04}.MP4")
    assert (await site.client.post(REDO, json={})).status_code == 202
    site.clock.at = datetime(2026, 11, 12, 23, 0)  # noqa: DTZ001
    await site.drain()
    # A few at a time, so a clip that arrives overnight is not behind hundreds.
    assert len(worker.given) == speech_redo.BATCH

    site.clock.at = datetime(2026, 11, 13, 9, 0)  # noqa: DTZ001 - the next morning
    await site.drain()
    assert len(worker.given) == speech_redo.BATCH
    job = await redo_job(site)
    assert job["state"] == "waiting" and job["message"] == handlers.REDO_WAITS_FOR_TONIGHT

    cancelled = await site.client.post(f"{URL}/jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"


async def test_a_clip_that_fails_keeps_its_transcript_and_is_not_tried_again(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = Worker(monkeypatch)
    library = await a_library(site)
    clip = await a_transcript(site, library, "MVI_5249.MP4")
    assert (await site.client.post(REDO, json={})).status_code == 202
    site.clock.at = datetime(2026, 11, 12, 22, 0)  # noqa: DTZ001
    await site.drain()
    assert len(worker.given) == 1

    async with site.factory() as db:
        db.add(
            Job(
                task_name="transcribe_asset",
                asset_id=clip,
                status="failed",
                error="The graphics chip could not load the model",
                started_at=datetime.now(UTC) + timedelta(seconds=5),
            )
        )
        await db.commit()
    site.clock.at += speech_redo.TICK
    await site.drain()
    job = await redo_job(site)
    assert job["state"] == "done" and job["result"]["redone"] == 0
    assert job["result"]["not_redone"] == 1
    assert len(worker.given) == 1
    async with site.factory() as db:
        kept = (await db.scalars(select(Transcript).where(Transcript.asset_id == clip))).one()
    assert (kept.model_name, kept.version) == (OLD, 1)


async def test_a_clip_left_for_another_engines_turn_has_not_used_a_turn(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three deliveries found the graphics chip busy and left the clip. The
    run still comes back to it; three that changed nothing for no stated
    reason are where it stops."""
    worker = Worker(monkeypatch)
    library = await a_library(site)
    clip = await a_transcript(site, library, "MVI_5249.MP4")
    assert (await site.client.post(REDO, json={})).status_code == 202
    site.clock.at = datetime(2026, 11, 12, 22, 0)  # noqa: DTZ001
    await site.drain()

    async def deliveries(task_name: str, status: str) -> None:
        async with site.factory() as db:
            for _ in range(speech_redo.MOST_TURNS):
                db.add(
                    Job(
                        task_name=task_name,
                        asset_id=clip,
                        status=status,
                        started_at=datetime.now(UTC) + timedelta(seconds=5),
                    )
                )
            await db.commit()

    await deliveries("transcribe_asset", "succeeded")
    await deliveries(speech_redo.REDO_LEFT, "skipped")
    site.clock.at += speech_redo.TICK
    await site.drain()
    assert len(worker.given) == 2 and (await redo_job(site))["state"] == "waiting"

    await deliveries("transcribe_asset", "succeeded")
    site.clock.at += speech_redo.TICK
    await site.drain()
    job = await redo_job(site)
    assert job["state"] == "done" and job["result"]["not_redone"] == 1


async def test_a_run_waits_while_tonights_engine_is_not_the_one_asked_for(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked for with the graphics chip in mind; by the time it runs the
    settings give the processor's model. Nothing is redone by another."""
    worker = Worker(monkeypatch)
    library = await a_library(site)
    await a_transcript(site, library, "MVI_5249.MP4")
    assert (await site.client.post(REDO, json={})).status_code == 202
    from framefound.db.models import LocalAiJob

    async with site.factory() as db:
        await db.execute(
            update(LocalAiJob)
            .where(LocalAiJob.kind == speech_redo.KIND)
            .values(payload={"written_by": "mlx-whisper/0.4.3/demo@5555555"})
        )
        await db.commit()
    site.clock.at = datetime(2026, 11, 12, 22, 0)  # noqa: DTZ001
    await site.drain()
    job = await redo_job(site)
    assert job["state"] == "waiting" and "Waiting:" in job["message"]
    assert worker.given == []


async def test_a_reader_may_see_the_report_and_not_start_a_run(site: Site) -> None:
    await a_mixed_library(site)
    reader = await site.reader()
    assert (await reader.get(REDO)).status_code == 200
    assert (await reader.post(REDO, json={})).status_code == 403


# --- the transcription worker --------------------------------------------------------


async def test_the_worker_gives_a_redo_to_that_model_or_to_none(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from framefound.processing import tasks

    processor = Processor()
    monkeypatch.setattr(transcription, "_provider", processor)
    clip = Asset(id=uuid.uuid4(), filename="MVI_5249.MP4")
    async with site.factory() as db:
        assert await tasks._speech_provider(db, clip, NOW) is processor
        with pytest.raises(tasks._AnotherEngine):
            await tasks._speech_provider(db, clip, "mlx-whisper/0.4.3/demo@5555555")


async def test_a_redo_replaces_a_corrected_transcript_only_when_told_to(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from framefound.processing import tasks

    library_id = await a_library(site)
    clip_id = await a_transcript(site, library_id, "MVI_5248.MP4", corrected=True)
    source = site.tmp / "MVI_5248.MP4"
    source.write_bytes(b"clip")
    asked: list[str | None] = []

    async def heard(
        _asset: Asset, _path: Path, _hints: Any = None, _db: Any = None, only: str | None = None
    ) -> transcription.TranscriptionResult:
        asked.append(only)
        if only != NOW:
            raise tasks._AnotherEngine("Local AI is paused.")
        return transcription.TranscriptionResult(
            "en",
            1.0,
            2.0,
            NOW,
            [transcription.SpeechSegment(0.0, 2.0, "George E. Ley Company built this.", 0.9)],
        )

    monkeypatch.setattr(tasks, "_transcribe_audio", heard)

    async def run(redo: dict[str, Any]) -> Transcript:
        async with site.factory() as db:
            asset = await db.get(Asset, clip_id)
            library = await db.get(Library, library_id)
            assert asset is not None and library is not None
            await tasks._transcribe(db, asset, library, source, redo=redo)
        async with site.factory() as db:
            return (
                await db.scalars(select(Transcript).where(Transcript.asset_id == clip_id))
            ).one()

    kept = await run({"written_by": NOW, "include_corrected": False})
    assert kept.corrected_at is not None and kept.version == 1 and asked == []

    # Another engine's turn: the corrected words are still there.
    left = await run({"written_by": "mlx-whisper/0.4.3/demo@5555555", "include_corrected": True})
    assert left.model_name == OLD and left.version == 1 and len(asked) == 1
    async with site.factory() as db:
        said = (await db.scalars(select(Job).where(Job.task_name == tasks.REDO_LEFT))).all()
    assert len(said) == 1 and said[0].status == "skipped" and said[0].asset_id == clip_id
    assert tasks.REDO_LEFT == speech_redo.REDO_LEFT

    redone = await run({"written_by": NOW, "include_corrected": True})
    assert (redone.model_name, redone.version, redone.corrected_at) == (NOW, 2, None)
    assert redone.full_text == "George E. Ley Company built this."
