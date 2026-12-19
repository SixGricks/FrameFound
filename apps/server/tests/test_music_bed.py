"""A music bed under a sequence (nle/fcp7.py `Music`): the file's left
and right channels on two tracks after the clips' own, linked to each
other, cut off where the picture ends; a sequence without one is written
exactly as before."""

import xml.etree.ElementTree as ET

from sqlalchemy import delete, select
from test_mcp import _text, connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_video import BASE, _video

from framefound.db.models import Asset, Cut, Library
from framefound.nle import fcp7, roughcut

CLIP = fcp7.Clip(
    name="DJI_0042.MP4",
    path="/Volumes/Intel/Ledgerock/DJI_0042.MP4",
    duration_s=60.0,
    fps=29.97,
    width=3840,
    height=2160,
    has_audio=True,
)
SONG = fcp7.Music(name="Morning.wav", path="/Volumes/Intel/Music/Morning.wav", duration_s=180.0)


def _tracks(xml: str) -> list[ET.Element]:
    return ET.fromstring(xml).findall("./sequence/media/audio/track")  # noqa: S314 - our own XML


def test_the_bed_is_two_linked_clips_of_one_file_cut_to_the_picture() -> None:
    cuts = [fcp7.Cut(CLIP, 10.0, 14.0), fcp7.Cut(CLIP, 30.0, 36.0)]

    xml = fcp7.build_sequence("With music", cuts, music=SONG)

    tracks = _tracks(xml)
    assert len(tracks) == 4, "the clips' own two, then left and right"
    left, right = tracks[2].find("clipitem"), tracks[3].find("clipitem")
    assert left is not None and right is not None
    picture = ET.fromstring(xml).findtext("./sequence/duration")  # noqa: S314
    for item, channel in ((left, "1"), (right, "2")):
        assert item.findtext("name") == "Morning.wav"
        assert (item.findtext("start"), item.findtext("end")) == ("0", picture)
        assert item.findtext("sourcetrack/trackindex") == channel
        links = [
            (link.findtext("linkclipref"), link.findtext("trackindex"))
            for link in item.findall("link")
        ]
        assert links == [("clipitem-music-left", "3"), ("clipitem-music-right", "4")]
    # One file, described once and referred to the second time.
    assert left.findtext("file/pathurl", "").endswith("/Music/Morning.wav")
    assert left.findtext("file/media/audio/channelcount") == "2"
    file_right = right.find("file")
    assert file_right is not None and file_right.get("id") == "file-music"
    assert len(file_right) == 0


def test_a_song_shorter_than_the_picture_runs_its_own_length_at_its_level() -> None:
    short = fcp7.Music(name="Sting.wav", path="/m/Sting.wav", duration_s=2.0, gain_db=-18.0)

    xml = fcp7.build_sequence("Short", [fcp7.Cut(CLIP, 0.0, 10.0)], music=short)

    left = _tracks(xml)[2].find("clipitem")
    assert left is not None
    assert left.findtext("end") == str(fcp7.frames(2.0, 29.97))
    assert left.findtext("filter/effect/effectid") == "audiolevels"
    assert ET.fromstring(xml).findtext("./sequence/duration") == str(  # noqa: S314
        fcp7.frames(10.0, 29.97)
    )


def test_the_bed_goes_after_a_reading_and_no_bed_changes_nothing() -> None:
    cuts = [fcp7.Cut(CLIP, 0.0, 5.0)]
    reading = fcp7.Narration(name="vo.wav", path="/m/vo.wav", duration_s=4.0)

    plain = fcp7.build_sequence("Plain", cuts)
    both = fcp7.build_sequence("Plain", cuts, narration=reading, music=SONG)

    assert plain == fcp7.build_sequence("Plain", cuts, music=None)
    assert "clipitem-music" not in plain and "<link>" not in plain
    tracks = _tracks(both)
    assert len(tracks) == 5
    assert tracks[2].find("clipitem").get("id") == "clipitem-narration"  # type: ignore[union-attr]
    assert [link.findtext("trackindex") for link in tracks[3].find("clipitem").findall("link")] == [  # type: ignore[union-attr]
        "4",
        "5",
    ]


# --- through the connector ------------------------------------------------------


async def _song(env: dict, media_type: str = "audio") -> str:  # noqa: F811
    async with env["factory"]() as db:
        library = (await db.execute(Library.__table__.select())).first()
        song = Asset(
            library_id=library.id,
            relative_path="Music/Morning.wav",
            filename="Morning.wav",
            extension="wav",
            media_type=media_type,
            audio_codec="pcm_s16le",
            duration_s=180.0,
            size_bytes=10_000,
            mtime=BASE,
            availability="online",
        )
        db.add(song)
        await db.commit()
        return str(song.id)


async def test_a_cut_keeps_its_music_through_a_download_and_a_revision(env: dict) -> None:  # noqa: F811
    video = str(await _video(env))
    song = await _song(env)
    asked = {
        "title": "With music",
        "profile": "Mac Mini",
        "music": song[:8],
        "music_gain_db": -18,
        "cuts": [
            {"id": video, "in_s": 10, "out_s": 14},
            {"id": video, "in_s": 30, "out_s": 36},
        ],
    }
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        built = await session.call_tool("build_rough_cut", asked)
        assert not built.is_error, _text(built)
        async with env["factory"]() as db:
            first = (await db.execute(select(Cut))).scalar_one()
            again = await roughcut.rebuild(db, first, profile="Mac Mini")
        revised = await session.call_tool(
            "revise_cut",
            {"cut": str(first.id), "changes": [{"do": "drop", "piece": 2}]},
        )
        not_sound = await session.call_tool(
            "build_rough_cut", {**asked, "music": video, "title": "Wrong"}
        )

    said = _text(built)
    assert "Music 'Morning.wav' lies under the first 10.0s on two linked tracks" in said
    assert "at -18 dB" in said
    assert (str(first.music_asset_id), first.music_gain_db) == (song, -18.0)
    assert "clipitem-music-left" in again.cut.xml and "Music/Morning.wav" in again.cut.xml

    assert not revised.is_error, _text(revised)
    assert "Music 'Morning.wav' lies under the first 4.0s" in _text(revised)
    async with env["factory"]() as db:
        second = (await db.execute(select(Cut).where(Cut.version == 2))).scalar_one()
    assert (str(second.music_asset_id), second.music_gain_db) == (song, -18.0)

    assert not_sound.is_error and "is not a sound file" in _text(not_sound)


async def test_a_song_that_left_the_catalogue_does_not_stop_the_download(env: dict) -> None:  # noqa: F811
    video = str(await _video(env))
    song = await _song(env)
    asked = {"title": "With music", "music": song, "cuts": [{"id": video, "in_s": 0, "out_s": 5}]}
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        assert not (await session.call_tool("build_rough_cut", asked)).is_error
    async with env["factory"]() as db:
        await db.execute(delete(Asset).where(Asset.filename == "Morning.wav"))
        await db.commit()
        cut = (await db.execute(select(Cut))).scalar_one()
        again = await roughcut.rebuild(db, cut, profile=None)

    assert "clipitem-music" not in again.cut.xml
    assert again.cut.cuts == 1
