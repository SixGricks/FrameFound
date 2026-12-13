"""A reading the Speaker made, under a rough cut on a track of its own
(ADR-0029): named and marked as a synthetic voice in the timeline, kept
with the cut in history so it downloads again with it, and refused in
words when no editing computer could open the file."""

import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from test_roughcut import _sequence, env  # noqa: F401 - pytest fixture

from framefound.db.models import Cut, PathMapping, SpokenAudio
from framefound.nle import fcp7, roughcut
from framefound.nle.roughcut import CutError, CutIn


async def _reading(env: dict[str, Any], **over: Any) -> uuid.UUID:  # noqa: F811
    made: dict[str, Any] = {
        "purpose": "narration",
        "title": "Brookside intro",
        "library_id": env["library_id"],
        "path": "/media/intel/_framefound/Narration/Brookside intro.wav",
        "engine": "kokoro-onnx/0.6.1",
        "model": "onnx-community/Kokoro-82M-v1.0-ONNX",
        "voice": "af_heart",
        "script": "Forty-two acres in Brookside.",
        "audio_seconds": 12.5,
        "created_at": datetime(2026, 12, 13, 15, 0, tzinfo=UTC),
        **over,
    }
    async with env["factory"]() as db:
        row = SpokenAudio(**made)
        db.add(row)
        await db.commit()
        return row.id


def _cuts(env: dict[str, Any]) -> list[CutIn]:  # noqa: F811
    ids = env["ids"]
    return [
        CutIn(id=str(ids["Walkthrough.MP4"]), in_s=10, out_s=14, note="Front door"),
        CutIn(id=str(ids["DJI_0100.MP4"]), in_s=2, out_s=4),
    ]


def _tracks(xml: str) -> list[ET.Element]:
    return _sequence(xml).findall("./media/audio/track")


async def test_a_reading_lies_on_its_own_track_named_and_marked_synthetic(
    env: dict[str, Any],  # noqa: F811
) -> None:
    spoken = await _reading(env)
    async with env["factory"]() as db:
        plain = await roughcut.build_rough_cut(
            db, "Brookside 30", _cuts(env), profile="Mac Mini", record=False
        )
        cut = await roughcut.build_rough_cut(
            db, "Brookside 30", _cuts(env), profile="Mac Mini", narration="brookside INTRO"
        )
        row = (await db.execute(select(Cut))).scalars().one()

    # Without one, the timeline is what it always was: two audio tracks.
    assert len(_tracks(plain.xml)) == 2 and plain.narration is None
    assert "Synthetic" not in plain.xml

    tracks = _tracks(cut.xml)
    assert len(tracks) == 3
    [item] = tracks[2].findall("clipitem")
    assert item.findtext("name") == "Synthetic voice: Brookside intro.wav"
    # Whole, from the first frame: 12.5 s at 29.97 is 374 frames.
    assert (item.findtext("start"), item.findtext("end")) == ("0", "374")
    assert (item.findtext("in"), item.findtext("out")) == ("0", "374")
    assert item.findtext("file/pathurl") == (
        "file://localhost/Volumes/Intel/_framefound/Narration/Brookside%20intro.wav"
    )
    assert item.findtext("file/media/audio/channelcount") == "1"
    assert item.find("file/media/video") is None
    marker = item.find("marker")
    assert marker is not None and marker.findtext("name") == "Synthetic voice"
    comment = marker.findtext("comment") or ""
    assert "not a recording of a person" in comment
    assert "onnx-community/Kokoro-82M-v1.0-ONNX, voice af_heart, 13 Dec 2026" in comment
    assert "disclosure" in comment
    # The picture is 6 s and the reading 12.5 s: the sequence holds the longer.
    assert _sequence(cut.xml).findtext("duration") == "374"
    assert cut.duration_s == pytest.approx(6.0)
    # The picture's own tracks are as they were without it.
    assert ET.tostring(tracks[0]) == ET.tostring(_tracks(plain.xml)[0])

    assert cut.narration == {
        "id": str(spoken),
        "title": "Brookside intro",
        "file": "Brookside intro.wav",
        "seconds": 12.5,
        "model": "onnx-community/Kokoro-82M-v1.0-ONNX",
        "voice": "af_heart",
        "synthetic": True,
    }
    assert "marked as a synthetic voice; it is not fitted to the picture" in cut.note
    assert row.narration_id == spoken


