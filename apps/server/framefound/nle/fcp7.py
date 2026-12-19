"""FCP7 XML export: get search results into an editor (M9, ADR-0019).

The catalogue can find the shot in three milliseconds and then the editor
alt-tabs to Premiere and hunts for the file by hand. This closes that gap
without an Adobe SDK, code signing, or a panel — Premiere Pro and DaVinci
Resolve both import FCP7 XML, so one exporter serves the NLEs the target users
actually run. Final Cut Pro (10.x/11) is *not* one of them: it reads only
FCPXML, and an FCP7 file needs a converter such as 7toX first. Only the long
discontinued Final Cut Pro 7 opened this format natively.

Three things about this format are worth stating because they are where
implementations go wrong:

**Timing is in frames, not seconds.** Every duration and marker position is an
integer frame count against a declared timebase. A marker placed from a
floating-point second lands on the wrong frame roughly half the time, and on
long-form auction footage a half-second error is a different word.

**NTSC rates are not what they say.** 29.97 fps is 30 frames in 1001/1000
seconds, and 23.976 is 24 in the same ratio. The format expresses this as an
integer `timebase` plus an `ntsc` flag, so 29.97 is `timebase 30, ntsc TRUE`.
Writing `timebase 29` produces a file that imports and then drifts.

**A high frame rate is declared at the rate it is edited at.** A drone's
59.94 fps file is cut on a 29.97 timeline. Premiere doubles the in and out of
a `<clipitem>` that says `timebase 60`, so a ten-second select arrives twenty
seconds long. What imports at the right length is what Premiere writes
itself: the `<clip>` and `<clipitem>` say 30, with in, out, duration and
markers counted in 29.97 frames, and only the `<file>` says 60, with the
number of frames the file really holds (`editing_rate`).

File paths become `file://` URLs. They are the paths *this server* sees, which
are not the paths the editor's workstation sees — a path mapping belongs here
eventually, and until then the export is honest about what it wrote.
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import PurePosixPath
from urllib.parse import quote

# NTSC-family rates, mapped to the (timebase, ntsc) pair the format wants.
# The key is what a probe reports; the value is what the XML must say.
NTSC_RATES = {
    23.976: (24, True),
    23.98: (24, True),
    29.97: (30, True),
    47.952: (48, True),
    59.94: (60, True),
    119.88: (120, True),
    239.76: (240, True),
}
DEFAULT_TIMEBASE = 25
# A rate from here up is a high frame rate: footage shot to be cut at half
# of it (59.94 on a 29.97 timeline) or slowed down on one. It is the lowest
# rate whose timebase rounds to 48.
HIGH_FRAME_RATE = 47.5

# When a container's count of frames is taken as the picture's length
# (`count_doubt`). Each limit is in frames.
#
# The count read at the file's own rate and at the rate declared for it
# must end within this of the same place.
COUNT_RATE_SLACK = 1.0
# The count may pass what the duration implies by this much (rounding in
# the duration and the rate), and no more: the duration covers every
# stream, so the picture cannot outlast it.
COUNT_OVER_SLACK = 1.5
# The picture can end before the file does, when its sound runs on. But a
# count under this share of what the duration implies is a table that
# lists part of the file, not a short picture.
COUNT_LEAST_SHARE = 0.5

# Why a count is not believed, in words a report can print.
NO_RATE = "no frame rate on record"
VARIABLE_RATE = "variable frame rate"
PAST_THE_END = "more frames than its duration holds"
PART_OF_THE_FILE = "under half the frames its duration holds"


@dataclass
class Marker:
    """A point of interest — a transcript hit, or a detected scene change."""

    name: str
    seconds: float
    comment: str = ""


@dataclass
class Clip:
    name: str
    path: str
    duration_s: float | None = None
    fps: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool = True
    markers: list[Marker] = field(default_factory=list)
    # The container's own count of video frames (Asset.frame_count), where it
    # gave one. Duration times rate lands a frame short about half the time,
    # and the duration covers the audio, which can outlast the picture.
    frame_count: int | None = None


def rate_for(fps: float | None) -> tuple[int, bool]:
    """(timebase, ntsc) for a probed frame rate.

    Rounding is deliberate: probes report 29.969999... and a dictionary lookup
    on the raw float would miss.
    """
    if not fps or fps <= 0:
        return DEFAULT_TIMEBASE, False
    rounded = round(fps, 3)
    for rate, mapping in NTSC_RATES.items():
        if abs(rounded - rate) < 0.01:
            return mapping
    return max(1, round(fps)), False


def frames(seconds: float | None, fps: float | None) -> int:
    """The frame index containing an instant, at the real rate.

    Two decisions worth being explicit about.

    **The real rate, not the declared timebase.** 29.97 material declares
    `timebase 30`, but a wall-clock second contains 29.97 frames. Converting
    against 30 is the classic NTSC drift bug — a frame gained every ten
    seconds, which on a half-hour auction is nearly two seconds out.

    **Floor, not round.** A marker at t belongs on the frame that is on screen
    at t, which is the one below it. `round()` also half-rounds to even in
    Python, so it turns 299.7 into 300 but 12.5 into 12 — inconsistent in a way
    that is invisible until someone checks two values by hand. Truncating is
    unambiguous and is what timecode conventionally means. A duration may end up
    at most one frame short, which for a bin's clip length is inconsequential.
    """
    if not seconds or seconds <= 0:
        return 0
    return max(0, int(seconds * effective_rate(fps)))


def effective_rate(fps: float | None) -> float:
    """Frames per wall-clock second for a probed rate: 29.97 is 30*1000/1001."""
    timebase, ntsc = rate_for(fps)
    return timebase * 1000.0 / 1001.0 if ntsc else float(timebase)


def editing_rate(fps: float | None) -> tuple[int, bool]:
    """(timebase, ntsc) that a `<clip>` or `<clipitem>` declares for a file
    shot at `fps`: the file's rate, halved until it is one footage is edited
    at. 59.94 is (30, TRUE), 50 is (25, FALSE), 47.952 is (24, TRUE) and
    119.88 is (30, TRUE); 29.97 and below are themselves.

    Premiere's FCP7 import doubles the in and out of a clipitem that says
    `timebase 60`: a selects file of 59.94 drone clips came in at twice its
    length and had to be rewritten by hand. Premiere's own exports say 30
    on the clipitem and 60 only on the `<file>`, and that imports correctly.

    This is `rate_for(editing_fps(fps))` and nothing else, so the rate named
    here is the rate the writer writes and the rate a cut's majority is
    counted in (`roughcut.majority_rate`).
    """
    return rate_for(editing_fps(fps))


def editing_fps(fps: float | None) -> float | None:
    """The rate a file shot at `fps` is edited at, to count frames with:
    59.94 gives 29.97. A rate that is not high comes back as it was given,
    and so does a missing one.

    The rate itself is halved, not its rounded timebase. A phone's
    variable-rate clip is stored at its average, 59.4 say; that rounds to a
    timebase of 59, and a rule that halved only an even timebase left it a
    high frame rate on the clip.
    """
    if not fps or fps <= 0:
        return fps
    # Halving is exact, so 59.94 gives the very 29.97 a probe reports for a
    # 29.97 file.
    halved = fps
    while halved >= HIGH_FRAME_RATE:
        halved /= 2
    timebase, ntsc = rate_for(halved)
    if ntsc and not rate_for(fps)[1]:
        # An average such as 59.95 is outside the NTSC window at 60 and,
        # halved, inside the one at 30. Its file is declared 60 and not
        # NTSC; the clip follows its file, so its frames stay exactly the
        # file's frames halved.
        return float(timebase)
    return halved


def _exact_rate(fps: float | None) -> Fraction:
    """`effective_rate` as a fraction, for converting a frame count from one
    rate to another without a float deciding which side of a frame it is."""
    timebase, ntsc = rate_for(fps)
    return Fraction(timebase * 1000, 1001) if ntsc else Fraction(timebase)


def count_doubt(frame_count: int, duration_s: float | None, fps: float | None) -> str | None:
    """Why a container's count of video frames cannot be taken as the
    picture's length at `fps`, in a few words; None when it can.

    The probe keeps a count only where it agrees with the video stream's
    own length (processing/probe.py), so what is left to decide here is
    whether it can be used the way the writer uses it.

    **Read at the declared rate.** The writer turns seconds into frames at
    the nominal rate it declares: 30 for a phone clip that averaged 29.516.
    That clip's 1770 frames last 60 s, and read at 30 they end at 59 s, so
    a cut to the end stopped a second early. A count is used only when
    reading it at the file's own rate and at the declared one ends within
    a frame of the same place.

    **Not past the end.** A file trimmed without re-encoding lists the
    frames before its cut as well (615 listed, 600 shown).

    **Not a small part of the file.** A fragmented file lists its first
    fragment (30 of 600). A count below the duration is otherwise believed:
    that is a picture whose sound runs on, which is what the count is here
    to catch, however long the sound.
    """
    if not fps or fps <= 0:
        return NO_RATE
    rate = effective_rate(fps)
    # A rate is stored to three decimals: 29.97 for 30000/1001. That rounding
    # is not another rate, however many frames it is multiplied by.
    same_rate = round(rate, 3) == round(fps, 3)
    if not same_rate and abs(frame_count / fps - frame_count / rate) * rate > COUNT_RATE_SLACK:
        return VARIABLE_RATE
    if duration_s and duration_s > 0:
        implied = duration_s * rate
        if frame_count > implied + COUNT_OVER_SLACK:
            return PAST_THE_END
        if frame_count < implied * COUNT_LEAST_SHARE:
            return PART_OF_THE_FILE
    return None


def counted_frames(
    frame_count: int | None, duration_s: float | None, fps: float | None
) -> int | None:
    """The container's count of video frames when it can be taken as the
    picture's length at `fps`; None when there is no count, or it cannot
    (`count_doubt` says why).

    What it is here for: a count one above duration times rate (DJI_0027:
    5746 against 5745), and an export whose audio runs past its last
    picture. Where it is not believed the duration is used, as it was
    before counts were stored. With no duration the count stands.
    """
    if not frame_count or frame_count <= 0:
        return None
    return None if count_doubt(frame_count, duration_s, fps) else frame_count


def picture_end_s(clip: Clip) -> float | None:
    """Where a clip's picture ends, in seconds of the source: after its last
    counted frame, or the container's duration when there is no usable
    count. An out point in seconds is clamped to this."""
    counted = counted_frames(clip.frame_count, clip.duration_s, clip.fps)
    if counted is None:
        return clip.duration_s
    return counted / effective_rate(clip.fps)


def _file_frames(clip: Clip, file_fps: float | None) -> int:
    """The frames in a file at its own rate, which is what its `<file>`
    declares: the counted number where there is one."""
    counted = counted_frames(clip.frame_count, clip.duration_s, clip.fps)
    return counted if counted is not None else frames(clip.duration_s, file_fps)


def _clip_frames(clip: Clip, declared_fps: float | None, file_fps: float | None) -> int:
    """A file's length in frames of the rate its clip declares, and so the
    furthest an out point may go. 5746 frames of 59.94 are 2873 of 29.97;
    an odd frame left over is not a whole frame at the declared rate, and
    is left off rather than pointed past."""
    counted = counted_frames(clip.frame_count, clip.duration_s, clip.fps)
    if counted is None:
        return frames(clip.duration_s, declared_fps)
    return int(counted * _exact_rate(declared_fps) / _exact_rate(file_fps))


def file_url(path: str) -> str:
    """A `file://` URL. Spaces and non-ASCII are everywhere in real media
    libraries, and an unquoted path silently fails to resolve on import.

    Windows paths arrive from the path-mapping profiles (`Z:\\Intel\\...`) and
    need their own shape: read as POSIX they were one opaque segment, quoted
    into `file://localhostZ%3A%5CIntel...`, and every clip imported offline.
    """
    if len(path) > 2 and path[0].isalpha() and path[1] == ":" and path[2] in "\\/":
        # The form Premiere itself writes: file://localhost/Z%3A/Intel/clip.mp4
        return "file://localhost/" + quote(path.replace("\\", "/"))
    if path.startswith("\\\\"):
        # UNC: \\nas\share\clip.mp4 -> file://nas/share/clip.mp4
        host, _, rest = path[2:].replace("\\", "/").partition("/")
        return f"file://{quote(host)}/{quote(rest)}"
    posix = PurePosixPath(path).as_posix()
    return "file://localhost" + quote(posix)


def _rate_element(parent: ET.Element, fps: float | None) -> None:
    timebase, ntsc = rate_for(fps)
    rate = ET.SubElement(parent, "rate")
    ET.SubElement(rate, "timebase").text = str(timebase)
    ET.SubElement(rate, "ntsc").text = "TRUE" if ntsc else "FALSE"


def _clip_element(clip: Clip, index: int) -> ET.Element:
    # The clip says the rate it is edited at and counts in those frames; the
    # file inside it says its own rate and its own frames (`editing_rate`).
    declared = editing_fps(clip.fps)
    in_file = _file_frames(clip, clip.fps)
    item = ET.Element("clip", {"id": f"clip-{index}"})
    ET.SubElement(item, "name").text = clip.name
    ET.SubElement(item, "duration").text = str(_clip_frames(clip, declared, clip.fps))
    _rate_element(item, declared)
    # in/out of -1 means "the whole clip", which is what a bin wants; a
    # subclip would set real values here.
    ET.SubElement(item, "in").text = "-1"
    ET.SubElement(item, "out").text = "-1"

    file_el = ET.SubElement(item, "file", {"id": f"file-{index}"})
    ET.SubElement(file_el, "name").text = clip.name
    ET.SubElement(file_el, "pathurl").text = file_url(clip.path)
    _rate_element(file_el, clip.fps)
    ET.SubElement(file_el, "duration").text = str(in_file)

    media = ET.SubElement(file_el, "media")
    video = ET.SubElement(media, "video")
    ET.SubElement(video, "duration").text = str(in_file)
    if clip.width and clip.height:
        characteristics = ET.SubElement(video, "samplecharacteristics")
        ET.SubElement(characteristics, "width").text = str(clip.width)
        ET.SubElement(characteristics, "height").text = str(clip.height)
    if clip.has_audio:
        audio = ET.SubElement(media, "audio")
        ET.SubElement(audio, "channelcount").text = "2"

    for marker in clip.markers:
        position = frames(marker.seconds, declared)
        marker_el = ET.SubElement(item, "marker")
        ET.SubElement(marker_el, "name").text = marker.name
        ET.SubElement(marker_el, "comment").text = marker.comment
        ET.SubElement(marker_el, "in").text = str(position)
        # A zero-length marker is a point rather than a range; -1 says so.
        ET.SubElement(marker_el, "out").text = "-1"
    return item


def build_bin(name: str, clips: list[Clip]) -> str:
    """An FCP7 XML bin containing the given clips, as a string.

    A bin rather than a sequence on purpose: a search result set is a group of
    clips to look through, not an edit. Dropping an edit order on the operator
    would be presuming to know what they intend to do with it.

    A high-frame-rate clip is declared the way a sequence's clipitems are
    (`editing_rate`), so a marker sits on the same frame in the bin as on a
    timeline cut from it.
    """
    root = ET.Element("xmeml", {"version": "5"})
    bin_el, _files = _bin_element(name, clips)
    root.append(bin_el)
    return _document(root)


def _bin_element(name: str, clips: list[Clip]) -> tuple[ET.Element, dict[str, str]]:
    """A <bin> of clips, and the file id each clip's path was given — so a
    sequence in the same document can refer to those files instead of
    defining them a second time under ids that collide."""
    bin_el = ET.Element("bin")
    ET.SubElement(bin_el, "name").text = name
    children = ET.SubElement(bin_el, "children")
    files: dict[str, str] = {}
    for index, clip in enumerate(clips, start=1):
        children.append(_clip_element(clip, index))
        files.setdefault(clip.path, f"file-{index}")
    return bin_el, files


def build_project(
    name: str,
    bin_name: str,
    clips: list[Clip],
    sequence_name: str,
    cuts: list["Cut"],
) -> str:
    """One document holding a bin and a sequence cut from it: the selects
    hand-off (nle/selects.py). Premiere imports a <project> as a bin named
    after it, with the clips bin and the sequence inside.

    The sequence's clipitems refer to the bin's <file> elements by id. File
    ids are global to the document, and writing each file twice — once in
    the bin, once in the sequence, both as `file-1` — is the kind of thing an
    importer resolves by keeping whichever it read first."""
    root = ET.Element("xmeml", {"version": "5"})
    project = ET.SubElement(root, "project")
    ET.SubElement(project, "name").text = name
    children = ET.SubElement(project, "children")
    bin_el, files = _bin_element(bin_name, clips)
    children.append(bin_el)
    children.append(_sequence_element(sequence_name, cuts, files_written=files))
    return _document(root)


_UNWRITABLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def xml_text(text: str) -> str:
    """`text` without the characters no XML 1.0 file can hold: control
    characters other than tab and the line ends, lone surrogates, and the
    two non-characters U+FFFE and U+FFFF.

    ElementTree writes them as they are, and one NUL in a marker's note
    makes the whole file one Premiere and Resolve refuse to import. A
    model's reason can carry one as valid JSON (an escaped NUL); so can a
    title or a note Claude sends. Text without them is returned unchanged,
    so a file that was valid is written byte for byte as before."""
    return _UNWRITABLE.sub("", text)


def _document(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    # Every writer's last step, so a name, title or note from anywhere is
    # covered: what cannot be in the file is left out of it.
    body = xml_text(ET.tostring(root, encoding="unicode"))
    # The DOCTYPE is not optional: Premiere refuses files without it.
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + body + "\n"


@dataclass
class Cut:
    """One piece of a rough cut: a clip from `in_s` to `out_s` of its source.

    A still photograph is a Cut too (`is_still`), held on screen for
    `out_s - in_s` seconds — real-estate pieces mix drone video with the
    listing's photographs.
    """

    clip: Clip
    in_s: float
    out_s: float
    is_still: bool = False
    note: str = ""
    # Where the note's marker goes, in seconds of the source. None puts it on
    # the cut's first frame; a select with handles puts it on the moment
    # itself, a second in, where the words start.
    marker_s: float | None = None
    marker_name: str | None = None
    # More markers on this piece, each at its own time in the source. A
    # select that took in several moments carries one for each of them,
    # where one marker with their reasons strung together sat on the first
    # and left the others unmarked. Written after the note's marker; the
    # note need not be set.
    markers: list[Marker] = field(default_factory=list)
    # A level on this piece's sound, in decibels: what brings its dialogue
    # to the library's loudness (media/loudness.py). None writes no level
    # and the piece plays as it was recorded.
    gain_db: float | None = None


@dataclass(frozen=True)
class Narration:
    """A sound file the Speaker made, laid under a sequence from its first
    frame on a track of its own (ADR-0029). The clip's name and a marker on
    it say it is a synthetic voice; a sequence that carries one cannot be
    written without them."""

    name: str  # the file's name
    path: str  # as the computer that opens the timeline sees it
    duration_s: float
    # What made it, for the marker: "Kokoro, voice Heart, 13 Dec 2026".
    made_by: str = ""


SYNTHETIC = "Synthetic voice"


@dataclass(frozen=True)
class Music:
    """A stereo sound file laid under a sequence from its first frame: its
    left channel on one track and its right on the next, the two linked so
    Premiere selects, moves and trims them as one clip. It stops where the
    picture stops, or where the file does if that is sooner."""

    name: str  # the file's name
    path: str  # as the computer that opens the timeline sees it
    duration_s: float
    # A level on the bed, in decibels; None plays it as recorded.
    gain_db: float | None = None


def build_sequence(
    name: str,
    cuts: list[Cut],
    *,
    fps: float | None = None,
    width: int | None = None,
    height: int | None = None,
    narration: Narration | None = None,
    music: Music | None = None,
) -> str:
    """An FCP7 XML *sequence*: the cuts laid end to end on V1 (and A1/A2).

    Where `build_bin` hands over a pile of clips, this is an edit someone
    (or Claude, through the MCP connector) has already decided on — a
    rough cut to open in Premiere or Resolve and finish by hand. Every cut
    references its original through a workstation path, so nothing is
    copied and the editor relinks nothing.

    Timing is in frames at the rate each clipitem declares for in/out (its
    source's rate, or the rate a high-frame-rate source is edited at), and
    at the sequence's rate for where the piece sits on the timeline — the
    two differ when 23.976 drone footage meets a 29.97 interview.

    `fps` is used as given. Left out, the timeline runs at the rate its
    first video piece is edited at, so a cut of 59.94 drone clips is a 29.97
    timeline and never a 59.94 one.

    `narration` is a reading the Speaker made, on A3 from the first frame,
    whole. It is not fitted to the picture: the sequence is as long as the
    longer of the two, and the editor does the rest.

    `music` is a stereo file under the whole cut, on the two tracks after
    those (left, then right, linked), cut off where the picture ends.
    """
    root = ET.Element("xmeml", {"version": "5"})
    root.append(
        _sequence_element(
            name, cuts, fps=fps, width=width, height=height, narration=narration, music=music
        )
    )
    return _document(root)


def _sequence_element(
    name: str,
    cuts: list[Cut],
    *,
    fps: float | None = None,
    width: int | None = None,
    height: int | None = None,
    files_written: dict[str, str] | None = None,
    narration: Narration | None = None,
    music: Music | None = None,
) -> ET.Element:
    seq_fps = fps or editing_fps(
        next((c.clip.fps for c in cuts if c.clip.fps and not c.is_still), None)
    )
    sequence = ET.Element("sequence", {"id": "sequence-1"})
    ET.SubElement(sequence, "name").text = name
    duration_el = ET.SubElement(sequence, "duration")
    _rate_element(sequence, seq_fps)

    media = ET.SubElement(sequence, "media")
    video = ET.SubElement(media, "video")
    fmt = ET.SubElement(video, "format")
    characteristics = ET.SubElement(fmt, "samplecharacteristics")
    first = next((c.clip for c in cuts if not c.is_still and c.clip.width), None)
    ET.SubElement(characteristics, "width").text = str(width or (first.width if first else 1920))
    ET.SubElement(characteristics, "height").text = str(height or (first.height if first else 1080))
    _rate_element(characteristics, seq_fps)
    video_track = ET.SubElement(video, "track")
    audio = ET.SubElement(media, "audio")
    audio_tracks = [ET.SubElement(audio, "track"), ET.SubElement(audio, "track")]

    files_written = {} if files_written is None else dict(files_written)
    # Placed from running *seconds*, not by adding frame counts: each cut's
    # length truncates to whole frames, and summing those lost up to a frame
    # per cut — on a two-hundred-cut piece, several seconds of drift from
    # where the transcript says the words are.
    elapsed_s = 0.0
    position = 0
    seq_rate = effective_rate(seq_fps)
    for index, cut in enumerate(cuts, start=1):
        length_s = max(0.0, cut.out_s - cut.in_s)
        end = frames(elapsed_s + length_s, seq_fps)
        span = end - position
        if span <= 0:
            continue
        # A still has no rate of its own, and a clip with no probed rate is
        # taken at the sequence's — so in/out are always counted in the rate
        # the clipitem declares, not a 25 fps fallback it never mentions.
        file_rate = seq_fps if cut.is_still else (cut.clip.fps or seq_fps)
        # What the clipitem declares and counts in: never a high frame rate,
        # which Premiere reads at double length (`editing_rate`).
        source_rate = editing_fps(file_rate)
        same_rate = rate_for(source_rate) == rate_for(seq_fps)
        source_in = 0 if cut.is_still else frames(cut.in_s, source_rate)
        # The source span comes *from* the timeline span. Flooring the cut's
        # length on its own as well gave two numbers that disagreed by a
        # frame on about half the cuts (a 29.97 cut 180 frames long on the
        # timeline over 179 of source; seven of ten 1.03 s cuts at 25 fps),
        # and an NLE reads a clipitem whose out-in differs from end-start at
        # one rate as a speed change or a shifted out point. Across rates
        # (23.976 drone into a 29.97 interview) it converts by the real,
        # NTSC-aware rates.
        if same_rate:
            source_span = span
        else:
            source_span = max(1, round(span * effective_rate(source_rate) / seq_rate))
        clock_end = end
        counted = (
            None
            if cut.is_still
            else counted_frames(cut.clip.frame_count, cut.clip.duration_s, cut.clip.fps)
        )
        if not cut.is_still and (cut.clip.duration_s or counted is not None):
            # Derived from the timeline, a cut that ends on the clip's last
            # frame can point one frame past the media, which imports as a
            # frame of offline. Pull both ends back so they still agree.
            last = _clip_frames(cut.clip, source_rate, file_rate)
            # With the frames counted, a cut asked to run to the clip's end
            # ends on its last real frame. Flooring the in point and the
            # length separately otherwise stops one frame short of it about
            # half the time, the same frame duration times rate loses.
            to_end = (
                counted is not None and cut.out_s * effective_rate(cut.clip.fps) >= counted - 0.5
            )
            if to_end or source_in + source_span > last:
                source_span = last - source_in
                span = (
                    source_span
                    if same_rate
                    else round(source_span * seq_rate / effective_rate(source_rate))
                )
                if source_span <= 0 or span <= 0:
                    continue
                end = position + span
        # The running clock gives up whatever the clamp trimmed. Advancing it
        # by the full requested length handed those frames to the next cut,
        # whose source span is derived from its timeline span — so a quote
        # after three b-roll cuts run to their clip's end played two frames
        # past where it was cut (out 6100 for a requested 6098). Taking the
        # trimmed frames off keeps the clock's sub-frame remainder intact
        # (and adds the one frame a cut run to its last real frame gained).
        elapsed_s += length_s - (clock_end - end) / seq_rate
        place = _Placement(
            start=position,
            end=end,
            source_in=source_in,
            source_out=source_in + source_span,
            source_rate=source_rate,
            file_rate=file_rate,
        )
        position = place.end
        video_track.append(_clipitem(f"clipitem-v{index}", cut, place, files_written))
        if cut.clip.has_audio and not cut.is_still:
            for channel, track_el in enumerate(audio_tracks, start=1):
                item = _clipitem(f"clipitem-a{channel}-{index}", cut, place, files_written)
                source_track = ET.SubElement(item, "sourcetrack")
                ET.SubElement(source_track, "mediatype").text = "audio"
                ET.SubElement(source_track, "trackindex").text = str(channel)
                if cut.gain_db:
                    item.append(_level_filter(cut.gain_db))
                track_el.append(item)

    picture = position
    if narration is not None:
        spoken = frames(max(0.0, narration.duration_s), seq_fps)
        if spoken > 0:
            ET.SubElement(audio, "track").append(_narration_item(narration, spoken, seq_fps))
            position = max(position, spoken)
    if music is not None:
        bed = min(picture, frames(max(0.0, music.duration_s), seq_fps))
        if bed > 0:
            first_track = len(audio.findall("track")) + 1
            for item in _music_items(music, bed, seq_fps, first_track):
                ET.SubElement(audio, "track").append(item)
    duration_el.text = str(position)
    return sequence


def _music_items(
    music: Music, length: int, seq_fps: float | None, first_track: int
) -> list[ET.Element]:
    """The bed as two clips of one file, its left channel on `first_track`
    and its right on the next, each naming both in its links: that is what
    makes Premiere treat the pair as one stereo clip instead of two mono
    ones that drift apart when one is moved."""
    ids = ["clipitem-music-left", "clipitem-music-right"]
    whole = frames(max(0.0, music.duration_s), seq_fps)
    items: list[ET.Element] = []
    for channel, item_id in enumerate(ids, start=1):
        item = ET.Element("clipitem", {"id": item_id})
        ET.SubElement(item, "name").text = music.name
        ET.SubElement(item, "duration").text = str(whole)
        _rate_element(item, seq_fps)
        ET.SubElement(item, "start").text = "0"
        ET.SubElement(item, "end").text = str(length)
        ET.SubElement(item, "in").text = "0"
        ET.SubElement(item, "out").text = str(length)
        if channel == 1:
            file_el = ET.SubElement(item, "file", {"id": "file-music"})
            ET.SubElement(file_el, "name").text = music.name
            ET.SubElement(file_el, "pathurl").text = file_url(music.path)
            _rate_element(file_el, seq_fps)
            ET.SubElement(file_el, "duration").text = str(whole)
            file_audio = ET.SubElement(ET.SubElement(file_el, "media"), "audio")
            ET.SubElement(file_audio, "channelcount").text = "2"
        else:
            ET.SubElement(item, "file", {"id": "file-music"})
        source_track = ET.SubElement(item, "sourcetrack")
        ET.SubElement(source_track, "mediatype").text = "audio"
        ET.SubElement(source_track, "trackindex").text = str(channel)
        if music.gain_db:
            item.append(_level_filter(music.gain_db))
        for other, other_id in enumerate(ids):
            link = ET.SubElement(item, "link")
            ET.SubElement(link, "linkclipref").text = other_id
            ET.SubElement(link, "mediatype").text = "audio"
            ET.SubElement(link, "trackindex").text = str(first_track + other)
            ET.SubElement(link, "clipindex").text = "1"
            ET.SubElement(link, "groupindex").text = "1"
        items.append(item)
    return items


def _narration_item(narration: Narration, length: int, seq_fps: float | None) -> ET.Element:
    """The reading as one clip on its own track, named and marked as a
    synthetic voice. Counted at the sequence's rate: sound has no frames of
    its own."""
    item = ET.Element("clipitem", {"id": "clipitem-narration"})
    ET.SubElement(item, "name").text = f"{SYNTHETIC}: {narration.name}"
    ET.SubElement(item, "duration").text = str(length)
    _rate_element(item, seq_fps)
    ET.SubElement(item, "start").text = "0"
    ET.SubElement(item, "end").text = str(length)
    ET.SubElement(item, "in").text = "0"
    ET.SubElement(item, "out").text = str(length)
    file_el = ET.SubElement(item, "file", {"id": "file-narration"})
    ET.SubElement(file_el, "name").text = narration.name
    ET.SubElement(file_el, "pathurl").text = file_url(narration.path)
    _rate_element(file_el, seq_fps)
    ET.SubElement(file_el, "duration").text = str(length)
    file_audio = ET.SubElement(ET.SubElement(file_el, "media"), "audio")
    # No sample rate is declared: the file says its own, and a wrong one
    # here would be believed.
    ET.SubElement(file_audio, "channelcount").text = "1"
    source_track = ET.SubElement(item, "sourcetrack")
    ET.SubElement(source_track, "mediatype").text = "audio"
    ET.SubElement(source_track, "trackindex").text = "1"
    made = f" Made by FrameFound with {narration.made_by}." if narration.made_by else ""
    _marker_element(
        item,
        SYNTHETIC,
        f"{SYNTHETIC}, not a recording of a person.{made} If the published video uses it, "
        "set the platform's altered or synthetic content disclosure.",
        0,
    )
    return item


# The most a clip's level goes up to in Premiere: +12 dB, as a ratio.
_LEVEL_MAX = 3.98109


def _level_filter(gain_db: float) -> ET.Element:
    """The "Audio Levels" filter Premiere reads a clip's volume from, and
    writes in its own FCP7 exports. The level is a ratio: 1 is the sound as
    recorded, 2 is about +6 dB."""
    level = min(_LEVEL_MAX, 10 ** (gain_db / 20))
    filter_el = ET.Element("filter")
    effect = ET.SubElement(filter_el, "effect")
    ET.SubElement(effect, "name").text = "Audio Levels"
    ET.SubElement(effect, "effectid").text = "audiolevels"
    ET.SubElement(effect, "effectcategory").text = "audiolevels"
    ET.SubElement(effect, "effecttype").text = "audiolevels"
    ET.SubElement(effect, "mediatype").text = "audio"
    parameter = ET.SubElement(effect, "parameter", {"authoringApp": "PremierePro"})
    ET.SubElement(parameter, "parameterid").text = "level"
    ET.SubElement(parameter, "name").text = "Level"
    ET.SubElement(parameter, "valuemin").text = "0"
    ET.SubElement(parameter, "valuemax").text = f"{_LEVEL_MAX:g}"
    ET.SubElement(parameter, "value").text = f"{level:.5f}".rstrip("0").rstrip(".")
    return filter_el


@dataclass(frozen=True)
class _Placement:
    start: int  # timeline frames, at the sequence rate
    end: int
    source_in: int  # source frames, at the rate the clipitem declares
    source_out: int
    source_rate: float | None  # what the clipitem declares
    file_rate: float | None  # what its <file> declares: the source's own rate


def _clipitem(
    item_id: str, cut: Cut, place: _Placement, files_written: dict[str, str]
) -> ET.Element:
    """One <clipitem> on a sequence track. The first use of an original
    carries its full <file>; later uses refer back to it by id, as
    Premiere itself writes it."""
    item = ET.Element("clipitem", {"id": item_id})
    ET.SubElement(item, "name").text = cut.clip.name
    total = (
        place.source_out
        if cut.is_still
        else _clip_frames(cut.clip, place.source_rate, place.file_rate)
    )
    ET.SubElement(item, "duration").text = str(max(total, place.source_out))
    _rate_element(item, place.source_rate)
    ET.SubElement(item, "start").text = str(place.start)
    ET.SubElement(item, "end").text = str(place.end)
    ET.SubElement(item, "in").text = str(place.source_in)
    ET.SubElement(item, "out").text = str(place.source_out)
    key = cut.clip.path
    if key in files_written:
        ET.SubElement(item, "file", {"id": files_written[key]})
    else:
        file_id = f"file-{len(files_written) + 1}"
        files_written[key] = file_id
        file_el = ET.SubElement(item, "file", {"id": file_id})
        ET.SubElement(file_el, "name").text = cut.clip.name
        ET.SubElement(file_el, "pathurl").text = file_url(cut.clip.path)
        _rate_element(file_el, place.file_rate)
        if not cut.is_still:
            ET.SubElement(file_el, "duration").text = str(_file_frames(cut.clip, place.file_rate))
        file_media = ET.SubElement(file_el, "media")
        file_video = ET.SubElement(file_media, "video")
        if cut.clip.width and cut.clip.height:
            chars = ET.SubElement(file_video, "samplecharacteristics")
            ET.SubElement(chars, "width").text = str(cut.clip.width)
            ET.SubElement(chars, "height").text = str(cut.clip.height)
        if cut.clip.has_audio and not cut.is_still:
            file_audio = ET.SubElement(file_media, "audio")
            ET.SubElement(file_audio, "channelcount").text = "2"
    if cut.note:
        at = place.source_in
        if cut.marker_s is not None and not cut.is_still:
            at = _frame_in_cut(cut.marker_s, place)
        _marker_element(item, cut.marker_name or cut.note, cut.note, at)
    for mark in cut.markers:
        # A still is one picture: every marker on it is on that picture.
        at = place.source_in if cut.is_still else _frame_in_cut(mark.seconds, place)
        _marker_element(item, mark.name, mark.comment, at)
    return item


def _frame_in_cut(seconds: float, place: _Placement) -> int:
    """The source frame a marker lands on, counted at the rate the clipitem
    declares (29.97 frames for a 59.94 file), and inside the cut whatever
    rounding did to its ends."""
    return min(max(frames(seconds, place.source_rate), place.source_in), place.source_out - 1)


def _marker_element(item: ET.Element, name: str, comment: str, at: int) -> None:
    marker = ET.SubElement(item, "marker")
    ET.SubElement(marker, "name").text = name[:60]
    ET.SubElement(marker, "comment").text = comment
    ET.SubElement(marker, "in").text = str(at)
    ET.SubElement(marker, "out").text = "-1"
