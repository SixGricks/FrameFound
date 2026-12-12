"""High frame rates in the FCP7 writer, and out points held to the last real frame.

Premiere 2026 doubles the in and out of a clipitem that says `timebase 60`.
A selects file made only of 59.94 drone clips (the Drone Add-ons of
2026-12-10) was written as a timebase-60 sequence of timebase-60 clipitems,
came in at twice its length and was rewritten by hand. What imports at the
right length is what Premiere writes itself: the `<clip>` and `<clipitem>`
say 30 and count in 29.97 frames, and only the `<file>` says 60.

The files under tests/fixtures/fcp7/ are whole documents the writer makes:
one clip at each high rate, cut from 4 s to 14 s, with a marker 5 s in.
They are there to be imported into Premiere by hand once, so the test holds
the writer to them byte for byte. When the writer changes on purpose,
regenerate them and read the diff before committing:

    FRAMEFOUND_UPDATE_GOLDEN=1 pytest tests/test_fcp7_high_frame_rate.py

Each points at a stand-in clip in /Users/Shared/framefound-import-check/,
which FFmpeg makes (its picture carries a running time and frame number in
the top left corner, so the first frame of the cut can be read off):

    ffmpeg -f lavfi -i testsrc2=size=640x360:rate=60000/1001 \\
        -f lavfi -i sine=frequency=440:sample_rate=48000 -frames:v 1200 \\
        -shortest -pix_fmt yuv420p -ac 2 framefound-check-59.94fps.mp4

and the same with `rate=50 -frames:v 1000` for framefound-check-50fps.mp4
and `rate=48000/1001 -frames:v 960` for framefound-check-47.952fps.mp4.
Imported, each timeline holds one clip ten seconds long (`length` frames in
CASES below) whose first frame reads frame number 2 x `in_frame`.
"""

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pytest

from framefound.nle.fcp7 import (
    VARIABLE_RATE,
    Clip,
    Cut,
    Marker,
    build_bin,
    build_project,
    build_sequence,
    count_doubt,
    counted_frames,
    editing_fps,
    editing_rate,
    effective_rate,
    frames,
    picture_end_s,
    rate_for,
)

FIXTURES = Path(__file__).parent / "fixtures" / "fcp7"
CHECK_FOLDER = "/Users/Shared/framefound-import-check"


@dataclass(frozen=True)
class Case:
    """One stand-in clip, and what the writer must say about a 4-14 s cut of it."""

    fixture: str
    fps: float  # as the probe stores it
    frame_count: int
    duration_s: float
    in_file: tuple[str, str]  # what the <file> declares
    declared: tuple[str, str]  # what the <clip>, the <clipitem> and the sequence declare
    in_frame: int  # 4 s, in frames of the declared rate
    length: int  # 10 s
    marker: int  # 5 s

    def clip(self) -> Clip:
        name = f"framefound-check-{self.fps:g}fps.mp4"
        return Clip(
            name=name,
            path=f"{CHECK_FOLDER}/{name}",
            duration_s=self.duration_s,
            fps=self.fps,
            width=640,
            height=360,
            frame_count=self.frame_count,
            markers=[Marker(name="5 s in", seconds=5.0, comment="five seconds in")],
        )

    def cut(self, clip: Clip) -> Cut:
        return Cut(clip, 4.0, 14.0, note="five seconds in", marker_s=5.0, marker_name="5 s in")

    def project(self) -> str:
        label = f"Import check {self.fps:g} fps"
        clip = self.clip()
        return build_project(label, label, [clip], label, [self.cut(clip)])


CASES = [
    Case("59.94_in_29.97.xml", 59.94, 1200, 20.02, ("60", "TRUE"), ("30", "TRUE"), 119, 299, 149),
    Case("50_in_25.xml", 50.0, 1000, 20.0, ("50", "FALSE"), ("25", "FALSE"), 100, 250, 125),
    Case("47.952_in_23.976.xml", 47.952, 960, 20.02, ("48", "TRUE"), ("24", "TRUE"), 95, 239, 119),
]
BY_RATE = pytest.mark.parametrize(
    "case", CASES, ids=[c.fixture.removesuffix(".xml") for c in CASES]
)


