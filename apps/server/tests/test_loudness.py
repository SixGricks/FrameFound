"""Loudness per transcript segment, and the level a timeline's dialogue gets
(media/loudness.py, nle/levels.py, the brief's "Cut points and loudness").

On 10 December the new bites measured about -18 LUFS and the ones already in
the piece about -22; each was matched by hand. A built timeline now carries
a clip level on every dialogue piece that brings it to the library's target.
The meter is ffmpeg's own (EBU R 128); the first tests hold it to a tone of
known level so a change of ffmpeg, or of the parsing, cannot move every
level in every cut without a test saying so.
"""

import math
import shutil
import subprocess
import uuid
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, CutPiece, Library, Transcript, TranscriptSegment
from framefound.media import loudness
from framefound.nle import fcp7, levels, roughcut
from framefound.nle import selects as nle
from framefound.nle.roughcut import CutIn
from framefound.processing import ffmpeg, shots

BASE = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def tone(dst: Path, *levels_db: float, seconds: int = 6) -> None:
    """A stereo 997 Hz tone, `seconds` at each of `levels_db` (dB below full
    scale), one after the other: what a loudness meter is aligned with. A
    tone at -23 dB in both channels reads -23 LUFS."""
    parts = [
        f"aevalsrc=sin(2*PI*997*t)|sin(2*PI*997*t):s=48000:d={seconds},volume={level}dB[a{n}]"
        for n, level in enumerate(levels_db)
    ]
    joined = "".join(f"[a{n}]" for n in range(len(levels_db)))
    graph = ";".join(parts) + f";{joined}concat=n={len(levels_db)}:v=0:a=1[out]"
    argv = ["ffmpeg", "-y", "-v", "error", "-filter_complex", graph, "-map", "[out]"]
    if dst.suffix == ".mp4":
        argv += ["-c:a", "aac", "-b:a", "128k"]
    subprocess.run([*argv, str(dst)], check=True, capture_output=True)  # noqa: S603


# --- the arithmetic ---------------------------------------------------------------


def test_the_meters_printed_readings_are_read_on_the_clips_clock() -> None:
    printed = (
        "frame:0    pts:0       pts_time:0\n"
        "lavfi.r128.M=-120.691\n"
        "frame:3    pts:14400   pts_time:0.3\n"
        "lavfi.r128.M=-22.999\n"
        "frame:4    pts:19200   pts_time:0.4\n"
        "lavfi.r128.M=nan\n"
        "frame:5    pts:24000   pts_time:0.5\n"
        "lavfi.r128.M=-inf\n"
    )
    assert loudness.readings(printed) == [
        loudness.Reading(0.1, -120.691),
        loudness.Reading(0.4, -22.999),
    ]
    # A stretch measured from 12 s in is put back on the clip's clock.
    assert loudness.readings(printed, 12.0)[1] == loudness.Reading(12.4, -22.999)


def test_a_pause_does_not_pull_a_sentence_down() -> None:
    """Two seconds of speech at -18 with a second of room tone at -55 in the
    middle is -18 speech, which the relative gate is for."""
    speech = [-18.0] * 20
    assert loudness.integrated(speech + [-55.0] * 10 + speech) == pytest.approx(-18.0)
    assert loudness.integrated([-80.0, -75.0]) is None
    assert loudness.integrated([]) is None


def test_a_piece_is_dialogue_only_when_speech_fills_half_of_it() -> None:
    line = [loudness.Heard(10.0, 14.0, -18.0)]
    assert loudness.of_piece(line, 10.0, 14.0) == pytest.approx(-18.0)
    # A long drone shot somebody says four seconds over is not a bite.
    assert loudness.of_piece(line, 0.0, 30.0) is None
    assert loudness.of_piece([], 0.0, 5.0) is None
    # Speech nobody measured gives no level.
    assert loudness.of_piece([loudness.Heard(10.0, 14.0, None)], 10.0, 14.0) is None


def test_two_lines_in_one_piece_count_for_as_long_as_each_is_in_it() -> None:
    lines = [loudness.Heard(0.0, 6.0, -23.0), loudness.Heard(6.0, 12.0, -35.0)]
    whole = 10 * math.log10((10**-2.3 + 10**-3.5) / 2)
    assert loudness.of_piece(lines, 0.0, 12.0) == pytest.approx(whole)
    assert loudness.of_piece(lines, 0.0, 7.0) == pytest.approx(
        10 * math.log10((6 * 10**-2.3 + 1 * 10**-3.5) / 7)
    )


