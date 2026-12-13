"""Speech-to-text engines compared on hand-corrected clips
(ai/speech_benchmark.py): the word error rate is the textbook one, the
reference is what somebody corrected, every engine that can run is in the
table and one that cannot is in it with the reason, and nothing is written
to the catalogue.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
from sqlalchemy import func, select
from test_local_models_api import URL, Site, message
from test_speech_engine import no_ffmpeg, with_whisper

from framefound.ai import speech_benchmark, speech_engine, speech_sample, transcription
from framefound.ai.speech_benchmark import Clip, Entrant, score, together, words
from framefound.api.v1 import local_models as api
from framefound.config import get_settings
from framefound.db.models import Asset, Library, Transcript, TranscriptSegment
from framefound.local_models import jobs
from framefound.processing import shots

site = page_tests.site

COMPARE = f"{URL}/speech/compare"
SAID = (
    "The George E. Ley Company built this course in nineteen sixty four, and Corey Mallick "
    "has kept the greens ever since. We cut them every morning before the first group goes "
    "out, and the bunkers are raked by hand."
)


# --- the score ------------------------------------------------------------------------


def test_words_are_compared_without_case_or_punctuation() -> None:
    assert words("Don’t stop — it's GELCO, 2026!") == ["don't", "stop", "it's", "gelco", "2026"]
    assert words("") == []


def test_the_rate_is_substitutions_omissions_and_additions_over_the_reference() -> None:
    reference = "the george e ley company built this"
    assert score(reference, "The George E. Ley Company built this.").rate == 0.0
    one = score(reference, "the george lake company built this")
    # "e ley" became "lake": one word changed and one left out, of seven.
    assert (one.substituted, one.left_out, one.added, one.words) == (1, 1, 0, 7)
    assert one.rate == pytest.approx(2 / 7)
    more = score(reference, "well the george e ley company built this")
    assert (more.added, more.errors) == (1, 1)


def test_the_commonest_mistakes_are_kept_with_what_was_written() -> None:
    found = score("mallick said mallick knew corey", "malik said malik knew cory")
    assert found.misses[0] == ("mallick", "malik", 2)
    assert ("corey", "cory", 1) in found.misses
    assert score("the ley company", "the company").misses == (("ley", "", 1),)


def test_nothing_heard_is_every_word_wrong_and_no_reference_is_no_rate() -> None:
    assert score("one two three", "").rate == 1.0
    assert score("", "anything at all").rate is None


def test_clips_are_added_up_word_by_word() -> None:
    long, short = score("a b c d e f g h", "a b c d e f g x"), score("a b", "x y")
    assert long.rate == pytest.approx(1 / 8) and short.rate == 1.0
    assert together([long, short]).rate == pytest.approx(3 / 10)


# --- what is compared -----------------------------------------------------------------


async def a_clip(
    place: Site,
    name: str,
    *,
    corrected: bool = True,
    proxy: bool = True,
    said: str = SAID,
    later: str = "",
    across: str = "",
    glossary: list[dict[str, Any]] | None = None,
    days: int = 0,
) -> uuid.UUID:
    async with place.factory() as db:
        library = Library(
            name=f"GELCO {name}", root_path=str(place.tmp / name), glossary=glossary or []
        )
        db.add(library)
        await db.flush()
        clip = Asset(
            library_id=library.id,
            relative_path=f"Interview/{name}",
            filename=name,
            extension="mp4",
            media_type="video",
            size_bytes=1,
            mtime=datetime(2026, 12, 10),  # noqa: DTZ001 - as the scanner stores it
            audio_codec="aac",
            video_codec="h264",
            processing_status="ready",
            availability="online",
            duration_s=1800.0,
        )
        db.add(clip)
        await db.flush()
        transcript = Transcript(
            asset_id=clip.id,
            language="en",
            model_name="faster-whisper/base",
            full_text=said,
            segment_count=2,
            processed_at=datetime(2026, 6, 1, tzinfo=UTC),
            corrected_at=(
                datetime(2026, 12, 11, tzinfo=UTC) + timedelta(days=days) if corrected else None
            ),
        )
        db.add(transcript)
        await db.flush()
        db.add(TranscriptSegment(transcript_id=transcript.id, start_ms=0, end_ms=20_000, text=said))
        if across:
            db.add(
                TranscriptSegment(
                    transcript_id=transcript.id, start_ms=590_000, end_ms=612_000, text=across
                )
            )
        if later:
            db.add(
                TranscriptSegment(
                    transcript_id=transcript.id, start_ms=900_000, end_ms=905_000, text=later
                )
            )
        await db.commit()
        if proxy:
            path = shots.proxy_path(get_settings().data_dir, clip.id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"proxy")
        return clip.id


class Hears:
    """The processor, saying whatever the test gives it."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.hints: list[str | None] = []

    def transcribe(self, source: Path, hints: str | None = None) -> Any:
        self.hints.append(hints)
        return transcription.TranscriptionResult(
            "en",
            1.0,
            600.0,
            "faster-whisper/small",
            [transcription.SpeechSegment(0.0, 20.0, self.text)],
        )