def _parse(xml: str) -> ET.Element:
    return ET.fromstring(xml)  # noqa: S314 - our own output


def _rate(element: ET.Element | None) -> tuple[str, str]:
    assert element is not None
    return element.findtext("rate/timebase") or "", element.findtext("rate/ntsc") or ""


def _numbers(item: ET.Element, *keys: str) -> tuple[int, ...]:
    return tuple(int(item.findtext(key) or 0) for key in keys)


def _video(root: ET.Element) -> list[ET.Element]:
    return [i for i in root.iter("clipitem") if (i.get("id") or "").startswith("clipitem-v")]


# --- the rate a clip declares ---------------------------------------------------


@pytest.mark.parametrize(
    ("fps", "declared", "counted_at"),
    [
        (59.94, (30, True), 29.97),
        (50.0, (25, False), 25.0),
        (47.952, (24, True), 23.976),
        (60.0, (30, False), 30.0),
        (48.0, (24, False), 24.0),
        (119.88, (30, True), 29.97),
        (100.0, (25, False), 25.0),
        (120.0, (30, False), 30.0),
        (239.76, (30, True), 29.97),
        # Not high: declared as they are.
        (29.97, (30, True), 29.97),
        (30.0, (30, False), 30.0),
        (25.0, (25, False), 25.0),
        (24.0, (24, False), 24.0),
        (23.976, (24, True), 23.976),
    ],
)
def test_a_high_frame_rate_is_declared_at_the_rate_it_is_edited_at(
    fps: float, declared: tuple[int, bool], counted_at: float
) -> None:
    """Premiere doubles the in and out of a clipitem that declares timebase
    60, so a clip never declares a high frame rate: it is halved until it is
    one footage is edited at, and its frames are counted at that rate."""
    assert editing_rate(fps) == declared
    assert editing_fps(fps) == counted_at


def test_a_missing_rate_has_no_editing_rate_either() -> None:
    assert editing_fps(None) is None
    assert editing_rate(None) == (25, False)


# --- the brief's case: DJI_0059, 4 s to 14 s ------------------------------------


def _dji_0059() -> Clip:
    """A 59.94 drone clip as the catalogue holds one: the container counts
    1802 frames, one more than its duration times the rate comes to."""
    return Clip(
        name="DJI_0059.MP4",
        path="/Volumes/GELCO/To Sort/DJI_0059.MP4",
        duration_s=30.063366,
        fps=59.94,
        width=3840,
        height=2160,
        frame_count=1802,
        markers=[Marker(name="Crew seaming sod", seconds=5.0, comment="visual: crew at work")],
    )


def test_a_59_94_drone_clip_is_cut_at_29_97_with_only_its_file_at_60() -> None:
    """This was a timebase-60 sequence holding a timebase-60 clipitem with in
    239 and out 838, which Premiere imported twenty seconds long. The
    hand-fixed file that imports correctly has the sequence and the clipitem
    at 30 NTSC, in and out in 29.97 frames, and the file alone at 60 with
    its real frame count."""
    root = _parse(build_sequence("Drone Add-ons", [Cut(_dji_0059(), 4.0, 14.0)]))

    sequence = root.find("sequence")
    assert _rate(sequence) == ("30", "TRUE")
    assert _rate(root.find("sequence/media/video/format/samplecharacteristics")) == ("30", "TRUE")
    [item] = _video(root)
    assert _rate(item) == ("30", "TRUE")
    start, end, in_, out = _numbers(item, "start", "end", "in", "out")
    assert in_ == 119  # 4 s of 29.97, not the 239 of 59.94
    assert (start, end) == (0, 299)
    assert out - in_ == end - start
    assert item.findtext("duration") == "901"  # 1802 frames of 59.94 are 901 of 29.97
    assert _rate(item.find("file")) == ("60", "TRUE")
    assert item.findtext("file/duration") == "1802"  # counted, not the 1801 the duration gives

    audio = [i for i in root.iter("clipitem") if (i.get("id") or "").startswith("clipitem-a")]
    assert len(audio) == 2
    for track in audio:
        assert _rate(track) == ("30", "TRUE")
        assert _numbers(track, "start", "end", "in", "out") == (start, end, in_, out)