def test_the_level_brings_a_bite_to_the_target_within_what_a_clip_allows() -> None:
    assert loudness.gain_db(-18.0, -22.0) == -4.0
    assert loudness.gain_db(-27.3, -22.0) == 5.3
    # Premiere's clip level stops at +12 dB.
    assert loudness.gain_db(-48.0, -22.0) == loudness.MOST_UP_DB
    assert loudness.gain_db(-21.8, -22.0) is None  # nobody hears 0.2 dB
    assert loudness.gain_db(None, -22.0) is None
    assert loudness.gain_db(-18.0, None) is None  # the library sets no level


def test_a_target_nobody_mixes_to_is_refused() -> None:
    assert loudness.check_target(-22.04) == -22.0
    for wrong in (22.0, -3.0, -60.0, float("nan")):
        with pytest.raises(ValueError, match="-40 to -8"):
            loudness.check_target(wrong)


# --- the meter ----------------------------------------------------------------------


@needs_ffmpeg
def test_the_meter_reads_a_tone_at_its_level_and_each_span_by_itself(tmp_path: Path) -> None:
    wav = tmp_path / "tone.wav"
    tone(wav, -23, -35)
    meter = loudness.readings(ffmpeg.loudness_meter(wav))
    assert loudness.of_span(meter, 0.0, 6.0) == pytest.approx(-23.0, abs=0.1)
    # The quiet half is not coloured by the loud half before it.
    assert loudness.of_span(meter, 6.0, 12.0) == pytest.approx(-35.0, abs=0.1)
    # A span shorter than one reading still has a level.
    assert loudness.of_span(meter, 2.0, 2.2) == pytest.approx(-23.0, abs=0.1)
    assert loudness.of_span(meter, 40.0, 41.0) is None


@needs_ffmpeg
def test_a_stretch_measured_by_itself_reads_the_same_as_in_the_whole_file(tmp_path: Path) -> None:
    wav = tmp_path / "tone.wav"
    tone(wav, -23, -35)
    part = loudness.readings(ffmpeg.loudness_meter(wav, 6.5, 5.0), 6.5)
    assert loudness.of_span(part, 7.0, 11.0) == pytest.approx(-35.0, abs=0.1)


# --- the timeline ---------------------------------------------------------------------


def _clip() -> fcp7.Clip:
    return fcp7.Clip(
        name="MVI_5249.MP4",
        path="/Volumes/GELCO/MVI_5249.MP4",
        duration_s=60.0,
        fps=29.97,
        width=1920,
        height=1080,
        has_audio=True,
    )


def _levels_written(xml: str) -> dict[str, str]:
    """clipitem id -> the level its Audio Levels filter carries."""
    root = ET.fromstring(xml.split("\n", 2)[2])  # noqa: S314 - our own output
    out: dict[str, str] = {}
    for item in root.iter("clipitem"):
        effect = item.find("./filter/effect")
        if effect is None:
            continue
        assert effect.findtext("effectid") == "audiolevels"
        assert effect.findtext("./parameter/parameterid") == "level"
        out[item.get("id", "")] = effect.findtext("./parameter/value") or ""
    return out


def test_a_level_is_written_on_both_sound_tracks_of_the_piece_and_no_other() -> None:
    cuts = [
        fcp7.Cut(_clip(), 10.0, 14.0, gain_db=-4.0),
        fcp7.Cut(_clip(), 20.0, 24.0),
        fcp7.Cut(_clip(), 30.0, 34.0, gain_db=30.0),
    ]
    written = _levels_written(fcp7.build_sequence("Levels", cuts))
    # -4 dB is a ratio of 0.631; more than Premiere's +12 dB stops there.
    assert written == {
        "clipitem-a1-1": "0.63096",
        "clipitem-a2-1": "0.63096",
        "clipitem-a1-3": "3.98109",
        "clipitem-a2-3": "3.98109",
    }


def test_selects_carry_the_level_given_for_each_moment() -> None:
    source = nle.Source(
        asset_id="a", clip=_clip(), relative_path="x/MVI_5249.MP4", captured_at=None, is_still=False
    )
    moments = [
        nle.Moment(asset_id="a", in_s=10.0, out_s=14.0, at_s=10.0, reason="first", rank=0),
        nle.Moment(asset_id="a", in_s=30.0, out_s=34.0, at_s=30.0, reason="second", rank=1),
    ]
    xml = nle.build_selects_xml("Bites", moments, {"a": source}, gains=[None, 6.0])
    assert set(_levels_written(xml)) == {"clipitem-a1-2", "clipitem-a2-2"}
    assert not _levels_written(nle.build_selects_xml("Bites", moments, {"a": source}))


