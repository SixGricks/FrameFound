"""What the first measurements on the Mac mini turned up (2026-12-13), one
regression test each: Whisper builds whose pages name no base, a build MLX
Whisper cannot open, work asked for on the page waiting behind reviews, a
sample with no speech in it, a model's load counted as listening, no way to
correct a transcript against the sound, no way to listen to one clip again
without losing its corrections, and a comparison that kept only counts.
"""

import sys
import time
import types
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from test_local_models_api import URL, Site
from test_speech_benchmark import COMPARE, SAID, Hears, a_clip
from test_speech_engine import no_ffmpeg, page, with_whisper
from test_transcript_fixes import Listener, _stored, _transcribe
from test_transcription import ADMIN, env  # noqa: F401 - pytest fixture

from framefound import looking
from framefound.ai import speech_benchmark, speech_engine, speech_redo, speech_sample
from framefound.ai import transcription as ai_transcription
from framefound.api.v1 import assets as assets_api
from framefound.config import get_settings
from framefound.db.engine import get_session
from framefound.db.models import (
    Asset,
    Derivative,
    LocalAiJob,
    Transcript,
    TranscriptReference,
)
from framefound.local_models import jobs, policy, preflight
from framefound.local_models.kinds import MlxWhisper
from framefound.processing import tasks as task_module

site = page_tests.site

TURBO = "mlx-community/whisper-large-v3-turbo"
TURBO_BASE = "openai/whisper-large-v3-turbo"


# --- Whisper builds whose pages do not say what they were made from --------------------


def _whisper_page(repo: str, *, library: str, base: str | None = None) -> dict[str, Any]:
    tags = [library, "whisper", "license:mit"]
    card: dict[str, Any] = {"license": "mit"}
    if base is not None:
        tags.append(f"base_model:{base}")
        card["base_model"] = base
    return {
        "private": False,
        "disabled": False,
        "gated": False,
        "id": repo,
        "author": repo.split("/")[0],
        "sha": "6" * 40,
        "lastModified": "2026-10-01T00:00:00.000Z",
        "library_name": library,
        "pipeline_tag": "automatic-speech-recognition",
        "tags": tags,
        "cardData": card,
        "config": {},
        "siblings": [
            {"rfilename": "config.json", "size": 300},
            {
                "rfilename": "weights.safetensors",
                "size": 1_600_000_000,
                "lfs": {"sha256": "5a" * 32, "size": 1_600_000_000},
            },
        ],
    }


def _judged(place: Site, repo: str, makers: tuple[str, ...]) -> policy.Verdict:
    chain, complete = preflight.walk(place.hub, place.hub.info(repo))
    lists = policy.lists_of(list(makers), ["mlx-community", "Systran"], [])
    return policy.judge(chain, lists, complete=complete)


async def test_a_known_whisper_build_is_judged_by_the_model_it_is_known_to_be_made_from(
    site: Site,
) -> None:
    site.hub.payloads[TURBO] = _whisper_page(TURBO, library="mlx")
    site.hub.payloads[TURBO_BASE] = _whisper_page(TURBO_BASE, library="transformers")

    allowed = _judged(site, TURBO, ("openai",))
    assert allowed.allowed and allowed.via == "converter"
    assert "openai/whisper-large-v3-turbo" in allowed.reason
    # The maker is still asked about: the name is known, not trusted.
    refused = _judged(site, TURBO, ("google",))
    assert not refused.allowed and refused.offender == "openai"
    assert "Add openai as a maker" in refused.reason


async def test_a_build_that_is_not_known_and_names_no_base_is_still_refused(site: Site) -> None:
    other = "mlx-community/whisper-somebodys-finetune"
    site.hub.payloads[other] = _whisper_page(other, library="mlx")
    refused = _judged(site, other, ("openai",))
    assert not refused.allowed and "does not say which model it was made from" in refused.reason


async def test_what_a_known_builds_page_says_wins_over_what_is_known(site: Site) -> None:
    site.hub.payloads[TURBO] = _whisper_page(TURBO, library="mlx", base="nobody/some-other-model")
    site.hub.payloads["nobody/some-other-model"] = _whisper_page(
        "nobody/some-other-model", library="transformers"
    )
    refused = _judged(site, TURBO, ("openai",))
    assert not refused.allowed and refused.offender == "nobody"


def test_only_whisper_builds_of_the_two_converters_are_known() -> None:
    assert policy.known_base("Systran/faster-whisper-large-v3") == "openai/whisper-large-v3"
    assert policy.known_base("MLX-Community/Whisper-Large-V3-Turbo") == TURBO_BASE
    assert policy.known_base("mlx-community/gemma-4-e4b-it-4bit") is None
    for build, base in policy.KNOWN_BUILDS.items():
        assert build.split("/")[0] in ("systran", "mlx-community"), build
        assert base.startswith("openai/whisper-"), base


