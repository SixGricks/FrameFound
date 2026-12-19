"""A cut rendered to one MP4 from the proxies.

- **Every piece is made to one shape and stitched without re-encoding,**
  so a clip with no sound, a speed change and a photograph all join.
- **Captions and a name line** are the transcript's lines inside a piece.
- **A clip with no playable copy stops the render, by name.**
- **The state is kept beside the file** and a render nobody has heard
  from is called stopped.

The clips are test patterns made by ffmpeg, not footage.
"""

import json
import shutil
import subprocess
import uuid as uuidlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from test_face_recheck import env  # noqa: F401

from framefound.db.models import (
    Asset,
    Cut,
    CutPiece,
    Library,
    Person,
    Transcript,
    TranscriptSegment,
)
from framefound.media import cut_render
from framefound.media.cut_render import Caption, Clip, Status, ass_for, captions_in, piece_argv
from framefound.processing import shots as shot_paths

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)


def _pattern(path: Path, seconds: float, sound: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=s=640x360:r=25:d={seconds}",
    ]
    if sound:
        argv += ["-f", "lavfi", "-i", f"sine=f=440:d={seconds}"]
    argv += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if sound:
        argv += ["-c:a", "aac"]
    subprocess.run([*argv, str(path)], check=True, capture_output=True)  # noqa: S603
    return path


def _probe(path: Path) -> dict:
    out = subprocess.run(  # noqa: S603
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],  # noqa: E501, S607
        check=True,
        capture_output=True,
    ).stdout
    return json.loads(out)


# --------------------------------------------------------------- the pieces


def test_a_piece_keeps_its_sound_and_its_level() -> None:
    argv = piece_argv(Clip(Path("/p/a.mp4"), 2.0, 5.0, gain_db=-3.5), Path("/w/p.mp4"), True)

    assert argv[argv.index("-ss") + 1] == "2.000"
    assert "volume=-3.50dB" in argv[argv.index("-af") + 1]
    assert "anullsrc=r=48000:cl=stereo" not in argv


def test_a_piece_at_another_speed_is_given_silence_and_its_new_length() -> None:
    clip = Clip(Path("/p/a.mp4"), 0.0, 8.0, speed=2.0)
    argv = piece_argv(clip, Path("/w/p.mp4"), True)

    assert clip.length_s == 4.0
    assert "setpts=PTS/2.0000" in argv[argv.index("-vf") + 1]
    assert "anullsrc=r=48000:cl=stereo" in argv
    assert argv[-1] == "/w/p.mp4" and argv[argv.index("-c:v") - 1] == "4.000"


def test_captions_are_the_lines_inside_the_piece_in_its_own_time() -> None:
    lines = [
        (0.0, 3.0, "Before."),
        (4.0, 7.0, "We have been here since 1946."),
        (9.5, 14.0, "After."),
    ]

    shown = captions_in(lines, 3.5, 10.0, 1.0)

    assert shown == (Caption(0.5, 3.5, "We have been here since 1946."),)


def test_a_caption_file_cannot_be_given_tags_by_a_transcript() -> None:
    clip = Clip(
        Path("/p/a.mp4"),
        0,
        6,
        captions=(Caption(0.5, 3.0, "Say {\\b1}this\nnow"),),
        name="Brian Ley",
    )

    text = ass_for(clip)

    assert "Dialogue: 1,0:00:00.00,0:00:03.50,Name,,0,0,0,,Brian Ley" in text
    assert "Dialogue: 0,0:00:00.50,0:00:03.00,Caption,,0,0,0,,Say (/b1)this now" in text