# --- the catalogue ------------------------------------------------------------------


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    """A library with an interview (two lines of speech, the second
    unmeasured) and a drone clip nobody speaks over."""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'loudness.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "loudness-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_MEDIA_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    ids: dict[str, uuid.UUID] = {}
    async with factory() as db:
        library = Library(name="GELCO", root_path="/media/gelco")
        db.add(library)
        await db.flush()
        for name, audio in (("MVI_5249.MP4", "aac"), ("DJI_0100.MP4", None)):
            asset = Asset(
                library_id=library.id,
                relative_path=f"To Sort/{name}",
                filename=name,
                extension="mp4",
                media_type="video",
                fps=29.97,
                duration_s=60.0,
                width=1920,
                height=1080,
                audio_codec=audio,
                size_bytes=10_000,
                mtime=BASE,
                availability="online",
            )
            db.add(asset)
            await db.flush()
            ids[name] = asset.id
        transcript = Transcript(
            asset_id=ids["MVI_5249.MP4"],
            language="en",
            model_name="faster-whisper/base",
            full_text="We are the George E. Ley Company. We have been here since 1946.",
            segment_count=2,
        )
        db.add(transcript)
        await db.flush()
        db.add_all(
            [
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=500,
                    end_ms=5500,
                    text="We are the George E. Ley Company.",
                    loudness_lufs=-18.0,
                ),
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=6500,
                    end_ms=11500,
                    text="We have been here since 1946.",
                ),
            ]
        )
        await db.commit()
    yield {"factory": factory, "ids": ids, "library_id": library.id, "data": tmp_path / "data"}
    await engine.dispose()
    get_settings.cache_clear()


async def _stored(env: dict[str, Any]) -> list[float | None]:
    async with env["factory"]() as db:
        rows = await db.scalars(select(TranscriptSegment).order_by(TranscriptSegment.start_ms))
        return [row.loudness_lufs for row in rows]


async def test_a_rough_cut_levels_its_bite_and_leaves_the_drone_shot_alone(
    env: dict[str, Any],
) -> None:
    """The bite was recorded at -18 and the library mixes to -22: -4 dB on
    its two sound tracks. The drone shot has no speech and gets no level."""
    ids = env["ids"]
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db,
            "Ley",
            [
                CutIn(id=str(ids["MVI_5249.MP4"]), in_s=0.5, out_s=5.5),
                CutIn(id=str(ids["DJI_0100.MP4"]), in_s=0, out_s=8),
            ],
            record=False,
        )
    assert _levels_written(cut.xml) == {"clipitem-a1-1": "0.63096", "clipitem-a2-1": "0.63096"}
    assert cut.note.startswith(
        "2 cuts, 13.0s. Dialogue levelled to -22 LUFS on 1 of 2 pieces (-4 dB)."
    )


async def test_a_library_with_no_dialogue_level_leaves_every_clip_as_recorded(
    env: dict[str, Any],
) -> None:
    ids = env["ids"]
    async with env["factory"]() as db:
        library = await db.get(Library, env["library_id"])
        assert library is not None and library.dialogue_lufs == -22.0  # what a library starts at
        library.dialogue_lufs = None
        await db.commit()
        cut = await roughcut.build_rough_cut(
            db, "Ley", [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=0.5, out_s=5.5)], record=False
        )
    assert not _levels_written(cut.xml)
    assert "levelled" not in cut.note


async def test_speech_with_no_proxy_to_measure_is_built_without_a_level(
    env: dict[str, Any],
) -> None:
    """The second line was never measured and this machine has no proxy for
    the clip: the cut is still made, and nothing is invented."""
    ids = env["ids"]
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db, "Ley", [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=6.5, out_s=11.5)], record=False
        )
    assert not _levels_written(cut.xml)
    assert await _stored(env) == [-18.0, None]