def test_the_selects_bin_declares_the_clip_the_way_the_sequence_does() -> None:
    """The selects hand-off is a bin and a sequence in one document. The
    bin's clip was at timebase 60 with its marker in 59.94 frames (299 for
    5 s), so the marker and the clip's length were doubled on import along
    with the cut."""
    clip = _dji_0059()
    cut = Cut(clip, 4.0, 14.0, note="visual: crew at work", marker_s=5.0)
    root = _parse(build_project("Drone Add-ons", "Drone Add-ons", [clip], "Drone Add-ons", [cut]))

    in_bin = root.find("project/children/bin/children/clip")
    assert _rate(in_bin) == ("30", "TRUE")
    assert in_bin is not None and in_bin.findtext("duration") == "901"
    assert in_bin.findtext("marker/in") == "149"  # 5 s of 29.97
    assert _rate(in_bin.find("file")) == ("60", "TRUE")
    assert in_bin.findtext("file/duration") == "1802"
    assert in_bin.findtext("file/media/video/duration") == "1802"

    [item] = _video(root)
    assert _rate(item) == ("30", "TRUE")
    assert _numbers(item, "start", "end", "in", "out") == (0, 299, 119, 418)
    assert item.findtext("marker/in") == "149"  # the same frame as in the bin
    # The sequence refers to the bin's file and does not define it again.
    referred = item.find("file")
    assert referred is not None and referred.get("id") == "file-1" and len(referred) == 0
    assert len(root.findall(".//file/pathurl")) == 1


# --- the same at every high rate, and the files to import by hand ------------------


@BY_RATE
def test_a_sequence_of_one_high_frame_rate_clip_runs_at_its_editing_rate(case: Case) -> None:
    """Left to the first clip, the timeline took the clip's own rate: 59.94
    gave a timebase-60 sequence, 50 a timebase-50 one, and 47.952 (which the
    rate table did not know) a timebase-48 one that was not even NTSC."""
    clip = case.clip()
    root = _parse(build_sequence("Check", [case.cut(clip)]))

    assert _rate(root.find("sequence")) == case.declared
    [item] = _video(root)
    assert _rate(item) == case.declared
    start, end, in_, out = _numbers(item, "start", "end", "in", "out")
    assert (in_, end - start, out - in_) == (case.in_frame, case.length, case.length)
    assert item.findtext("marker/in") == str(case.marker)
    assert _rate(item.find("file")) == case.in_file
    assert item.findtext("file/duration") == str(case.frame_count)
    for track in root.iter("clipitem"):
        assert _rate(track) == case.declared
        assert _numbers(track, "start", "end", "in", "out") == (start, end, in_, out)