# --- a build MLX Whisper cannot open ---------------------------------------------------


def test_weights_under_another_name_are_refused_before_anything_is_downloaded() -> None:
    """`mlx-community/whisper-large-v3-turbo-fp16` passed every check on the
    mini, downloaded, and then would not load: its weights are
    `model.safetensors`, and MLX Whisper opens `weights.safetensors`."""
    refused = MlxWhisper().supports(*page(weights="model.safetensors"))
    assert not refused.ok and refused.variants == ()
    assert "weights.safetensors" in refused.note
    assert MlxWhisper().supports(*page()).ok


# --- work asked for on the page goes ahead of a folder review --------------------------


async def test_a_download_is_queued_ahead_of_a_review_and_behind_a_test(site: Site) -> None:
    assert 0 < jobs.PRIORITY_ASKED < looking.PRIORITY_REVIEW
    await with_whisper(site)
    async with site.factory() as db:
        priorities = set(
            await db.scalars(select(LocalAiJob.priority).where(LocalAiJob.kind == "download"))
        )
    assert priorities == {jobs.PRIORITY_ASKED}


# --- the sample is a clip somebody speaks in -------------------------------------------


async def test_the_sample_is_the_newest_clip_with_speech_not_the_newest_with_sound(
    site: Site,
) -> None:
    spoken = await a_clip(site, "MVI_5249.MP4", corrected=False)
    music = await a_clip(site, "VID_20181223.mp4", corrected=False, said="Good song. Try again.")
    async with site.factory() as db:
        await db.execute(
            update(Transcript).where(Transcript.asset_id == spoken).values(segment_count=40)
        )
        await db.execute(
            update(Asset)
            .where(Asset.id == music)
            .values(first_indexed_at=datetime(2030, 1, 1, tzinfo=UTC))
        )
        await db.commit()
        sample, proxy = await speech_sample.pick(db, get_settings(), None)
        assert (sample.asset_id, sample.label) == (spoken, speech_sample.SPOKEN)
        assert proxy is not None
        # With nobody speaking anywhere, the newest clip with sound, as before.
        await db.execute(update(Transcript).values(segment_count=2))
        await db.commit()
        sample, _proxy = await speech_sample.pick(db, get_settings(), None)
        assert (sample.asset_id, sample.label) == (music, speech_sample.NEWEST)


async def test_try_it_can_be_pointed_at_one_clip(site: Site) -> None:
    clip = await a_clip(site, "MVI_5219.MP4", corrected=False)
    asked = await site.client.post(f"{URL}/speech/test", json={"asset_id": str(clip)})
    assert asked.status_code == 202, asked.text
    async with site.factory() as db:
        job = (
            await db.execute(select(LocalAiJob).where(LocalAiJob.kind == "speech_test"))
        ).scalar_one()
        assert job.payload["asset_id"] == str(clip)
        sample, proxy = await speech_sample.pick(db, get_settings(), clip)
    assert (sample.asset_id, sample.label) == (clip, speech_sample.CHOSEN)
    assert proxy is not None


# --- the model's load is told apart from the listening ---------------------------------


def test_loading_the_processors_model_is_reported_apart_from_listening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Slow(Hears):
        loaded = False

        def warm(self) -> float | None:
            if self.loaded:
                return None
            self.loaded = True
            time.sleep(0.05)
            return 0.05

    provider = Slow("Good morning.")
    monkeypatch.setattr(speech_engine, "provider_for", lambda *_a, **_k: provider)
    choice = speech_engine.Choice("processor", "asked for")
    first = speech_sample.listen_to(choice, get_settings(), tmp_path / "a.wav", tmp_path)
    assert first["load_seconds"] == 0.05
    assert 0 <= first["seconds"] < first["wall_seconds"]
    again = speech_sample.listen_to(choice, get_settings(), tmp_path / "a.wav", tmp_path)
    assert again["load_seconds"] is None and again["seconds"] == again["wall_seconds"]