async def test_the_newest_three_corrected_clips_with_a_proxy_here_are_the_reference(
    site: Site,
) -> None:
    await a_clip(site, "MVI_5100.MP4", days=0)
    newest = await a_clip(site, "MVI_5249.MP4", days=3, later="This was said after ten minutes.")
    await a_clip(site, "MVI_5248.MP4", days=2)
    await a_clip(site, "MVI_5219.MP4", days=1)
    await a_clip(site, "MVI_0001.MP4", corrected=False, days=9)  # nobody corrected it
    await a_clip(site, "MVI_0002.MP4", proxy=False, days=9)  # its proxy is not here
    await a_clip(site, "MVI_0003.MP4", said="Too short to measure.", days=9)

    async with site.factory() as db:
        found = await speech_benchmark.clips(db, get_settings())
    assert [clip.filename for clip in found] == ["MVI_5249.MP4", "MVI_5248.MP4", "MVI_5219.MP4"]
    first = found[0]
    assert first.asset_id == newest and first.written_by == "faster-whisper/base"
    # Only the ten minutes that are listened to are the reference.
    assert first.reference == SAID and first.seconds == 600.0


async def test_the_preview_says_what_would_be_listened_to_and_by_what(site: Site) -> None:
    empty = (await site.client.get(COMPARE)).json()
    assert empty["clips"] == [] and empty["problem"] == speech_benchmark.NO_CLIPS
    refused = await site.client.post(COMPARE)
    assert refused.status_code == 409 and message(refused) == speech_benchmark.NO_CLIPS

    await a_clip(site, "MVI_5249.MP4")
    model_id = await with_whisper(site)
    await site.needs(model_id, 30.0)  # more than either budget
    preview = (await site.client.get(COMPARE)).json()
    assert preview["problem"] is None and preview["listen_seconds"] == 600
    assert [(clip["filename"], clip["words"]) for clip in preview["clips"]] == [
        ("MVI_5249.MP4", len(words(SAID)))
    ]
    processor, whisper = preview["engines"]
    assert processor == {"name": "faster-whisper/small", "left_out": None}
    # A model that cannot run now is in the list, with the reason.
    assert whisper["left_out"] and "GB" in whisper["left_out"]