@BY_RATE
def test_a_bin_clip_and_its_marker_count_in_the_declared_rate(case: Case) -> None:
    """Through the selects hand-off, and in a bin with no sequence (the web
    and panel export): the clip declares the editing rate, the marker is in
    its frames, and the file inside keeps its own rate and frame count."""
    documents = {
        "project": (_parse(case.project()), "project/children/bin/children/clip"),
        "bin": (_parse(build_bin("Check", [case.clip()])), "bin/children/clip"),
    }
    for where, (root, path) in documents.items():
        clip = root.find(path)
        assert clip is not None, where
        assert _rate(clip) == case.declared, where
        assert clip.findtext("duration") == str(case.frame_count // 2), where
        assert clip.findtext("marker/in") == str(case.marker), where
        assert _rate(clip.find("file")) == case.in_file, where
        assert clip.findtext("file/duration") == str(case.frame_count), where


@BY_RATE
def test_the_file_to_import_by_hand_is_what_the_writer_makes(case: Case) -> None:
    """The fixture is the document someone imports into Premiere to see the
    clip arrive ten seconds long; it is only worth that check while the
    writer still makes exactly it."""
    xml = case.project()
    path = FIXTURES / case.fixture
    if os.environ.get("FRAMEFOUND_UPDATE_GOLDEN"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(xml, encoding="utf-8", newline="\n")
    assert path.exists(), f"{path.name} missing: run with FRAMEFOUND_UPDATE_GOLDEN=1 and read it"
    assert xml == path.read_text(encoding="utf-8")
    # And the document says what the table above says it does.
    root = _parse(xml)
    assert _rate(root.find("project/children/sequence")) == case.declared
    [item] = _video(root)
    assert _numbers(item, "start", "end", "in", "out") == (
        0,
        case.length,
        case.in_frame,
        case.in_frame + case.length,
    )


# --- mixed rates ----------------------------------------------------------------


def _interview() -> Clip:
    return Clip(name="MVI_5249.MP4", path="/media/MVI_5249.MP4", duration_s=600, fps=29.97)


def _film() -> Clip:
    return Clip(name="A7S_0012.MP4", path="/media/A7S_0012.MP4", duration_s=60, fps=23.976)


def test_every_clipitem_of_a_mixed_sequence_declares_an_editing_rate() -> None:
    """A 29.97 interview, a 59.94 drone clip and a 23.976 clip on one
    timeline. The drone clipitem said timebase 60 and took twice the source
    its ten seconds of timeline needed; now it counts in the sequence's own
    frames, and the 23.976 clip still converts by the real rates."""
    cuts = [
        Cut(_interview(), 5.0, 9.0),
        Cut(_dji_0059(), 4.0, 14.0),
        Cut(_film(), 7.3, 9.1),
        Cut(_interview(), 20.0, 23.5),
    ]
    root = _parse(build_sequence("Mixed", cuts))

    assert _rate(root.find("sequence")) == ("30", "TRUE")
    declared = {"MVI_5249.MP4": ("30", "TRUE"), "DJI_0059.MP4": ("30", "TRUE")}
    for item in root.iter("clipitem"):
        name = item.findtext("name") or ""
        assert int(_rate(item)[0]) < 48, name
        start, end, in_, out = _numbers(item, "start", "end", "in", "out")
        if name in declared:
            assert _rate(item) == declared[name]
            assert out - in_ == end - start, item.get("id")
        else:
            assert _rate(item) == ("24", "TRUE")
            assert in_ == frames(7.3, 23.976)
            assert out - in_ == round(
                (end - start) * effective_rate(23.976) / effective_rate(29.97)
            )
    files = {f.findtext("name"): _rate(f) for f in root.iter("file") if f.find("rate") is not None}
    assert files == {
        "MVI_5249.MP4": ("30", "TRUE"),
        "DJI_0059.MP4": ("60", "TRUE"),
        "A7S_0012.MP4": ("24", "TRUE"),
    }
    video = _video(root)
    for before, after in zip(video, video[1:], strict=False):
        assert _numbers(after, "start") == _numbers(before, "end"), "cuts butt up"


def test_a_drone_opener_does_not_set_a_high_frame_rate_timeline() -> None:
    """The timeline takes its rate from the first video piece, so one 59.94
    opener made the whole interview cut a timebase-60 sequence."""
    root = _parse(build_sequence("Opener", [Cut(_dji_0059(), 0.0, 3.0), Cut(_interview(), 5, 25)]))
    assert _rate(root.find("sequence")) == ("30", "TRUE")
    for item in root.iter("clipitem"):
        start, end, in_, out = _numbers(item, "start", "end", "in", "out")
        assert _rate(item) == ("30", "TRUE")
        assert out - in_ == end - start


def test_a_sequence_rate_asked_for_by_name_is_used_as_given() -> None:
    """Only a derived rate is brought down to an editing rate. A caller who
    asks for a 59.94 timeline gets one; its clipitems still never declare
    60, and count their source in 29.97 frames against a timeline in 59.94."""
    root = _parse(build_sequence("Slow motion", [Cut(_dji_0059(), 4.0, 14.0)], fps=59.94))
    assert _rate(root.find("sequence")) == ("60", "TRUE")
    [item] = _video(root)
    assert _rate(item) == ("30", "TRUE")
    start, end, in_, out = _numbers(item, "start", "end", "in", "out")
    assert (start, end, in_) == (0, 599, 119)
    assert abs((out - in_) * 2 - (end - start)) <= 1


# --- the last real frame ----------------------------------------------------------


def _dji_0027(frame_count: int | None = 5746) -> Clip:
    """The brief's clip: ffprobe counts 5746 frames; its duration (to the
    microsecond, as ffprobe prints it) times 59.94 comes to 5745.99998."""
    return Clip(
        name="DJI_0027.MP4",
        path="/media/DJI_0027.MP4",
        duration_s=95.862433,
        fps=59.94,
        frame_count=frame_count,
    )


def test_a_file_declares_the_frames_its_container_counted() -> None:
    """Duration times rate, floored, was the file's length: 5745 for a clip
    of 5746 frames, on about half of a drone's clips."""
    assert frames(95.862433, 59.94) == 5745
    for clip, in_file, in_clip in (
        (_dji_0027(None), "5745", "2872"),
        (_dji_0027(), "5746", "2873"),
    ):
        root = _parse(build_bin("Bin", [clip]))
        assert root.findtext("bin/children/clip/file/duration") == in_file
        assert root.findtext("bin/children/clip/duration") == in_clip


def test_a_cut_to_the_clips_end_reaches_its_last_real_frame_and_no_further() -> None:
    """With the length taken from the duration, a cut run to the end of
    DJI_0027 stopped a frame short of its last one (out 2872 of 2873 at
    29.97), and nothing said where the picture really ended. With the
    frames counted, the cut ends on the last real frame however the cut is
    asked for: to the duration, or past it."""
    [short] = _video(_parse(build_sequence("T", [Cut(_dji_0027(None), 90.0, 95.862433)])))
    assert _numbers(short, "in", "out") == (2697, 2872)

    for out_s in (95.862433, 95.9, 120.0):
        [item] = _video(_parse(build_sequence("T", [Cut(_dji_0027(), 90.0, out_s)])))
        start, end, in_, out = _numbers(item, "start", "end", "in", "out")
        assert (in_, out) == (2697, 2873), out_s
        assert out - in_ == end - start
    # A cut that stops before the end is not pulled to it.
    [item] = _video(_parse(build_sequence("T", [Cut(_dji_0027(), 90.0, 95.0)])))
    assert _numbers(item, "in", "out") == (2697, 2697 + frames(5.0, 29.97))


def test_a_cut_is_clamped_to_the_picture_when_the_audio_runs_on() -> None:
    """A Quick 30 export: 900 frames of 29.97 (30.03 s of picture) in a
    container whose duration covers audio that ends later. Cuts made to the
    container's end ran one to three frames past the last picture, which
    imports as offline frames."""
    for duration_s, was in ((30.03, 900), (30.08, 901), (30.1, 902)):
        assert frames(duration_s, 29.97) == was
        quick = Clip(
            name="Quick 30.mp4",
            path="/media/Quick 30.mp4",
            duration_s=duration_s,
            fps=29.97,
            frame_count=900,
        )
        root = _parse(build_sequence("T", [Cut(quick, 25.0, 30.1), Cut(_interview(), 5.0, 9.0)]))
        first, second = _video(root)
        assert _numbers(first, "start", "end", "in", "out") == (0, 151, 749, 900), duration_s
        assert first.findtext("file/duration") == "900"
        assert first.findtext("duration") == "900"
        # The frames the clamp took off are not handed to the next cut.
        start, end, in_, out = _numbers(second, "start", "end", "in", "out")
        assert start == 151 and out - in_ == end - start
        assert end - start in (119, 120)  # 4 s of 29.97


def test_an_odd_frame_at_a_high_rate_is_left_off_not_pointed_past() -> None:
    """5745 frames of 59.94 are 2872 and a half of 29.97. The half is not a
    frame the clipitem can name, and an out of 2873 would point past it."""
    odd = _dji_0027(5745)
    root = _parse(build_sequence("T", [Cut(odd, 90.0, 95.862433)]))
    [item] = _video(root)
    assert _numbers(item, "in", "out") == (2697, 2872)
    assert item.findtext("duration") == "2872"
    assert item.findtext("file/duration") == "5745"


def test_a_counted_clip_at_another_rate_is_clamped_in_its_own_frames() -> None:
    """A 23.976 clip on a 29.97 timeline: its out point stops at its counted
    frames, and the timeline gives up what that trimmed."""
    film = Clip(
        name="A7S_0012.MP4",
        path="/media/A7S_0012.MP4",
        duration_s=10.1,  # with its audio; the picture is 10.01 s
        fps=23.976,
        frame_count=240,
    )
    assert frames(10.1, 23.976) == 242  # where the duration let a cut reach
    root = _parse(build_sequence("T", [Cut(_interview(), 5.0, 9.0), Cut(film, 8.0, 10.1)]))
    second = _video(root)[1]
    start, end, in_, out = _numbers(second, "start", "end", "in", "out")
    assert out == 240 and in_ == frames(8.0, 23.976)
    assert end - start == round((out - in_) * effective_rate(29.97) / effective_rate(23.976))
    assert root.findtext("sequence/duration") == str(end)


def test_a_count_far_from_the_duration_is_not_what_cuts_are_held_to() -> None:
    """A phone's variable-rate clip, or a fragmented file whose table lists
    only its first part, can carry a count that is not its length at the
    declared rate. Holding cuts to that would drop footage that is there,
    so such a file is cut by its duration, as every file was before."""
    assert counted_frames(450, 600.0, 29.97) is None
    assert counted_frames(5746, 95.862433, 59.94) == 5746
    assert counted_frames(900, 30.1, 29.97) == 900
    assert counted_frames(900, None, 29.97) == 900  # nothing to contradict it
    assert counted_frames(900, 30.03, None) is None  # no rate to read it at
    assert counted_frames(None, 30.03, 29.97) is None and counted_frames(0, 30.03, 29.97) is None

    phone = Clip(
        name="IMG_0412.MOV", path="/media/IMG_0412.MOV", duration_s=600, fps=29.97, frame_count=450
    )
    [item] = _video(_parse(build_sequence("T", [Cut(phone, 100.0, 110.0)])))
    assert _numbers(item, "in", "out") == (frames(100.0, 29.97), frames(100.0, 29.97) + 299)
    assert item.findtext("file/duration") == str(frames(600, 29.97))
    assert picture_end_s(phone) == 600


def test_where_the_picture_ends_in_seconds() -> None:
    """An out point in seconds is held to this before any frame is counted,
    so the cut history records the picture that was used and no more."""
    quick = Clip(name="q.mp4", path="/media/q.mp4", duration_s=30.1, fps=29.97, frame_count=900)
    assert picture_end_s(quick) == pytest.approx(30.03)
    assert picture_end_s(_dji_0027()) == pytest.approx(95.8624333)
    assert picture_end_s(_dji_0027(None)) == 95.862433
    assert picture_end_s(Clip(name="barn.jpg", path="/media/barn.jpg")) is None


# --- which counts are believed (review of 2026-12) ----------------------------------
#
# A count was believed whenever it sat within a second of duration times the
# declared rate. That let through a count taken at another rate than the one
# declared (a phone's variable-rate clip) and a count of more frames than
# are shown (a file trimmed without re-encoding), and it threw away a right
# count whose sound ran more than a second past the picture.


def _clip(name: str, duration_s: float, fps: float, frame_count: int) -> Clip:
    return Clip(
        name=name, path=f"/media/{name}", duration_s=duration_s, fps=fps, frame_count=frame_count
    )


def test_a_count_taken_at_another_rate_than_the_declared_one_is_not_believed() -> None:
    """A phone clip that dropped frames: 60 s, 1770 frames, 29.516 a second
    on average. The writer declares it at 30 and counts seconds at 30, so
    1770 frames read as 59.0 s: a cut from 55 s to the end stopped a second
    early, and a cut from 59.2 s was refused although that picture is there.
    The other way, 1812 frames of a 30.2 clip put the end 0.4 s past the
    media. The count is believed only when reading it at the file's own
    rate and at the declared one ends within a frame of the same place."""
    assert counted_frames(1770, 60.0, 29.516) is None
    assert counted_frames(1812, 60.0, 30.2) is None
    assert counted_frames(8994, 300.0, 29.98) is None  # five ordinary phone minutes
    assert counted_frames(44963, 1500.0, 29.975) is None  # 25 minutes, 7.5 frames out
    # What the count is there for is untouched, however long the clip.
    assert counted_frames(5746, 95.862433, 59.94) == 5746
    assert counted_frames(107892, 3600.0, 29.97) == 107892
    assert counted_frames(86314, 3600.0, 23.976) == 86314
    assert counted_frames(90000, 3600.0, 25.0) == 90000
    # A stored 29.97 is 30000/1001 rounded to three decimals, not another
    # rate: twelve hours of it are a frame and a third apart, and are not a
    # variable-rate clip.
    assert count_doubt(1_294_705, 43_200.0, 29.97) is None
    assert counted_frames(1_294_705, 43_200.0, 29.97) == 1_294_705
    assert counted_frames(2_589_410, 43_200.0, 59.94) == 2_589_410
    assert count_doubt(1_294_747, 43_200.0, 29.971) == VARIABLE_RATE

    phone = _clip("IMG_0412.MOV", 60.0, 29.516, 1770)
    assert picture_end_s(phone) == 60.0
    [item] = _video(_parse(build_sequence("T", [Cut(phone, 55.0, 60.0)])))
    assert _numbers(item, "in", "out") == (1650, 1800)  # was out 1770
    assert item.findtext("file/duration") == "1800"

    fast = _clip("IMG_0413.MOV", 60.0, 30.2, 1812)
    assert picture_end_s(fast) == 60.0
    [item] = _video(_parse(build_sequence("T", [Cut(fast, 55.0, 60.4)])))
    assert _numbers(item, "out") == (1800,)  # was 1812: 0.4 s past the end of the media


def test_a_count_of_more_frames_than_the_file_is_long_is_not_believed() -> None:
    """A 29.97 clip trimmed without re-encoding keeps the frames back to the
    keyframe before the cut: 615 in its table, 600 shown, 20.03 s. A cut
    from 15 s to the end was written with out 615 and a file of 615 frames,
    fifteen past the last picture there is."""
    assert counted_frames(615, 20.03, 29.97) is None
    assert counted_frames(602, 20.03, 29.97) is None  # 20.03 s is 600.3 frames
    assert counted_frames(601, 20.03, 29.97) == 601  # rounding, and no more

    trimmed = _clip("trimmed.mp4", 20.03, 29.97, 615)
    assert picture_end_s(trimmed) == 20.03
    [item] = _video(_parse(build_sequence("T", [Cut(trimmed, 15.0, 20.521)])))
    assert _numbers(item, "in", "out") == (449, 600)
    assert item.findtext("file/duration") == "600"
    assert item.findtext("duration") == "600"


def test_sound_that_runs_far_past_the_picture_does_not_lose_the_count() -> None:
    """900 frames of picture (30.03 s) under 31.5 s of music. The count was
    thrown away for being more than a second from the container's length,
    and a cut to the end was written with out 943 and a file of 944 frames:
    43 past the last picture, the very thing the count is kept to stop."""
    assert counted_frames(900, 31.5, 29.97) == 900
    assert counted_frames(900, 45.0, 29.97) == 900

    export = _clip("Quick 30 with music.mp4", 31.5, 29.97, 900)
    assert picture_end_s(export) == pytest.approx(30.03)
    for out_s in (31.5, 30.03, 40.0):
        [item] = _video(_parse(build_sequence("T", [Cut(export, 25.0, out_s)])))
        start, end, in_, out = _numbers(item, "start", "end", "in", "out")
        assert (in_, out) == (749, 900), out_s
        assert out - in_ == end - start
        assert item.findtext("file/duration") == "900"
        assert item.findtext("duration") == "900"


def test_a_count_of_a_small_part_of_the_file_is_still_not_believed() -> None:
    """A fragmented file's table lists its first fragment: 30 frames of a
    600-frame, 20 s file. The probe no longer stores such a count, and the
    writer does not lean on that: a count under half of what the duration
    implies is not a picture with sound running on."""
    assert counted_frames(30, 20.021354, 29.968) is None
    assert counted_frames(299, 20.0, 29.97) is None  # 20 s is 599.4 frames
    assert counted_frames(300, 20.0, 29.97) == 300

    fragmented = _clip("screen.mp4", 20.021354, 29.968, 30)
    assert picture_end_s(fragmented) == 20.021354
    [item] = _video(_parse(build_sequence("T", [Cut(fragmented, 10.0, 20.0)])))
    assert _numbers(item, "in", "out") == (299, 598)  # by its duration, not held to frame 30


# --- rates that are an average, not a rate ------------------------------------------


@pytest.mark.parametrize(
    ("fps", "in_file", "declared"),
    [
        (59.4, ("59", "FALSE"), ("30", "FALSE")),
        (58.7, ("59", "FALSE"), ("29", "FALSE")),
        (60.6, ("61", "FALSE"), ("30", "FALSE")),
        (49.3, ("49", "FALSE"), ("25", "FALSE")),
        (75.0, ("75", "FALSE"), ("38", "FALSE")),
        (59.95, ("60", "FALSE"), ("30", "FALSE")),
        (59.925, ("60", "FALSE"), ("30", "FALSE")),
        (47.94, ("48", "FALSE"), ("24", "FALSE")),
    ],
)
def test_an_averaged_high_rate_is_never_declared_on_a_clip(
    fps: float, in_file: tuple[str, str], declared: tuple[str, str]
) -> None:
    """The probe stores a variable-rate phone clip's average: 59.4, say.
    Its timebase rounds to 59, which is odd, and the rule halved only an
    even timebase, so the sequence, the clip and the clipitem all said 59:
    a high frame rate on a clip, which Premiere reads at double length."""
    clip = Clip(name="IMG_0500.MOV", path="/media/IMG_0500.MOV", duration_s=20.0, fps=fps)
    root = _parse(build_sequence("T", [Cut(clip, 4.0, 14.0)]))
    assert _rate(root.find("sequence")) == declared
    [item] = _video(root)
    assert _rate(item) == declared
    assert _rate(item.find("file")) == in_file
    in_bin = _parse(build_bin("B", [clip])).find("bin/children/clip")
    assert _rate(in_bin) == declared
    assert in_bin is not None and _rate(in_bin.find("file")) == in_file
    assert editing_rate(fps) == rate_for(editing_fps(fps)) == (int(declared[0]), False)


def test_the_editing_rate_has_one_definition_at_every_rate_a_probe_can_store() -> None:
    """The probe stores a rate to three decimals. For 544 of them the rate
    `editing_rate` named was not the one the writer wrote (59.95: 30 and not
    NTSC by one, 30 NTSC by the other, beside a file at 60 and not NTSC).
    Now there is one definition; no clip declares a high frame rate; a clip
    is NTSC only when its file is, so its frames are its file's frames
    halved; and a rate that is not high comes back as it was given."""
    for thousandths in range(1_000, 300_001):
        fps = thousandths / 1000
        timebase, ntsc = editing_rate(fps)
        assert (timebase, ntsc) == rate_for(editing_fps(fps)), fps
        assert timebase < 48, fps
        assert ntsc == rate_for(fps)[1], fps
        if rate_for(fps)[0] < 48:
            assert editing_fps(fps) == fps, fps
