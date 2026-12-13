"""In and out points in the gaps between words (media/cutpoints.py, the
brief's "Cut points and loudness").

A transcript's word times are good to about a tenth of a second, and a cut
made on them clips the first or last sound. The cut belongs in the gap: a
few frames before the sound starts, a little after it stops. Where the sound
starts is read from its level against the background around it, because on
10 December a silence detector found no silence under wind and traffic.
"""

import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Library, Transcript, TranscriptSegment
from framefound.media import cutpoints
from framefound.media.cutpoints import Envelope
from framefound.nle import roughcut
from framefound.nle import selects as nle
from framefound.nle.roughcut import CutIn
from framefound.processing import ffmpeg, shots

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
BASE = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def voice(
    *spoken: tuple[float, float], length_s: float = 8.0, background: float = -55.0
) -> Envelope:
    """A level every 20 ms: a voice at -25 dB during each of `spoken`, the
    background elsewhere."""
    steps = round(length_s / cutpoints.STEP_S)
    levels = []
    for n in range(steps):
        at = n * cutpoints.STEP_S
        levels.append(-25.0 if any(a <= at < b for a, b in spoken) else background)
    return Envelope(0.0, tuple(levels))


def bursts(dst: Path) -> None:
    """Six seconds of pink noise (wind) with a tone (a voice) well above it
    from 1.0 to 2.5 s and from 3.2 to 4.6 s."""
    said = "between(t,1.0,2.5)+between(t,3.2,4.6)"
    argv = ["ffmpeg", "-y", "-v", "error"]
    argv += ["-f", "lavfi", "-i", "anoisesrc=d=6:c=pink:a=0.01:r=48000"]
    argv += ["-f", "lavfi", "-i", f"aevalsrc='0.1*sin(2*PI*220*t)*({said})':s=48000:d=6"]
    argv += ["-filter_complex", "amix=inputs=2:normalize=0"]
    if dst.suffix == ".mp4":
        argv += ["-c:a", "aac", "-b:a", "128k"]
    subprocess.run([*argv, str(dst)], check=True, capture_output=True)  # noqa: S603


# --- where the sound starts and stops -----------------------------------------------


def test_the_start_of_a_word_is_found_whichever_side_the_transcript_erred() -> None:
    env = voice((1.0, 2.5))
    assert cutpoints.onset(env, 1.15) == 1.0  # the transcript was late
    assert cutpoints.onset(env, 0.85) == 1.0  # the transcript was early
    assert cutpoints.offset(env, 2.35) == 2.5
    assert cutpoints.offset(env, 2.62) == 2.5


def test_the_transcripts_time_stands_where_the_sound_cannot_say() -> None:
    # A wall of noise: nothing stands above anything.
    flat = Envelope(0.0, tuple([-30.0] * 400))
    assert cutpoints.onset(flat, 1.15) == 1.15
    assert cutpoints.offset(flat, 2.35) == 2.35
    # A word the sound of which is nowhere near where the transcript put it.
    assert cutpoints.onset(voice((3.0, 4.0)), 1.0) == 1.0


def test_a_click_does_not_move_the_cut() -> None:
    """Forty milliseconds of noise just before the line is not its start."""
    levels = list(voice((1.0, 2.5)).db)
    levels[42] = levels[43] = -20.0  # 0.84-0.88 s
    assert cutpoints.onset(Envelope(0.0, tuple(levels)), 0.9) == 1.0


def test_the_search_stops_at_the_line_before() -> None:
    """Two lines with no gap in the sound between them: the second does not
    start back inside the first."""
    env = voice((0.5, 2.0), (2.0, 3.5))
    assert cutpoints.onset(env, 2.1, 2.0) == 2.0


def test_a_cut_sits_a_few_frames_before_the_sound_and_a_little_after_it() -> None:
    env = voice((1.0, 2.5), (5.0, 6.0))
    assert cutpoints.cut_points(1.1, 2.4, None, 5.0, env) == (0.88, 2.7)
    # Without the sound, the same rule on the transcript's own times.
    assert cutpoints.cut_points(1.1, 2.4, None, 5.0) == (0.98, 2.6)
    # At the very start of a clip there is nothing before zero.
    assert cutpoints.cut_points(0.05, 1.0, None, None)[0] == 0.0


def test_in_a_short_gap_each_line_takes_half() -> None:
    """A tenth of a second between two lines: neither cut reaches into the
    other line."""
    first = cutpoints.cut_points(1.0, 2.0, None, 2.1)
    second = cutpoints.cut_points(2.1, 3.0, 2.0, None)
    assert first[1] == second[0] == 2.05