def test_a_processor_model_loads_once_and_says_how_long_it_took(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stand_in = types.ModuleType("faster_whisper")
    stand_in.WhisperModel = lambda *_a, **_k: object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", stand_in)
    monkeypatch.setattr(ai_transcription, "_loaded", {})
    provider = ai_transcription.FasterWhisperProvider("small", "cpu")
    took = provider.warm()
    assert took is not None and took >= 0
    assert provider.warm() is None


# --- a transcript is corrected on the clip's page, against the sound -------------------


@pytest.fixture()
async def client(env: dict) -> AsyncIterator[AsyncClient]:  # noqa: F811
    from framefound.main import create_app

    app = create_app()

    async def override() -> AsyncIterator[AsyncSession]:
        async with env["factory"]() as session:
            yield session

    app.dependency_overrides[get_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as http:
        await http.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        yield http


@pytest.fixture()
def listener(monkeypatch: pytest.MonkeyPatch, env: dict) -> Listener:  # noqa: F811
    heard = Listener()
    monkeypatch.setattr(ai_transcription, "_provider", heard)
    return heard


async def test_a_line_is_typed_as_it_was_said_and_what_was_heard_is_kept(
    env: dict,  # noqa: F811
    listener: Listener,
    client: AsyncClient,
) -> None:
    await _transcribe(env)
    base = f"/api/v1/assets/{env['asset_id']}/transcript"
    before = (await client.get(base)).json()
    assert before["corrected_at"] is None and before["reference_kept"] is False
    line = before["segments"][1]
    assert line["text"] == "Andrew Malik runs the crew." and line["heard"] is None

    saved = await client.put(
        f"{base}/segments/{line['id']}", json={"text": "  Andrew Mallick   runs the crew. "}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["text"] == "Andrew Mallick runs the crew."
    assert saved.json()["heard"] == "Andrew Malik runs the crew."
    # Its times, and every other line, are as they were.
    assert (saved.json()["start_ms"], saved.json()["end_ms"]) == (line["start_ms"], line["end_ms"])

    transcript = await _stored(env)
    assert transcript.corrected_at is not None
    assert "Andrew Mallick runs the crew." in transcript.full_text
    assert transcript.segments[0].text == before["segments"][0]["text"]
    async with env["factory"]() as db:
        subtitle = (await db.execute(select(Derivative))).scalar_one()
    vtt = (get_settings().data_dir / subtitle.relative_path).read_text(encoding="utf-8")
    assert "Andrew Mallick runs the crew." in vtt
    assert (await client.get(base)).json()["corrected_at"] is not None

    # Typed a second time: the first thing heard is still what is kept.
    again = await client.put(f"{base}/segments/{line['id']}", json={"text": "Andrew Mallick."})
    assert again.json()["heard"] == "Andrew Malik runs the crew."


async def test_a_line_that_cannot_be_saved_says_why(
    env: dict,  # noqa: F811
    listener: Listener,
    client: AsyncClient,
) -> None:
    await _transcribe(env)
    base = f"/api/v1/assets/{env['asset_id']}/transcript"
    line = (await client.get(base)).json()["segments"][0]
    blank = await client.put(f"{base}/segments/{line['id']}", json={"text": "   "})
    assert blank.status_code == 422 and "cannot be left empty" in blank.text
    gone = await client.put(f"{base}/segments/{uuid.uuid4()}", json={"text": "Hello."})
    assert gone.status_code == 422 and "not in this file's transcript now" in gone.text
    missing = await client.put(
        f"/api/v1/assets/{uuid.uuid4()}/transcript/segments/{line['id']}", json={"text": "Hello."}
    )
    assert missing.status_code == 404
    assert (await _stored(env)).corrected_at is None


async def test_two_corrections_saved_at_once_are_made_one_after_the_other(
    env: dict,  # noqa: F811
    listener: Listener,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The transcript's row is locked before its lines are read, so the
    second save reads the first one's words before it rebuilds the full
    text and the subtitles. SQLite has no row locks, so what is held to
    here is the statement, as PostgreSQL is sent it, and that both ways of
    correcting use it."""
    from sqlalchemy.dialects import postgresql

    from framefound.media import transcript_fixes

    asked = str(transcript_fixes._for_change(uuid.uuid4()).compile(dialect=postgresql.dialect()))
    assert asked.rstrip().endswith("FOR UPDATE")

    held: list[uuid.UUID] = []
    real = transcript_fixes._for_change
    monkeypatch.setattr(
        transcript_fixes, "_for_change", lambda asset_id: (held.append(asset_id), real(asset_id))[1]
    )
    await _transcribe(env)
    base = f"/api/v1/assets/{env['asset_id']}/transcript"
    lines = (await client.get(base)).json()["segments"]
    await client.put(f"{base}/segments/{lines[1]['id']}", json={"text": "Andrew Mallick."})
    await client.put(f"{base}/segments/{lines[3]['id']}", json={"text": "Mallick and Corey."})
    assert len(held) == 2
    full = (await _stored(env)).full_text
    assert "Andrew Mallick." in full and "Mallick and Corey." in full
    # A correction by find and replace: locked when it changes, not to report.
    body = {"find": "Mallick", "replace": "Malick"}
    await client.post(f"{base}/corrections", json=body)
    assert len(held) == 2
    await client.post(f"{base}/corrections", json={**body, "apply": True})
    assert len(held) == 3


# --- one clip is listened to again, and its corrections are kept -----------------------


async def test_one_clip_is_listened_to_again_and_a_corrected_one_asks_first(
    env: dict,  # noqa: F811
    listener: Listener,
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _transcribe(env)
    handed: list[tuple[uuid.UUID, str, bool]] = []
    monkeypatch.setattr(
        speech_redo,
        "hand_over",
        lambda asset_id, name, include_corrected: handed.append(
            (asset_id, name, include_corrected)
        ),
    )
    redo = f"/api/v1/assets/{env['asset_id']}/transcript/redo"
    plain = await client.post(redo, json={})
    assert plain.status_code == 202 and len(handed) == 1
    # No model is named, so the worker never leaves the clip for another turn.
    assert handed[0][1] == ""

    base = f"/api/v1/assets/{env['asset_id']}/transcript"
    line = (await client.get(base)).json()["segments"][3]
    await client.put(
        f"{base}/segments/{line['id']}", json={"text": "Mallick and Corey were there."}
    )
    asks = await client.post(redo, json={})
    assert asks.status_code == 409 and assets_api.CORRECTED_BY_HAND in asks.text
    assert len(handed) == 1
    confirmed = await client.post(redo, json={"include_corrected": True})
    assert confirmed.status_code == 202 and handed[-1][2] is True


async def test_listening_again_keeps_the_corrected_words_as_the_clips_reference(
    env: dict,  # noqa: F811
    listener: Listener,
    client: AsyncClient,
) -> None:
    await _transcribe(env)
    base = f"/api/v1/assets/{env['asset_id']}/transcript"
    line = (await client.get(base)).json()["segments"][3]
    await client.put(
        f"{base}/segments/{line['id']}", json={"text": "Mallick and Corey were there."}
    )

    await task_module._with_asset(
        "transcribe_asset",
        env["asset_id"],
        partial(task_module._transcribe, redo={"include_corrected": True}),
    )
    transcript = await _stored(env)
    # The transcript is the engine's again, and the corrections are not lost.
    assert transcript.version == 2 and transcript.corrected_at is None
    assert transcript.segments[3].text == "Malik and Cory were there."
    async with env["factory"]() as db:
        kept = (await db.execute(select(TranscriptReference))).scalar_one()
    assert str(kept.asset_id) == str(env["asset_id"]) and kept.written_by == "fake/test"
    assert [text for _start, _end, text in kept.lines][3] == "Mallick and Corey were there."
    assert kept.lines[3][:2] == [12500, 16000]
    shown = (await client.get(base)).json()
    assert shown["corrected_at"] is None and shown["reference_kept"] is True

    # A transcript nobody corrected leaves nothing behind when it is redone.
    await task_module._with_asset(
        "transcribe_asset",
        env["asset_id"],
        partial(task_module._transcribe, redo={"include_corrected": True}),
    )
    async with env["factory"]() as db:
        still = (await db.execute(select(TranscriptReference))).scalar_one()
    assert still.lines[3][2] == "Mallick and Corey were there."


# --- the comparison reads kept corrections, and keeps what each engine wrote -----------


async def test_a_clip_whose_corrected_transcript_was_redone_is_still_compared_against(
    site: Site,
) -> None:
    redone = await a_clip(site, "MVI_5249.MP4", corrected=False, said="What the new model wrote.")
    async with site.factory() as db:
        db.add(
            TranscriptReference(
                asset_id=redone,
                corrected_at=datetime(2026, 12, 13, tzinfo=UTC),
                written_by="faster-whisper/base",
                lines=[[0, 20_000, SAID], [900_000, 905_000, "Said after ten minutes."]],
            )
        )
        await db.commit()
        found = await speech_benchmark.clips(db, get_settings())
    (clip,) = found
    assert clip.asset_id == redone and clip.reference == SAID
    assert clip.written_by == "faster-whisper/base"


async def test_what_each_engine_wrote_is_kept_and_read_apart_from_the_figures(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_ffmpeg(monkeypatch)
    wrote = SAID.replace("George E. Ley", "George Lake")
    monkeypatch.setattr(ai_transcription, "_provider", Hears(wrote))
    clip = await a_clip(site, "MVI_5249.MP4")
    assert (await site.client.get(f"{COMPARE}/heard")).json() == []

    assert (await site.client.post(COMPARE)).status_code == 202
    await site.drain()
    result = (await site.overview())["speech"]["compare_result"]
    # The page that is read every few seconds carries the figures alone.
    assert "reference" not in result["clips"][0]
    assert "heard" not in result["engines"][0]["clips"][0]

    (heard,) = (await site.client.get(f"{COMPARE}/heard")).json()
    assert heard["asset_id"] == str(clip) and heard["filename"] == "MVI_5249.MP4"
    assert heard["reference"] == SAID
    assert heard["engines"] == [{"name": "faster-whisper/small", "heard": wrote}]
    assert "George Lake Company" in heard["engines"][0]["heard"]
