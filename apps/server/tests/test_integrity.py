"""Is this file whole? (framefound/processing/integrity.py)

Written for 2026-12: MVI_5243 came off the card as 0 bytes and sat in
`To Sort` with no warning, and a clip whose copy had stopped partway would
have been given a proxy and a transcript of the half that arrived. The
metadata stage now asks `check_media` about every file it probes.

The files here are real ones, made with FFmpeg and then cut, as a failed
copy cuts them. Half of the cases are what must not be called damaged: a
file marked damaged is taken out of the pipeline, so a wrong verdict costs
more than a missed one.

Skipped where FFmpeg is not installed; the VM gate and CI have it.
"""

import shutil
import subprocess
import sys
import types
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_integrity_from_bytes import SHORT_TAILS

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Job, Library
from framefound.media.detect import media_type_for
from framefound.processing import integrity
from framefound.processing import tasks as task_module
from framefound.processing.integrity import (
    DAMAGED_STATUS,
    NO_INDEX_REASON,
    NOT_CHECKED,
    check_media,
)
from framefound.processing.probe import probe_media
from framefound.scanner import __main__ as scanner
from framefound.scanner.identity import full_hash

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)

SECONDS = 4
PICTURE = ["-f", "lavfi", "-i", f"testsrc2=s=320x240:r=30:d={SECONDS}"]
SOUND = ["-f", "lavfi", "-i", f"sine=frequency=440:duration={SECONDS}"]
H264_AAC = ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac"]
# Long enough ago for every sweep's grace period to have passed.
OLD = datetime.now(UTC) - timedelta(days=1)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True, timeout=120)  # noqa: S603, S607