@needs_ffmpeg
async def test_an_unmeasured_line_is_measured_from_the_proxy_the_first_time_it_is_cut(
    env: dict[str, Any],
) -> None:
    """A transcript older than the measure: the first cut that uses the line
    reads the proxy's sound there, keeps the answer, and levels the piece.
    The proxy plays -23 for six seconds, then -35."""
    ids = env["ids"]
    proxy = shots.proxy_path(env["data"], ids["MVI_5249.MP4"])
    proxy.parent.mkdir(parents=True, exist_ok=True)
    tone(proxy, -23, -35)
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db, "Ley", [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=6.5, out_s=11.5)], record=False
        )
    first, second = await _stored(env)
    # What was already measured is not measured again.
    assert first == -18.0
    assert second == pytest.approx(-35.0, abs=0.5)
    # -35 to -22 is 13 dB: more than a clip's level has, and the answer says so.
    assert _levels_written(cut.xml) == {"clipitem-a1-1": "3.98107", "clipitem-a2-1": "3.98107"}
    assert "stopped at the limit" in cut.note

    # The second time nothing is read: the proxy can be gone.
    proxy.unlink()
    async with env["factory"]() as db:
        again = await roughcut.build_rough_cut(
            db, "Ley", [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=6.5, out_s=11.5)], record=False
        )
    assert _levels_written(again.xml) == _levels_written(cut.xml)


@needs_ffmpeg
async def test_a_whole_transcript_is_measured_after_it_is_written(env: dict[str, Any]) -> None:
    ids = env["ids"]
    proxy = shots.proxy_path(env["data"], ids["MVI_5249.MP4"])
    proxy.parent.mkdir(parents=True, exist_ok=True)
    tone(proxy, -23, -35)
    async with env["factory"]() as db:
        assert await levels.measure_transcript(db, ids["MVI_5249.MP4"]) == 2
    assert (await _stored(env))[1] == pytest.approx(-35.0, abs=0.5)


async def test_a_cut_from_history_keeps_the_levels_it_was_built_with(env: dict[str, Any]) -> None:
    """Downloaded again after the library's dialogue level changed (or was
    switched off), a recorded cut has the mix it was built with; and a cut
    recorded before levels existed is not levelled by being downloaded."""
    ids = env["ids"]
    bite = [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=0.5, out_s=5.5)]
    async with env["factory"]() as db:
        built = await roughcut.build_rough_cut(db, "Ley", bite)
        assert built.recorded and built.cut_id
        library = await db.get(Library, env["library_id"])
        assert library is not None
        library.dialogue_lufs = -16.0
        await db.commit()
        again = await roughcut.rebuild(db, await roughcut.find_cut(db, built.cut_id), profile=None)
        assert _levels_written(again.cut.xml) == _levels_written(built.xml) != {}
        assert "as they were when the cut was built" in again.cut.note

        # A cut from before the measure: its pieces carry no level.
        for piece in await db.scalars(select(CutPiece)):
            piece.gain_db = None
        await db.commit()
        old = await roughcut.rebuild(db, await roughcut.find_cut(db, built.cut_id), profile=None)
    assert not _levels_written(old.cut.xml)
    assert "levels" not in old.cut.note


async def test_a_measurement_that_cannot_be_kept_still_levels_the_cut(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalogue refuses the write (a lock, a full disk). The builder's
    own session is untouched, where rolling it back would expire every row
    it holds, and the timeline is built with the level just measured."""
    ids = env["ids"]

    def measured(*_: object) -> list[loudness.Reading]:
        return [loudness.Reading(round(6.5 + n / 10, 1), -30.0) for n in range(4, 51)]

    monkeypatch.setattr(levels, "_meter", measured)

    async def refused(*_: object, **__: object) -> None:
        raise RuntimeError("database is locked")

    with monkeypatch.context() as during:
        during.setattr(levels.AsyncSession, "commit", refused)
        async with env["factory"]() as db:
            cut = await roughcut.build_rough_cut(
                db, "Ley", [CutIn(id=str(ids["MVI_5249.MP4"]), in_s=6.5, out_s=11.5)], record=False
            )
    assert _levels_written(cut.xml) == {"clipitem-a1-1": "2.51189", "clipitem-a2-1": "2.51189"}
    assert await _stored(env) == [-18.0, None]


def test_the_answer_says_how_many_pieces_were_levelled_and_by_how_much() -> None:
    assert levels.summary([None, None], set()) == ""
    assert levels.summary([-4.0, None, 2.5], {-22.0}) == (
        " Dialogue levelled to -22 LUFS on 2 of 3 pieces (-4 to +2.5 dB)."
    )