def test_talk_that_runs_on_does_not_take_the_next_lines_first_sound() -> None:
    """No pause between two lines: the sound never drops, so the search for
    where this one stops ran to the next line's start and one step past it,
    and the whole post-roll then sat on the neighbour's opening word."""
    env = voice((0.5, 3.5))
    _, out_s = cutpoints.cut_points(1.0, 1.9, None, 2.0, env)
    assert out_s == 2.0
    in_s, _ = cutpoints.cut_points(2.0, 3.0, 1.9, None, env)
    assert in_s == 1.9


def test_the_levels_ffmpeg_prints_are_read_on_the_clips_clock() -> None:
    printed = (
        "frame:0    pts:0       pts_time:0\n"
        "lavfi.astats.Overall.RMS_level=-26.000647\n"
        "frame:1    pts:320     pts_time:0.02\n"
        "lavfi.astats.Overall.RMS_level=-inf\n"
    )
    assert cutpoints.envelope(printed, 12.0) == Envelope(12.0, (-26.000647, cutpoints.SILENT_DB))
    assert cutpoints.envelope("") is None


@needs_ffmpeg
def test_a_voice_over_wind_is_found_in_real_sound(tmp_path: Path) -> None:
    wav = tmp_path / "wind.wav"
    bursts(wav)
    env = cutpoints.envelope(ffmpeg.level_envelope(wav))
    assert env is not None
    assert cutpoints.onset(env, 1.15) == pytest.approx(1.0, abs=0.03)
    assert cutpoints.offset(env, 2.35) == pytest.approx(2.5, abs=0.03)
    assert cutpoints.onset(env, 3.3, 2.5) == pytest.approx(3.2, abs=0.03)
    # Measured from part-way in, the clock is still the clip's.
    part = cutpoints.envelope(ffmpeg.level_envelope(wav, 2.0, 4.0), 2.0)
    assert part is not None
    assert cutpoints.onset(part, 3.3, 2.5) == pytest.approx(3.2, abs=0.03)


# --- sentences and soundbites ---------------------------------------------------------


def test_a_sentence_inside_a_segment_runs_between_the_gaps_around_its_words() -> None:
    """Two sentences in one segment. With word times, the second starts in
    the gap before "Your", not at a share of the segment's length."""
    words = [(10.0, 10.3), (10.3, 10.6), (10.6, 11.0), (12.0, 12.2), (12.2, 12.5), (12.5, 13.0)]
    segment = nle.Segment(10.0, 13.0, "Rain came in. Your crew stayed.", 9.9, 13.2, words)
    first, second = nle.sentences([segment])
    assert (first.text, second.text) == ("Rain came in.", "Your crew stayed.")
    # The segment's own cut points stay on its outer ends.
    assert (first.start_s, first.cut_in_s, second.end_s, second.cut_out_s) == (
        10.0,
        9.9,
        13.0,
        13.2,
    )
    assert first.end_s == 11.2  # 0.2 s after "in."
    assert second.start_s == 11.88  # 0.12 s before "Your"


def test_a_segment_whose_words_do_not_match_its_text_is_split_as_before() -> None:
    """The glossary made two words of one: the word times no longer line up,
    so the sentences share the segment's time by their length."""
    words = [(10.0, 10.3), (10.3, 10.6), (12.0, 12.5)]
    with_words = nle.Segment(10.0, 13.0, "Rain came in. Your crew stayed.", None, None, words)
    without = nle.Segment(10.0, 13.0, "Rain came in. Your crew stayed.")
    assert [(s.start_s, s.end_s) for s in nle.sentences([with_words])] == [
        (s.start_s, s.end_s) for s in nle.sentences([without])
    ]


def test_a_soundbite_starts_and_ends_at_its_lines_cut_points() -> None:
    lines = [
        nle.Segment(10.0, 13.0, "The mainline was the first thing", 9.85, 13.1),
        nle.Segment(13.2, 16.0, "we replaced this fall.", 13.15, 16.25),
    ]
    assert nle.speech_span(lines, 1)[:2] == (9.85, 16.25)
    # A bite the cap cut short ends where the cap put it, mid-breath.
    start, end, _ = nle.speech_span(lines, 0, max_s=4.0)
    assert (start, end) == (9.85, 13.1)
    long = [nle.Segment(0.0, 30.0, "One breath for thirty seconds.", 0.0, 30.2)]
    assert nle.speech_span(long, 0, max_s=20.0)[:2] == (0.0, 20.0)