@needs_ffmpeg
def test_unlike_pieces_join_into_one_file(tmp_path: Path) -> None:
    with_sound = _pattern(tmp_path / "a.mp4", 4)
    silent = _pattern(tmp_path / "b.mp4", 4, sound=False)
    still = tmp_path / "c.png"
    red = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=800x800",
        "-frames:v",
        "1",
        str(still),
    ]
    subprocess.run(  # noqa: S603
        red,
        check=True,
        capture_output=True,
    )
    clips = [
        Clip(
            with_sound,
            1.0,
            3.0,
            gain_db=-6.0,
            captions=(Caption(0.2, 1.8, "Hello there."),),
            name="Brian Ley",
        )
        if cut_render.can_burn_text()
        else Clip(with_sound, 1.0, 3.0, gain_db=-6.0),
        Clip(silent, 0.0, 2.0),
        Clip(with_sound, 0.0, 4.0, speed=2.0),
        Clip(still, 0.0, 1.5, is_still=True),
    ]
    out = tmp_path / "out" / "cut.mp4"
    seen: list[int] = []

    cut_render.render(clips, out, progress=seen.append)

    probed = _probe(out)
    kinds = sorted(stream["codec_type"] for stream in probed["streams"])
    assert kinds == ["audio", "video"]
    video = next(s for s in probed["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1280, 720)
    assert abs(float(probed["format"]["duration"]) - 7.5) < 0.35
    assert seen == [1, 2, 3, 4]
    assert not out.with_suffix(".mp4.tmp").exists()


# ------------------------------------------------------------------ a cut


async def _cut(env: dict, proxies: bool = True) -> dict:  # noqa: F811
    data_dir: Path = env["data_dir"]
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path=str(data_dir))
        brian = Person(name="Brian Ley", slug="brian-ley")
        db.add_all([library, brian])
        await db.flush()
        clips = []
        for name in ("MVI_5249.MP4", "DJI_0049.MP4"):
            asset = Asset(
                library_id=library.id,
                relative_path=name,
                filename=name,
                extension="mp4",
                media_type="video",
                size_bytes=10,
                mtime=datetime(2026, 12, 10, tzinfo=UTC),
                duration_s=4.0,
            )
            db.add(asset)
            clips.append(asset)
        await db.flush()
        transcript = Transcript(
            asset_id=clips[0].id, language="en", model_name="fake", segment_count=1
        )
        db.add(transcript)
        await db.flush()
        db.add(
            TranscriptSegment(
                transcript_id=transcript.id,
                start_ms=500,
                end_ms=3_000,
                text="We have been here since 1946.",
                speaker_person_id=brian.id,
                speaker_state="confirmed",
            )
        )
        cut = Cut(title="GELCO 30", piece_count=3, duration_s=5.0)
        db.add(cut)
        await db.flush()
        db.add_all(
            [
                CutPiece(
                    cut_id=cut.id,
                    position=0,
                    asset_id=clips[0].id,
                    filename="MVI_5249.MP4",
                    in_ms=0,
                    out_ms=3_500,
                    gain_db=-2.0,
                ),  # noqa: E501
                CutPiece(
                    cut_id=cut.id,
                    position=1,
                    asset_id=clips[1].id,
                    filename="DJI_0049.MP4",
                    in_ms=1_000,
                    out_ms=3_000,
                    speed=2.0,
                ),  # noqa: E501
                CutPiece(
                    cut_id=cut.id,
                    position=2,
                    asset_id=None,
                    filename="GONE.MP4",
                    in_ms=0,
                    out_ms=2_000,
                ),  # noqa: E501
            ]
        )
        await db.commit()
        ids = {"cut": cut.id, "clips": [c.id for c in clips]}
    if proxies and shutil.which("ffmpeg"):
        _pattern(shot_paths.proxy_path(data_dir, ids["clips"][0]), 4)
        _pattern(shot_paths.proxy_path(data_dir, ids["clips"][1]), 4, sound=False)
    return ids


async def test_a_clip_with_no_playable_copy_stops_the_render_by_name(env: dict) -> None:  # noqa: E501, F811
    made = await _cut(env, proxies=False)
    client: AsyncClient = env["client"]

    asked = await client.post(f"/api/v1/cuts/{made['cut']}/render")

    assert asked.status_code == 409
    assert "No playable copy has been made yet of: DJI_0049.MP4, MVI_5249.MP4" in asked.text
    state = (await client.get(f"/api/v1/cuts/{made['cut']}/render")).json()
    assert state["state"] == "none"


@needs_ffmpeg
async def test_a_cut_is_asked_for_rendered_and_served(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = await _cut(env)
    client: AsyncClient = env["client"]
    woken: list[uuidlib.UUID] = []
    monkeypatch.setattr(cut_render, "wake", woken.append)
    text = cut_render.can_burn_text()
    url = f"/api/v1/cuts/{made['cut']}/render"

    asked = await client.post(url, json={"captions": text, "names": text})
    assert asked.status_code == 202, asked.text
    assert asked.json()["state"] == "queued"
    assert (asked.json()["pieces"], asked.json()["duration_s"]) == (2, 4.5)
    assert asked.json()["left_out"] == ["GONE.MP4"]
    # Asked again while it waits: the same render, and no second wake-up.
    assert (await client.post(url)).json()["state"] == "queued"
    assert woken == [made["cut"]]
    assert (await client.get(f"{url}/file")).status_code == 404

    async with env["factory"]() as db:
        done = await cut_render.run(db, env["data_dir"], made["cut"])
        if text:
            planned = await cut_render.plan(
                db, env["data_dir"], await db.get(Cut, made["cut"]), captions=True, names=True
            )
            assert planned.clips[0].name == "Brian Ley"
            assert planned.clips[0].captions == (
                Caption(0.5, 3.0, "We have been here since 1946."),
            )
            assert planned.clips[1].captions == () and planned.clips[1].name is None

    assert done.state == "done", done.message
    state = (await client.get(url)).json()
    assert state["state"] == "done" and state["pieces_done"] == 2 and state["bytes"] > 1000
    served = await client.get(state["url"])
    assert served.status_code == 200
    assert served.headers["content-type"] == "video/mp4"

    # Deleting the cut takes its preview with it.
    assert (await client.delete(f"/api/v1/cuts/{made['cut']}")).status_code == 204
    assert not cut_render.video_path(env["data_dir"], made["cut"]).exists()


def test_a_render_nobody_has_heard_from_is_called_stopped(tmp_path: Path) -> None:
    cut_id = uuidlib.uuid4()
    asked = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    cut_render.write_status(tmp_path, cut_id, Status(state="working", asked_at=asked.isoformat()))

    soon = cut_render.read_status(tmp_path, cut_id, asked + timedelta(minutes=10))
    late = cut_render.read_status(tmp_path, cut_id, asked + timedelta(hours=1))

    assert soon.state == "working"
    assert late.state == "failed" and "Ask for it again" in late.message


def test_a_finished_render_whose_file_is_gone_is_no_render(tmp_path: Path) -> None:
    cut_id = uuidlib.uuid4()
    cut_render.write_status(tmp_path, cut_id, Status(state="done"))

    assert cut_render.read_status(tmp_path, cut_id).state == "none"