async def test_a_comparison_scores_each_engine_as_ingest_would_run_it(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut = no_ffmpeg(monkeypatch)
    heard = Hears(SAID.replace("George E. Ley", "George Lake").replace("Mallick", "Malik"))
    monkeypatch.setattr(transcription, "_provider", heard)
    glossary = [{"term": "Mallick", "heard_as": ["Malik"]}]
    clip = await a_clip(site, "MVI_5249.MP4", glossary=glossary)
    before = await catalogue(site)

    started = await site.client.post(COMPARE)
    assert started.status_code == 202, started.text
    again = await site.client.post(COMPARE)
    assert again.status_code == 409 and message(again) == api.COMPARE_WAITING
    await site.drain()

    speech = (await site.overview())["speech"]
    assert speech["compare"]["state"] == "done", speech["compare"]
    result = speech["compare_result"]
    assert result["clips"][0]["asset_id"] == str(clip) and result["listen_seconds"] == 600
    (engine,) = result["engines"]
    assert engine["name"] == "faster-whisper/small" and engine["left_out"] is None
    # The glossary put "Malik" right, as it would at ingest; "George Lake"
    # is one word changed and one left out, and nothing else is wrong.
    assert heard.hints == ["Mallick"]
    assert (engine["errors"], engine["words"]) == (2, len(words(SAID)))
    assert engine["rate"] == pytest.approx(2 / len(words(SAID)))
    assert {miss["wanted"] for miss in engine["misses"]} == {"e", "ley"}
    assert engine["audio_seconds"] == 600.0 and engine["speed"] > 0
    assert engine["memory_source"] == "process" and engine["memory_gb"] > 0
    assert cut[0].endswith(":600.0")
    assert "local_models.speech_compared" in await site.events()
    # Nothing in the catalogue changed.
    assert await catalogue(site) == before


async def catalogue(place: Site) -> tuple[int, int, str]:
    async with place.factory() as db:
        transcripts = await db.scalar(select(func.count()).select_from(Transcript))
        segments = await db.scalar(select(func.count()).select_from(TranscriptSegment))
        text = await db.scalar(select(Transcript.full_text).limit(1))
        return int(transcripts or 0), int(segments or 0), str(text)


async def test_an_engine_that_fails_is_in_the_table_with_what_it_said_and_the_rest_go_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    settings = get_settings()
    no_ffmpeg(monkeypatch)
    proxy = tmp_path / "proxy.mp4"
    proxy.write_bytes(b"proxy")
    found = [
        Clip(uuid.uuid4(), name, proxy, SAID, 600.0, "faster-whisper/base")
        for name in ("MVI_5249.MP4", "MVI_5248.MP4")
    ]
    good = Entrant("faster-whisper/small", speech_engine.Choice("processor", "asked"))
    bad = Entrant("mlx-whisper/0.4.3/demo@5555555", speech_engine.Choice("processor", "stand-in"))
    waits = Entrant("mlx-community/too-big", None, "It needs 30 GB, more than the budget.")
    asked: list[str] = []

    def listen(choice: Any, _settings: Any, _wav: Path, _scratch: Path, _hints: Any) -> Any:
        asked.append(choice.reason)
        if choice.reason == "stand-in":
            raise speech_sample.SampleFailed("It could not listen to the sample: metal is away")
        return {
            "text": SAID,
            "words": 0,
            "audio_seconds": 600.0,
            # The engine's own figure leaves its loading out; the table's
            # speed is start to finish, the same thing for every engine.
            "seconds": 50.0,
            "wall_seconds": 60.0,
            "load_seconds": 10.0,
            "memory_gb": 1.5,
            "memory_source": "process",
            "written_by": "faster-whisper/small",
        }

    monkeypatch.setattr(speech_sample, "listen_to", listen)
    told: list[tuple[int, int, str]] = []

    async def said(done: int, total: int, text: str) -> None:
        told.append((done, total, text))

    try:
        result = await speech_benchmark.run(found, [good, bad, waits], settings, said=said)
    finally:
        get_settings.cache_clear()

    first, second, third = result["engines"]
    assert (first["rate"], first["words"]) == (0.0, 2 * len(words(SAID)))
    assert first["speed"] == pytest.approx(10.0)  # 1200 s of sound in 120 s, loading included
    assert (first["seconds"], first["load_seconds"]) == (120.0, 20.0)
    assert first["memory_gb"] == 1.5 and len(first["clips"]) == 2
    assert second["left_out"] == "It could not listen to the sample: metal is away"
    assert third["left_out"] == "It needs 30 GB, more than the budget."
    # The engine that failed was not asked about the second clip.
    assert asked == ["asked", "stand-in", "asked"]
    assert told[0] == (0, 4, "faster-whisper/small on MVI_5249.MP4") and len(told) == 4


async def test_a_reader_may_see_the_preview_and_not_start_a_comparison(site: Site) -> None:
    await a_clip(site, "MVI_5249.MP4")
    reader = await site.reader()
    assert (await reader.get(COMPARE)).status_code == 200
    assert (await reader.post(COMPARE)).status_code == 403
    await reader.aclose()


def test_the_lane_knows_the_comparison() -> None:
    assert speech_benchmark.KIND in jobs.registered()


async def test_a_line_still_being_said_at_the_limit_is_neither_listened_to_nor_wanted(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The line from 9:50 to 10:12 is not in the reference, so its first ten
    # seconds must not be in the sound: a perfect engine would be marked
    # down for every word of it.
    cut = no_ffmpeg(monkeypatch)
    monkeypatch.setattr(transcription, "_provider", Hears(SAID))
    await a_clip(site, "MVI_5248.MP4", across="This line runs across the ten minute mark.")
    async with site.factory() as db:
        (clip,) = await speech_benchmark.clips(db, get_settings())
    assert clip.seconds == 590.0 and "across" not in clip.reference

    assert (await site.client.post(COMPARE)).status_code == 202
    await site.drain()
    (engine,) = (await site.overview())["speech"]["compare_result"]["engines"]
    assert engine["errors"] == 0 and engine["audio_seconds"] == 590.0
    assert cut[0].endswith(":590.0")


async def test_an_engine_that_may_no_longer_run_is_not_started_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    settings = get_settings()
    no_ffmpeg(monkeypatch)
    proxy = tmp_path / "proxy.mp4"
    proxy.write_bytes(b"proxy")
    found = [
        Clip(uuid.uuid4(), name, proxy, SAID, 600.0, "faster-whisper/base")
        for name in ("MVI_5249.MP4", "MVI_5248.MP4")
    ]
    processor = Entrant("faster-whisper/small", speech_engine.Choice("processor", "asked"))
    chip = Entrant("mlx-whisper/0.4.3/demo@5555555", speech_engine.Choice("processor", "chip"))
    heard: list[str] = []

    def listen(choice: Any, _settings: Any, _wav: Path, _scratch: Path, _hints: Any) -> Any:
        heard.append(choice.reason)
        return {
            "text": SAID,
            "words": 0,
            "audio_seconds": 600.0,
            "seconds": 50.0,
            "wall_seconds": 50.0,
            "load_seconds": None,
            "memory_gb": None,
            "memory_source": None,
            "written_by": "x",
        }

    monkeypatch.setattr(speech_sample, "listen_to", listen)

    async def stopped(entrant: Entrant) -> str | None:
        # The overnight window ends while the first clip is being heard.
        late = len(heard) >= 2 and entrant is chip
        return "It needs 20 GB, more than the 16 GB budget by day." if late else None

    try:
        result = await speech_benchmark.run(found, [processor, chip], settings, stopped=stopped)
    finally:
        get_settings.cache_clear()

    first, second = result["engines"]
    assert first["left_out"] is None and len(first["clips"]) == 2
    assert second["left_out"] == "It needs 20 GB, more than the 16 GB budget by day."
    assert heard == ["asked", "chip", "asked"]


async def test_a_pause_stops_a_model_on_the_chip_and_not_the_processor(site: Site) -> None:
    model_id = await with_whisper(site)
    now = site.clock()
    async with site.factory() as db:
        processor, chip = await speech_benchmark.entrants(
            db, get_settings(), now=now, known=site.kinds, system="Darwin", machine="arm64"
        )
        assert chip.choice is not None and chip.model_id == uuid.UUID(model_id)
        assert await speech_benchmark.no_longer(db, chip, now=now) is None
    assert (await site.client.put(f"{URL}/settings", json={"paused": True})).status_code == 200
    async with site.factory() as db:
        assert await speech_benchmark.no_longer(db, chip, now=now) is not None
        assert await speech_benchmark.no_longer(db, processor, now=now) is None