# --- the catalogue ----------------------------------------------------------------------


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    """An interview whose two lines the transcript puts a little off where
    the proxy's sound has them (1.0-2.5 s and 3.2-4.6 s)."""
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'cutpoints.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "cutpoints-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_MEDIA_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        library = Library(name="GELCO", root_path="/media/gelco")
        db.add(library)
        await db.flush()
        asset = Asset(
            library_id=library.id,
            relative_path="To Sort/MVI_5219.MP4",
            filename="MVI_5219.MP4",
            extension="mp4",
            media_type="video",
            fps=29.97,
            duration_s=6.0,
            width=1920,
            height=1080,
            audio_codec="aac",
            size_bytes=10_000,
            mtime=BASE,
            availability="online",
        )
        db.add(asset)
        await db.flush()
        transcript = Transcript(
            asset_id=asset.id, language="en", model_name="fake", full_text="x", segment_count=2
        )
        db.add(transcript)
        await db.flush()
        db.add_all(
            [
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=1100,
                    end_ms=2400,
                    text="Corey ran the crew.",
                    words=[[1100, 1500, " Corey"], [1500, 2400, " crew."]],
                ),
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=3300,
                    end_ms=4500,
                    text="They finished early.",
                ),
            ]
        )
        await db.commit()
        asset_id = asset.id
    yield {"factory": factory, "asset_id": asset_id, "data": tmp_path / "data"}
    await engine.dispose()
    get_settings.cache_clear()


async def _points(env: dict[str, Any]) -> list[tuple[int | None, int | None]]:
    async with env["factory"]() as db:
        rows = await db.scalars(select(TranscriptSegment).order_by(TranscriptSegment.start_ms))
        return [(row.cut_in_ms, row.cut_out_ms) for row in rows]


def _proxy(env: dict[str, Any]) -> Path:
    proxy = shots.proxy_path(env["data"], uuid.UUID(str(env["asset_id"])))
    proxy.parent.mkdir(parents=True, exist_ok=True)
    return proxy


async def test_a_rough_cut_is_built_at_the_times_given_unless_asked_to_snap(
    env: dict[str, Any],
) -> None:
    """Existing callers see no change: the in and out they give are the in
    and out they get."""
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db, "Corey", [CutIn(id=str(env["asset_id"]), in_s=1.1, out_s=2.4)]
        )
        pieces = (await db.execute(select(roughcut.CutPiece))).scalars().all()
    assert [(p.in_ms, p.out_ms) for p in pieces] == [(1100, 2400)]
    assert "moved" not in cut.note


@needs_ffmpeg
async def test_snapping_moves_a_bites_ends_into_the_gaps_and_says_so(env: dict[str, Any]) -> None:
    """The transcript put the line at 1.1-2.4 s; its sound runs 1.0-2.5 s.
    Snapped, the piece runs from a few frames before the sound to a little
    after it, the points are kept on the transcript, and the answer counts
    what moved. A point far from any line stays where it was asked for."""
    bursts(_proxy(env))
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db,
            "Corey",
            [
                CutIn(id=str(env["asset_id"]), in_s=1.1, out_s=2.4),
                CutIn(id=str(env["asset_id"]), in_s=3.3, out_s=5.9),
            ],
            snap_to_speech=True,
        )
        pieces = (
            (await db.execute(select(roughcut.CutPiece).order_by(roughcut.CutPiece.position)))
            .scalars()
            .all()
        )
    (first_in, first_out), (second_in, second_out) = [(p.in_ms, p.out_ms) for p in pieces]
    assert first_in == pytest.approx(880, abs=40)  # 0.12 s before 1.0
    assert first_out == pytest.approx(2700, abs=40)  # 0.2 s after 2.5
    assert second_in == pytest.approx(3080, abs=40)
    assert second_out == 5900  # 1.3 s after the line: not its end, so not moved
    assert "3 in or out points moved to the gap between words (at most 0.6s)." in cut.note
    stored = await _points(env)
    assert stored[0] == (first_in, first_out) and stored[1][0] == second_in


async def test_with_no_proxy_snapping_changes_nothing(env: dict[str, Any]) -> None:
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db,
            "Corey",
            [CutIn(id=str(env["asset_id"]), in_s=1.1, out_s=2.4)],
            record=False,
            snap_to_speech=True,
        )
    assert "moved" not in cut.note
    assert await _points(env) == [(None, None), (None, None)]