async def test_a_cut_downloads_again_with_its_reading_for_any_computer(
    env: dict[str, Any],  # noqa: F811
) -> None:
    spoken = await _reading(env)
    async with env["factory"]() as db:
        db.add(
            PathMapping(
                library_id=env["library_id"],
                profile_name="DJ's PC",
                platform="windows",
                mapped_prefix="Y:\\",
            )
        )
        await db.commit()
        # By the start of its id, as the compact answers print ids.
        made = await roughcut.build_rough_cut(
            db, "Brookside 30", _cuts(env), profile="Mac Mini", narration=str(spoken)[:8]
        )
        assert made.cut_id is not None
        cut = await roughcut.find_cut(db, made.cut_id)
        mac = await roughcut.rebuild(db, cut, profile="Mac Mini")
        pc = await roughcut.rebuild(db, cut, profile="DJ's PC")
        bare = await roughcut.rebuild(db, cut, profile=None)

    assert mac.cut.xml == made.xml
    [item] = _tracks(pc.cut.xml)[2].findall("clipitem")
    assert item.findtext("file/pathurl") == (
        "file://localhost/Y%3A/_framefound/Narration/Brookside%20intro.wav"
    )
    assert item.findtext("marker/name") == fcp7.SYNTHETIC
    # With no profile the reading is offline like every clip, and says so.
    assert bare.cut.unmapped[-1] == "Brookside intro.wav"


async def test_the_newest_reading_of_a_name_is_the_one_meant(
    env: dict[str, Any],  # noqa: F811
) -> None:
    await _reading(env, audio_seconds=3.0, created_at=datetime(2026, 12, 12, tzinfo=UTC))
    newest = await _reading(
        env,
        path="/media/intel/_framefound/Narration/Brookside intro (2).wav",
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
    )
    async with env["factory"]() as db:
        cut = await roughcut.build_rough_cut(
            db, "T", _cuts(env), record=False, narration="Brookside intro"
        )
    assert cut.narration is not None and cut.narration["id"] == str(newest)
    assert cut.narration["file"] == "Brookside intro (2).wav"


async def test_a_reading_no_editing_computer_can_open_is_refused_in_words(
    env: dict[str, Any],  # noqa: F811
) -> None:
    kept = await _reading(
        env, title="Kept on the server", path="/data/speaker/Intel/x.wav", fallback=True
    )
    sample = await _reading(env, title="A sample", purpose="sample", library_id=None)
    elsewhere = await _reading(env, title="Moved", path="/somewhere/else/x.wav")
    async with env["factory"]() as db:
        for ref, sentence in (
            ("No such reading", r"^No reading 'No such reading'\. What the Speaker has read"),
            (str(kept), "is kept on the FrameFound server, not in a library's folder"),
            (str(sample), "is a sample from Try it on a sample"),
            # A sample is not found by its name: only readings written to a library are.
            ("A sample", "^No reading 'A sample'"),
            (str(elsewhere), "is kept on the FrameFound server"),
        ):
            with pytest.raises(CutError, match=sentence):
                await roughcut.build_rough_cut(db, "T", _cuts(env), narration=ref)
        # Refused before anything is built: nothing is in history.
        assert (await db.execute(select(Cut))).scalars().all() == []
        # A blank name asks for none.
        plain = await roughcut.build_rough_cut(db, "T", _cuts(env), record=False, narration="  ")
    assert plain.narration is None


def test_a_reading_with_no_length_writes_no_track() -> None:
    clip = fcp7.Clip(name="a.mp4", path="/v/a.mp4", duration_s=10.0, fps=25.0, has_audio=True)
    xml = fcp7.build_sequence(
        "T",
        [fcp7.Cut(clip, 0.0, 2.0)],
        narration=fcp7.Narration(name="n.wav", path="/v/n.wav", duration_s=0.0),
    )
    assert len(_tracks(xml)) == 2


async def test_a_narrated_timeline_still_comes_back_when_history_cannot_be_written(
    env: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed history write rolls the session back, which forgets every
    row it had loaded, the reading among them. The answer must not need to
    read the reading again."""
    from framefound.db.models import CutPiece
    from framefound.nle import shotlist

    spoken = await _reading(env)

    async def broken(db: Any, *_args: object, **_kwargs: object) -> Cut:
        db.add(Cut(title="half"))
        await db.flush()
        db.add(CutPiece(cut_id=None, filename="x"))
        await db.flush()
        raise AssertionError("unreachable")

    monkeypatch.setattr(shotlist, "record_cut", broken)
    async with env["factory"]() as db:
        kept = await roughcut.build_rough_cut(
            db, "Brookside 30", _cuts(env), profile="Mac Mini", narration=str(spoken)
        )
    assert kept.recorded is False
    assert kept.narration is not None and kept.narration["seconds"] == 12.5
    assert "Narration 'Brookside intro.wav' (12.5s)" in kept.note
    assert len(_tracks(kept.xml)) == 3