@pytest.fixture(scope="module")
def whole(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """One whole file of each kind, as a camera, a phone or an export
    writes it: `mp4` with its index last (cameras), `faststart` with it first
    (exports for the web), `fragmented` in pieces (screen recorders)."""
    out = tmp_path_factory.mktemp("whole")
    made = {
        "mp4": out / "MVI_5243.MP4",
        "faststart": out / "export.mp4",
        "fragmented": out / "recording.mp4",
        "mov": out / "IMG_0412.MOV",
        "m4a": out / "memo.m4a",
        "mkv": out / "capture.mkv",
        "wav": out / "music.wav",
        "mp3": out / "music.mp3",
        "aiff": out / "music.aiff",
        "jpg": out / "DJI_0027.JPG",
        "png": out / "frame.png",
    }
    _ffmpeg(*PICTURE, *SOUND, *H264_AAC, str(made["mp4"]))
    _ffmpeg(*PICTURE, *SOUND, *H264_AAC, "-movflags", "+faststart", str(made["faststart"]))
    _ffmpeg(
        *PICTURE,
        *SOUND,
        *H264_AAC,
        "-movflags",
        "frag_keyframe+empty_moov",
        str(made["fragmented"]),
    )
    _ffmpeg(*PICTURE, *SOUND, *H264_AAC, str(made["mov"]))
    _ffmpeg(*PICTURE, *SOUND, *H264_AAC, str(made["mkv"]))
    _ffmpeg(*SOUND, "-c:a", "aac", str(made["m4a"]))
    _ffmpeg(*SOUND, str(made["wav"]))
    _ffmpeg(*SOUND, str(made["mp3"]))
    _ffmpeg(*SOUND, str(made["aiff"]))
    Image.new("RGB", (64, 48), (120, 90, 60)).save(made["jpg"], "JPEG")
    Image.new("RGB", (64, 48), (60, 90, 120)).save(made["png"], "PNG")
    return made


def _boxes(data: bytes) -> dict[bytes, tuple[int, int]]:
    """Where each top-level box of an MP4 starts and ends."""
    found: dict[bytes, tuple[int, int]] = {}
    at = 0
    while at + 8 <= len(data):
        length = int.from_bytes(data[at : at + 4], "big")
        found[data[at + 4 : at + 8]] = (at, at + length)
        at += length
    return found


def _kb(count: int) -> str:
    return f"{count / 1024:.1f} KB"


def _checked(path: Path, fields: dict[str, Any] | None = None) -> str | None:
    """What the metadata stage would be told about `path`: probed for real,
    then checked."""
    kind = media_type_for(path.name)
    assert kind is not None
    return check_media(path, kind, probe_media(path, kind) if fields is None else fields)


# --- whole files --------------------------------------------------------------


@pytest.mark.parametrize(
    "kind", ["mp4", "faststart", "mov", "m4a", "mkv", "wav", "mp3", "aiff", "jpg", "png"]
)
def test_a_whole_file_is_not_called_damaged(whole: dict[str, Path], kind: str) -> None:
    """The first thing the check has to get right: a damaged file gets no
    thumbnail, proxy or transcript, so nothing whole may be marked."""
    assert _checked(whole[kind]) is None


# --- MP4, MOV, M4A: what the boxes say -----------------------------------------


def test_a_copy_that_stopped_partway_is_cut_short(whole: dict[str, Path], tmp_path: Path) -> None:
    """A clip whose copy stopped at 60% was catalogued as an ordinary video
    with no length. Now it says the copy was cut and by how much."""
    data = whole["mp4"].read_bytes()
    kept = len(data) * 6 // 10
    cut = tmp_path / "MVI_5243.MP4"
    cut.write_bytes(data[:kept])

    missing = _boxes(data)[b"mdat"][1] - kept
    assert _checked(cut) == (
        f"cut short: it ends at least {_kb(missing)} early, before its moov atom "
        "(the index); the copy or the recording stopped partway"
    )


def test_a_file_that_ends_before_its_index_has_no_moov_atom(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """ftyp and mdat and nothing after: what a camera leaves when the battery
    dies, and what a copy leaves when it stops just before the index. The
    picture data is all there and no player can find a frame in it."""
    data = whole["mp4"].read_bytes()
    unfinished = tmp_path / "DJI_0064.MP4"
    unfinished.write_bytes(data[: _boxes(data)[b"moov"][0]])

    assert _checked(unfinished) == NO_INDEX_REASON
    assert "no moov atom" in NO_INDEX_REASON


def test_a_cut_is_caught_when_the_index_came_first(whole: dict[str, Path], tmp_path: Path) -> None:
    """An export written for the web has its index at the front. Cut in the
    middle, it still reads as a whole clip: ffprobe reports the full length
    and every frame, and the proxy made from it stops halfway."""
    data = whole["faststart"].read_bytes()
    kept = len(data) // 2
    cut = tmp_path / "export.mp4"
    cut.write_bytes(data[:kept])

    fields = probe_media(cut, "video")
    assert fields["duration_s"] == pytest.approx(SECONDS, abs=0.1), "the probe sees nothing wrong"
    assert check_media(cut, "video", fields) == (
        f"cut short: it ends at least {_kb(len(data) - kept)} early; the copy stopped partway"
    )


def test_a_cut_inside_the_index_is_caught(whole: dict[str, Path], tmp_path: Path) -> None:
    """The last few kilobytes of a camera's file are its index. A copy that
    lost only those lost the whole clip."""
    data = whole["mov"].read_bytes()
    cut = tmp_path / "IMG_0412.MOV"
    cut.write_bytes(data[:-100])

    assert _checked(cut) == "cut short: it ends at least 100 bytes early; the copy stopped partway"


def test_a_box_of_more_than_4_gb_is_followed_by_its_long_length(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """A clip over 4 GB writes the length of its picture data in eight bytes
    after the box's name, with a 1 where the length usually is. Read as a
    length, that 1 is no box at all, and every long take would end the walk
    before its index."""
    data = whole["mp4"].read_bytes()
    boxes = _boxes(data)
    free, mdat = boxes[b"free"], boxes[b"mdat"]
    assert free == (mdat[0] - 8, mdat[0]), "the spare eight bytes FFmpeg leaves for this"
    long_form = (1).to_bytes(4, "big") + b"mdat" + (mdat[1] - free[0]).to_bytes(8, "big")
    rewritten = data[: free[0]] + long_form + data[mdat[0] + 8 :]
    long_take = tmp_path / "MVI_5249.MP4"
    long_take.write_bytes(rewritten)

    fields = probe_media(long_take, "video")
    assert fields["duration_s"] == pytest.approx(SECONDS, abs=0.1), "still a playable file"
    assert check_media(long_take, "video", fields) is None

    long_take.write_bytes(rewritten[: len(rewritten) // 2])
    missing = mdat[1] - len(rewritten) // 2
    assert (_checked(long_take) or "").startswith(
        f"cut short: it ends at least {_kb(missing)} early, before its moov atom"
    )


def test_a_long_take_says_how_much_is_missing_in_gigabytes(tmp_path: Path) -> None:
    """The size that matters to somebody deciding whether to copy a card
    again: a 6 GB clip of which 24 bytes arrived."""
    ftyp = (16).to_bytes(4, "big") + b"ftypisom" + bytes(4)
    mdat = (1).to_bytes(4, "big") + b"mdat" + (6 * 1024**3).to_bytes(8, "big")
    clip = tmp_path / "MVI_5250.MP4"
    clip.write_bytes(ftyp + mdat + b"\x00" * 8)

    assert (check_media(clip, "video", {}) or "").startswith(
        "cut short: it ends at least 6.0 GB early"
    )


def test_a_last_box_may_run_to_the_end_of_the_file(whole: dict[str, Path], tmp_path: Path) -> None:
    """A length of 0 means "the rest of the file", which is how a recorder
    that does not know the length yet writes its picture data. After an
    index it is a whole file; with no index it is the recording that was
    never finished."""
    data = whole["faststart"].read_bytes()
    mdat = _boxes(data)[b"mdat"]
    open_ended = data[: mdat[0]] + (0).to_bytes(4, "big") + data[mdat[0] + 4 :]
    streamed = tmp_path / "stream.mp4"
    streamed.write_bytes(open_ended)
    assert _checked(streamed) is None

    data = whole["mp4"].read_bytes()
    mdat = _boxes(data)[b"mdat"]
    streamed.write_bytes(data[: mdat[0]] + (0).to_bytes(4, "big") + data[mdat[0] + 4 : mdat[1]])
    assert _checked(streamed) == NO_INDEX_REASON

    # The oldest QuickTime recorders wrote one such box from the first byte.
    streamed.write_bytes((0).to_bytes(4, "big") + data[mdat[0] + 4 : mdat[1]])
    assert _checked(streamed) == NO_INDEX_REASON


def test_a_fragmented_recording_is_whole_wherever_it_stops(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """A recording written in fragments is made to survive being
    interrupted: what is there plays. Where it stops says nothing about
    damage, so nothing is said."""
    assert _checked(whole["fragmented"]) is None

    data = whole["fragmented"].read_bytes()
    stopped = tmp_path / "recording.mp4"
    stopped.write_bytes(data[: len(data) * 6 // 10])
    assert _checked(stopped) is None


@pytest.mark.parametrize(
    "appended",
    [
        b'<?xml version="1.0" encoding="UTF-8"?><NonRealTimeMeta></NonRealTimeMeta>',
        bytes(4096),
        b"\x00\x00\x00\x00",
    ],
    ids=["a block of text", "padding", "four spare bytes"],
)
def test_what_a_camera_appends_after_the_last_box_is_not_a_cut(
    whole: dict[str, Path], tmp_path: Path, appended: bytes
) -> None:
    """Cameras and phones write their own data after the last box. The
    first eight bytes of a block of text read as a box a gigabyte long, and
    a whole clip must not be reported as missing a gigabyte."""
    clip = tmp_path / "C0012.MP4"
    clip.write_bytes(whole["mp4"].read_bytes() + appended)

    assert _checked(clip) is None


@pytest.mark.parametrize("tail", SHORT_TAILS.values(), ids=SHORT_TAILS.keys())
@pytest.mark.parametrize("kind", ["mp4", "faststart"])
def test_a_short_box_after_a_whole_clip_is_not_a_cut(
    whole: dict[str, Path], tmp_path: Path, kind: str, tail: bytes
) -> None:
    """A clip with its index and all its picture data, which FFmpeg plays to
    the end, followed by a padding box a few bytes short or by a line of
    text that happens to read as one. It was marked cut short, one of them
    by 1.3 GB, and got no thumbnail, proxy or transcript."""
    clip = tmp_path / "C0012.MP4"
    clip.write_bytes(whole[kind].read_bytes() + tail)

    fields = probe_media(clip, "video")
    assert fields["duration_s"] == pytest.approx(SECONDS, abs=0.1), "it plays"
    assert check_media(clip, "video", fields) is None


def test_an_export_cut_before_its_picture_data_is_still_cut_short(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """The index at the front, then padding that stops short, and no
    picture data at all. FFmpeg reads the streams from the index and reports
    the full length, so only the boxes say that nothing is there."""
    data = whole["faststart"].read_bytes()
    cut = tmp_path / "export.mp4"
    cut.write_bytes(
        data[: _boxes(data)[b"moov"][1]] + SHORT_TAILS["a free box cut after its header"]
    )

    fields = probe_media(cut, "video")
    assert fields.get("video_codec") == "h264", "the probe sees nothing wrong"
    assert check_media(cut, "video", fields) == (
        "cut short: it ends at least 8 bytes early; the copy stopped partway"
    )


def test_a_cut_inside_an_index_at_the_front_is_caught(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """The other layout of the same loss: an export that stopped while its
    index was still being copied."""
    data = whole["faststart"].read_bytes()
    index = _boxes(data)[b"moov"]
    cut = tmp_path / "export.mp4"
    cut.write_bytes(data[: index[0] + 200])

    assert _checked(cut) == (
        f"cut short: it ends at least {_kb(index[1] - index[0] - 200)} early; "
        "the copy stopped partway"
    )


def test_an_index_ffmpeg_found_is_believed(whole: dict[str, Path], tmp_path: Path) -> None:
    """FFmpeg finds an index in places this walk does not look. A file it
    read the streams of has one, whatever the walk saw."""
    data = whole["mp4"].read_bytes()
    clip = tmp_path / "recovered.mp4"
    clip.write_bytes(data[: _boxes(data)[b"moov"][0]])

    read_by_ffmpeg = {"duration_s": 4.0, "video_codec": "h264", "audio_codec": "aac"}
    assert check_media(clip, "video", read_by_ffmpeg) is None


def test_the_boxes_are_read_without_ffprobe(
    whole: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the boxes say needs no other program: a cut clip is a cut clip
    on a machine where ffprobe is missing and the probe came back empty."""
    monkeypatch.setattr(integrity.shutil, "which", lambda _name: None)
    data = whole["mp4"].read_bytes()
    cut = tmp_path / "MVI_5243.MP4"
    cut.write_bytes(data[: len(data) // 2])
    assert (check_media(cut, "video", {}) or "").startswith("cut short")

    cut.write_bytes(data[: _boxes(data)[b"moov"][0]])
    assert check_media(cut, "video", {}) == NO_INDEX_REASON


# --- nothing in it, or not what its name says ---------------------------------


@pytest.mark.parametrize("name", ["MVI_5243.MP4", "music.wav", "DJI_0027.JPG", "IMG_0001.CR3"])
def test_an_empty_file_is_zero_length(tmp_path: Path, name: str) -> None:
    """MVI_5243, as it arrived on Dec 10. The scanner catalogues an empty
    file as damaged before it gets this far; a file emptied between the scan
    and the stage is given the same words."""
    empty = tmp_path / name
    empty.write_bytes(b"")

    assert _checked(empty) == "zero length"


NOTE = b"This is not a film. It is a note somebody saved under the wrong name.\n" * 3


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("notes.mp4", "not a readable MP4 file: no picture or sound could be found in it"),
        ("notes.mkv", "not a readable MKV file: no picture or sound could be found in it"),
        ("notes.wav", "not a readable WAV file: no sound could be found in it"),
    ],
    ids=["mp4", "mkv", "wav"],
)
def test_a_text_file_under_a_media_name_is_not_readable(
    tmp_path: Path, name: str, says: str
) -> None:
    """Catalogued as a video with no length, and then every stage failed on
    it in turn, each with ffmpeg's own words."""
    note = tmp_path / name
    note.write_bytes(NOTE)

    assert _checked(note) == says


def test_a_copy_that_was_given_its_size_and_never_filled_is_not_readable(tmp_path: Path) -> None:
    """Some copies claim the whole size first and write into it. Stopped at
    once, that leaves a file of the right size with nothing but zeros in it."""
    blank = tmp_path / "MVI_5244.MP4"
    blank.write_bytes(bytes(64 * 1024))

    assert _checked(blank) == "not a readable MP4 file: no picture or sound could be found in it"


def test_a_copy_filled_only_partway_has_no_moov_atom(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """The same kind of copy, stopped later: the right size, the picture
    data in place, and zeros where the index should be."""
    data = whole["mp4"].read_bytes()
    index_at = _boxes(data)[b"moov"][0]
    partly = tmp_path / "MVI_5245.MP4"
    partly.write_bytes(data[:index_at] + bytes(len(data) - index_at))

    assert _checked(partly) == NO_INDEX_REASON


def test_a_file_under_the_wrong_name_is_not_damaged(whole: dict[str, Path], tmp_path: Path) -> None:
    """A Matroska file somebody renamed to .mp4 does not begin with a box,
    and FFmpeg reads it all the same, by what is in it. So does every later
    stage."""
    renamed = tmp_path / "capture.mp4"
    shutil.copyfile(whole["mkv"], renamed)
    assert _checked(renamed) is None

    picture = tmp_path / "frame.jpg"
    shutil.copyfile(whole["png"], picture)
    assert _checked(picture) is None


def test_a_file_that_cannot_be_read_is_not_called_damaged(tmp_path: Path) -> None:
    """Not there, or not a file: nothing is known about what is in it, and
    the stage that needs it says what it found. The check never raises. It
    says that it could not look, which is not the same as nothing wrong."""
    assert check_media(tmp_path / "gone.mp4", "video", {}) is NOT_CHECKED
    assert check_media(tmp_path / "gone.jpg", "image", {}) is NOT_CHECKED
    (tmp_path / "folder.mov").mkdir()
    assert check_media(tmp_path / "folder.mov", "video", {}) is NOT_CHECKED


# --- what ffprobe's silence does and does not mean ----------------------------


def _ffprobe_says(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    said: str = "",
    raises: Exception | None = None,
) -> None:
    """Stand in for ffprobe's second run: its exit code and what it printed
    (PATH is the file it was asked about), or the error starting it raised."""

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if raises is not None:
            raise raises
        stderr = said.replace("PATH", argv[-1]).encode()
        return subprocess.CompletedProcess(argv, returncode, b"", stderr)

    monkeypatch.setattr(integrity.subprocess, "run", run)


@pytest.mark.parametrize(
    ("returncode", "said"),
    [
        (1, "PATH: Input/output error"),
        (1, "PATH: Permission denied"),
        (1, "PATH: No such file or directory"),
        (1, "dyld: Library not loaded: libavdevice.60.dylib"),
        (-9, ""),
        (0, ""),
    ],
)
def test_a_probe_that_failed_for_another_reason_is_not_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, said: str
) -> None:
    """An empty probe has many causes: the share dropped, ffprobe was
    killed, or would not start after an update. On those mornings every
    file probes empty, and every file must not be marked damaged."""
    clip = tmp_path / "capture.mkv"
    clip.write_bytes(NOTE)
    _ffprobe_says(monkeypatch, returncode, said)

    # ffprobe ending well read the file after all. Any other ending is a
    # look that was not made.
    assert check_media(clip, "video", {}) is (None if returncode == 0 else NOT_CHECKED)


def test_a_probe_that_ran_out_of_time_is_not_damage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow share makes ffprobe give up after a minute, on a file that
    is whole. Slow again on the second look is still only slow."""
    clip = tmp_path / "capture.mkv"
    clip.write_bytes(NOTE)
    _ffprobe_says(monkeypatch, 1, raises=subprocess.TimeoutExpired("ffprobe", 60))

    assert check_media(clip, "video", {}) is NOT_CHECKED


def test_nothing_is_read_into_an_empty_probe_without_ffprobe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where ffprobe is not installed the probe is empty for every video
    and sound file. That says nothing about any of them."""
    monkeypatch.setattr(integrity.shutil, "which", lambda _name: None)
    for name in ("notes.mkv", "notes.wav", "notes.mp4"):
        note = tmp_path / name
        note.write_bytes(NOTE)
        assert check_media(note, media_type_for(name) or "", {}) is NOT_CHECKED


def test_ffprobe_is_not_asked_again_about_a_file_it_read(
    whole: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second look is for the file the probe could read nothing from.
    A whole file costs a few bytes read and no second program."""
    fields = probe_media(whole["mkv"], "video")
    asked: list[list[str]] = []

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(integrity.subprocess, "run", run)
    assert check_media(whole["mkv"], "video", fields) is None
    assert asked == []


# --- a length the file cannot hold --------------------------------------------


def test_uncompressed_sound_too_small_for_its_length_is_cut_short(
    whole: dict[str, Path], tmp_path: Path
) -> None:
    """An AIFF states its length at the front. Cut at 60% it still reads as
    four seconds of sound, and the last part of it is not there."""
    data = whole["aiff"].read_bytes()
    kept = len(data) * 6 // 10
    cut = tmp_path / "music.aiff"
    cut.write_bytes(data[:kept])

    needed = SECONDS * 44100 * 2  # one channel of 16-bit samples
    assert _checked(cut) == (
        f"cut short: it holds {_kb(kept)}, and {SECONDS} s of uncompressed sound "
        f"needs {_kb(needed)}"
    )


@pytest.fixture(scope="module")
def recordings(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Uncompressed sound in Matroska files that are whole and play to the
    end, written the ways that give a file a length other than its own
    track's: a long recording split into pieces, a clock that starts at an
    hour, a trim that keeps its old timestamps, a second and longer track."""
    out = tmp_path_factory.mktemp("recordings")
    pcm = ["-c:a", "pcm_s16le"]
    _ffmpeg(
        *["-f", "lavfi", "-i", "sine=frequency=440:duration=6"],
        *pcm,
        *["-f", "segment", "-segment_time", "2"],
        str(out / "rec_%02d.mkv"),
    )
    _ffmpeg(*SOUND, *pcm, "-output_ts_offset", "3600", str(out / "pcm_offset.mkv"))
    _ffmpeg(*SOUND, *pcm, str(out / "whole.mkv"))
    _ffmpeg(
        *["-ss", "2", "-i", str(out / "whole.mkv")],
        *["-c", "copy", "-copyts"],
        str(out / "trim_copyts.mkv"),
    )
    _ffmpeg(
        *["-f", "lavfi", "-i", "sine=frequency=440:duration=1"],
        *["-f", "lavfi", "-i", "sine=frequency=220:duration=20"],
        *["-map", "0:a", "-map", "1:a", "-c:a:0", "pcm_s16le", "-c:a:1", "aac"],
        str(out / "two_tracks.mkv"),
    )
    return {path.name: path for path in out.iterdir()}


@pytest.mark.parametrize(
    "name",
    ["rec_01.mkv", "rec_02.mkv", "pcm_offset.mkv", "trim_copyts.mkv", "two_tracks.mkv"],
)
def test_uncompressed_sound_in_matroska_is_not_judged_by_its_size(
    recordings: dict[str, Path], name: str
) -> None:
    """A three-minute recording split into one-minute files: every file
    after the first was marked cut short and got no waveform or transcript,
    though each plays to its end. A Matroska file's length runs to its last
    timestamp, over every track. It is not a count of one track's samples,
    so no size follows from it."""
    recording = recordings[name]
    fields = probe_media(recording, "video")
    assert (fields.get("video_codec"), fields["audio_codec"]) == (None, "pcm_s16le")
    needed = fields["duration_s"] * fields["sample_rate"] * fields["channels"] * 2
    assert recording.stat().st_size < needed * integrity.SOUND_FLOOR, "its length is not its own"

    assert check_media(recording, "video", fields) is None


@pytest.mark.parametrize("name", ["rec_00.mkv", "whole.mkv"])
def test_a_whole_matroska_recording_is_not_called_damaged(
    recordings: dict[str, Path], name: str
) -> None:
    assert _checked(recordings[name]) is None


def test_compressed_sound_is_not_judged_by_its_size(tmp_path: Path) -> None:
    """Only uncompressed sound has a size its length must reach. A quiet
    MP3, or a FLAC of silence, is as small as its encoder could make it."""
    quiet = tmp_path / "room tone.flac"
    quiet.write_bytes(b"fLaC" + bytes(2000))

    for codec in ("flac", "mp3", "aac", "vorbis", "pcm_bluray"):
        fields = {"duration_s": 3600.0, "audio_codec": codec, "sample_rate": 48000, "channels": 2}
        assert check_media(quiet, "audio", fields) is None


def test_sound_beside_a_picture_is_not_judged_by_its_size(tmp_path: Path) -> None:
    """A film's length is its picture's. Its sound may cover a few seconds
    of that, and the file is whole."""
    film = tmp_path / "timelapse.mxf"
    film.write_bytes(bytes(5000))
    fields = {
        "duration_s": 600.0,
        "video_codec": "mpeg2video",
        "audio_codec": "pcm_s16le",
        "sample_rate": 48000,
        "channels": 2,
    }

    assert check_media(film, "video", fields) is None


# --- photographs --------------------------------------------------------------


@pytest.mark.parametrize("content", [NOTE, bytes(20000)], ids=["text", "zeros"])
@pytest.mark.parametrize("name", ["DJI_0027.JPG", "frame.png", "scan.tif"])
def test_a_photograph_with_no_picture_in_it_is_not_readable(
    tmp_path: Path, name: str, content: bytes
) -> None:
    """Sat in Browse as a grey tile that said "No preview" for ever."""
    broken = tmp_path / name
    broken.write_bytes(content)

    kind = name.rsplit(".", 1)[1].upper()
    assert _checked(broken) == (
        f"not a readable {kind} file: it does not begin like a picture of any kind"
    )


@pytest.mark.parametrize("name", ["IMG_0001.CR3", "IMG_0002.DNG", "IMG_0003.HIF", "IMG_0004.heic"])
def test_a_raw_or_heif_photograph_is_never_judged(tmp_path: Path, name: str) -> None:
    """Pillow opens none of these here, and that is no fault of the file:
    347 HIF photographs were once invisible for exactly that reason."""
    photo = tmp_path / name
    photo.write_bytes(NOTE)

    assert _checked(photo) is None


@pytest.mark.parametrize(
    "start",
    [b"II*\x00", b"MM\x00*", b"\xff\xd8\xff\xe1", b"\x00\x00\x00\x18ftypheic"],
    ids=["a TIFF Pillow does not know", "the same, other byte order", "a JPEG", "a HEIC"],
)
def test_a_picture_pillow_cannot_open_is_not_damaged_for_that(tmp_path: Path, start: bytes) -> None:
    """A TIFF of a kind Pillow has no reader for, or an iPhone's HEIC saved
    as .jpg: other tools read them, and the thumbnail falls back to one."""
    odd = tmp_path / "scan.jpg"
    odd.write_bytes(start + bytes(600))

    assert _checked(odd) is None


# --- the metadata stage, and what happens to the file afterwards --------------


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'integrity.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "integrity-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
    get_settings.cache_clear()


async def _library(db: AsyncSession, root: Path) -> Library:
    root.mkdir(parents=True, exist_ok=True)
    (root / "something.jpg").write_bytes(b"x")  # an empty root reads as a share that is down
    library = Library(name="GELCO", root_path=str(root))
    db.add(library)
    await db.flush()
    return library


async def _asset(db: AsyncSession, library: Library, rel: str, **kwargs: Any) -> Asset:
    fields: dict[str, Any] = {
        "media_type": media_type_for(rel),
        "availability": "online",
        "processing_status": "pending",
        "first_indexed_at": OLD,
        **kwargs,
    }
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=Path(rel).name,
        extension=rel.rsplit(".", 1)[-1].lower(),
        size_bytes=1000,
        mtime=OLD,
        **fields,
    )
    db.add(asset)
    await db.commit()
    return asset


def _in_to_sort(library: Library, asset: Asset) -> Path:
    clip = Path(library.root_path) / asset.relative_path
    clip.parent.mkdir(parents=True, exist_ok=True)
    return clip


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """What the metadata stage hands to the stages after it."""
    queued: dict[str, list[str]] = {}
    for name in ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"):
        bucket = queued.setdefault(name, [])

        def record(asset_id: str, _bucket: list[str] = bucket, **_how: object) -> None:
            _bucket.append(asset_id)

        monkeypatch.setattr(getattr(task_module, name), "delay", record)
    return queued


async def test_a_cut_clip_is_marked_and_no_stage_is_given_it(
    db: AsyncSession, whole: dict[str, Path], tmp_path: Path, sent: dict[str, list[str]]
) -> None:
    """The clip whose copy stopped partway went on to be thumbnailed,
    proxied and transcribed: half an interview, reading as a whole one. Now
    it stops at the metadata stage with the reason on its row."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(db, library, "To Sort/MVI_5243.MP4")
    clip = _in_to_sort(library, asset)
    data = whole["faststart"].read_bytes()
    clip.write_bytes(data[: len(data) // 2])

    await task_module._extract(db, asset, library, clip)

    await db.refresh(asset)
    assert asset.processing_status == DAMAGED_STATUS
    assert asset.damaged is not None and asset.damaged.startswith("cut short: it ends at least")
    assert len(asset.damaged) < 200
    assert asset.duration_s == pytest.approx(SECONDS, abs=0.1), "what the file claims is kept"
    assert sent == {name: [] for name in sent}


async def test_a_fresh_copy_of_a_damaged_clip_goes_through(
    db: AsyncSession, whole: dict[str, Path], tmp_path: Path, sent: dict[str, list[str]]
) -> None:
    """The cure for a cut clip is to copy it again. The scanner sets the row
    back to pending when the file's size changes (test_scan.py); the stage
    then has to drop its earlier verdict and carry on as for any new file."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(db, library, "To Sort/MVI_5243.MP4")
    clip = _in_to_sort(library, asset)
    data = whole["mp4"].read_bytes()
    clip.write_bytes(data[: len(data) // 2])
    await task_module._extract(db, asset, library, clip)
    assert asset.processing_status == DAMAGED_STATUS
    assert sent == {name: [] for name in sent}

    clip.write_bytes(data)
    await task_module._extract(db, asset, library, clip)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (None, "ready")
    assert sent["generate_derivatives"] == [str(asset.id)]
    # A video with a proxy to make is read once: frames and the transcript
    # follow the proxy (test_single_read.py).
    assert sent["generate_proxy"] == [str(asset.id)]
    assert sent["sample_frames"] == []


async def test_a_second_look_that_could_not_be_made_keeps_the_mark(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """Reprocess on a damaged file looks at it again. When the share stalls
    at that moment and ffprobe gives up after its minute, nothing has been
    looked at. The mark was wiped all the same, and the file went down the
    whole pipeline as a good one."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(db, library, "To Sort/MVI_5242.MP4")
    _in_to_sort(library, asset).write_bytes(NOTE)
    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)
    await db.refresh(asset)
    marked = "not a readable MP4 file: no picture or sound could be found in it"
    assert (asset.damaged, asset.processing_status) == (marked, DAMAGED_STATUS)

    def stalled(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(argv, 60)

    monkeypatch.setattr(subprocess, "run", stalled)
    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (marked, DAMAGED_STATUS)
    assert sent == {name: [] for name in sent}
    assert [job[:2] for job in await _jobs(db, asset)] == [("extract_metadata", "succeeded")] * 2


async def test_a_damaged_file_is_not_queued_again_by_the_sweeps(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scanner's sweeps look every few minutes for files left without a
    turn, a thumbnail or a transcript. A damaged file has none of the three
    and never will, and must not be handed back to the queues each time.
    Beside it, a file in each state the sweeps do act on, to show they ran."""
    library = await _library(db, tmp_path / "GELCO")
    damaged = await _asset(
        db,
        library,
        "To Sort/MVI_5243.MP4",
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
        audio_codec="aac",
    )
    waiting = await _asset(db, library, "To Sort/MVI_5244.MP4")
    ready = await _asset(
        db, library, "To Sort/MVI_5245.MP4", processing_status="ready", audio_codec="aac"
    )
    queued: dict[str, list[str]] = {}
    stages = types.ModuleType("framefound.processing.tasks")
    for name in (
        "transcribe_asset",
        "generate_derivatives",
        "sample_frames",
        "embed_frames",
        "analyze_motion",
    ):
        setattr(stages, name, types.SimpleNamespace(delay=queued.setdefault(name, []).append))
    monkeypatch.setitem(sys.modules, "framefound.processing.tasks", stages)

    async def idle(_name: str) -> bool:
        return False

    monkeypatch.setattr(scanner, "_queue_busy", idle)
    again: list[str] = []

    await scanner._requeue_stuck_assets(db, lambda asset_id: again.append(str(asset_id)))
    await scanner._requeue_missing_transcripts(db)
    await scanner._requeue_missing_visuals(db)

    assert again == [str(waiting.id)]
    assert queued["transcribe_asset"] == [str(ready.id)]
    assert queued["generate_derivatives"] == [str(ready.id)]
    assert str(damaged.id) not in sum(queued.values(), again)


# --- a damaged file and the stages someone else queues ------------------------


async def _jobs(db: AsyncSession, asset: Asset) -> list[tuple[str, str, str | None]]:
    rows = await db.execute(
        select(Job.task_name, Job.status, Job.error)
        .where(Job.asset_id == asset.id)
        .order_by(Job.started_at, Job.task_name)
    )
    return [(name, status, error) for name, status, error in rows]


@pytest.mark.parametrize(
    "stage", ["generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"]
)
async def test_no_other_stage_works_on_a_damaged_file_whoever_queued_it(
    db: AsyncSession, whole: dict[str, Path], tmp_path: Path, stage: str
) -> None:
    """The metadata stage queues nothing for a damaged file, but it is not
    the only thing that queues: Reprocess, `ops shots --make-proxies`, the
    Looker, and a job that was already waiting when a bad copy replaced a
    good one. Each would have made a proxy or a transcript of half a file."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(
        db,
        library,
        "To Sort/MVI_5243.MP4",
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
    )
    clip = _in_to_sort(library, asset)
    clip.write_bytes(whole["mp4"].read_bytes()[:4000])
    worked: list[Path] = []

    async def work(_db: AsyncSession, _asset: Asset, _library: Library, path: Path) -> None:
        worked.append(path)

    await task_module._with_asset(stage, asset.id, work)

    assert worked == []
    assert await _jobs(db, asset) == [
        (stage, "skipped", f"Damaged file, not processed: {NO_INDEX_REASON}")
    ]
    await db.refresh(asset)
    assert (asset.processing_status, asset.damaged) == (DAMAGED_STATUS, NO_INDEX_REASON)
    assert asset.availability == "online", "damaged is not the same as missing"


async def test_a_damaged_file_is_still_hashed(
    db: AsyncSession, whole: dict[str, Path], tmp_path: Path
) -> None:
    """One stage besides the metadata stage does work on a damaged file:
    the hash the Duplicates page asks for, which reads bytes and makes
    nothing from them. It was skipped with the rest while the page said it
    was queued, so two copies of one cut clip could not be shown to be the
    same file. The proxy of that same clip is still refused."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(
        db,
        library,
        "To Sort/MVI_5243.MP4",
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
    )
    clip = _in_to_sort(library, asset)
    clip.write_bytes(whole["mp4"].read_bytes()[:4000])
    worked: list[Path] = []

    async def work(_db: AsyncSession, _asset: Asset, _library: Library, path: Path) -> None:
        worked.append(path)

    await task_module._with_asset("verify_content_hash", asset.id, task_module._verify_hash)
    await task_module._with_asset("generate_proxy", asset.id, work)

    await db.refresh(asset)
    assert asset.content_hash == full_hash(clip)
    assert worked == []
    assert sorted(await _jobs(db, asset)) == [
        ("generate_proxy", "skipped", f"Damaged file, not processed: {NO_INDEX_REASON}"),
        ("verify_content_hash", "succeeded", None),
    ]
    assert (asset.processing_status, asset.damaged) == (DAMAGED_STATUS, NO_INDEX_REASON)


async def test_the_metadata_stage_still_looks_at_a_damaged_file(
    db: AsyncSession, whole: dict[str, Path], tmp_path: Path, sent: dict[str, list[str]]
) -> None:
    """It is the stage that decides, so it is the one stage that runs: a
    good copy put in place of the damaged one clears the mark, and the
    stages after it are queued as for any new file."""
    library = await _library(db, tmp_path / "GELCO")
    asset = await _asset(
        db,
        library,
        "To Sort/MVI_5243.MP4",
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
    )
    _in_to_sort(library, asset).write_bytes(whole["mp4"].read_bytes())

    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (None, "ready")
    assert sent["generate_derivatives"] == [str(asset.id)]
    assert await _jobs(db, asset) == [("extract_metadata", "succeeded", None)]


async def test_reprocess_sends_a_damaged_file_back_to_the_metadata_stage_only(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """Reprocess queued thumbnails, a proxy and a transcript without a look
    at the file. For a damaged file the one useful thing is to look again;
    a whole file is reprocessed as it always was."""
    from framefound.api.v1 import assets as assets_api

    library = await _library(db, tmp_path / "GELCO")
    damaged = await _asset(
        db,
        library,
        "To Sort/MVI_5243.MP4",
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
        audio_codec="aac",
    )
    whole_clip = await _asset(
        db, library, "To Sort/MVI_5244.MP4", processing_status="ready", audio_codec="aac"
    )
    looked: list[str] = []
    monkeypatch.setattr(task_module.extract_metadata, "delay", looked.append)

    answer = await assets_api.reprocess_asset(damaged.id, db, None)  # type: ignore[arg-type]

    assert answer == {"status": "queued"}
    assert looked == [str(damaged.id)]
    assert sent == {name: [] for name in sent}

    await assets_api.reprocess_asset(whole_clip.id, db, None)  # type: ignore[arg-type]

    assert looked == [str(damaged.id)]
    assert sent["generate_derivatives"] == [str(whole_clip.id)]
    assert sent["generate_proxy"] == [str(whole_clip.id)]
    assert sent["transcribe_asset"] == [str(whole_clip.id)]
