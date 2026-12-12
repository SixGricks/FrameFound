"""Is this file whole? Checks made on a new file before any stage works on it.

On Dec 10 MVI_5243 came off the card as 0 bytes and sat in `To Sort` with no
warning. An empty file is the plainest case of a copy that failed, and the
scanner now catalogues it as damaged itself (scanner/stability.py). The other
cases have something in them: a clip whose copy stopped partway, a recording
the camera never finished. Those went through the pipeline as if they were
whole. A proxy of half a clip plays, a transcript of half an interview reads
well, and nothing says the rest is missing until the edit needs it.

So the metadata stage asks `check_media` about every file it has just probed
(the integrity hook in processing/tasks.py). A file with something wrong is
marked `damaged` with the reason, reported (processing_status, the Processing
page), and no later stage runs on it. The cure is a fresh copy: another size
or date, and the scanner starts the file again as pending (scan.py).

What is checked, cheapest first:

- Nothing in it at all.
- MP4, MOV and the rest of that family keep their contents in boxes, each
  with its length written in front. Reading those few bytes per box, and
  nothing inside one, answers two questions. Does a box claim more bytes than
  the file holds? Then the file was cut short, and by at least that much. Is
  there a moov box? That is the index saying where every frame and sample is.
  A camera writes it last, so a recording that was interrupted, or a copy
  that stopped before the end, has none, and nothing can play the file.
  One short box is let pass: padding, or what a camera adds, after a whole
  index and whole picture data, in a clip the probe read. All of that clip
  is there.
- Any other video or sound file: whether the probe could read anything from
  it at all, and for an AIFF or a WAV of uncompressed sound, whether the
  file holds what its own stated length needs.
- A photograph in a format Pillow reads: whether it opens, and failing that,
  whether it even begins like a picture.

Being marked damaged takes a file out of the pipeline, so every check here
has to be certain. A check that could fire on a good file is left out, and
the cost is a damaged file that is missed, which is where things stood
before. What is deliberately not said:

- A cut MKV, AVI, WAV, MP3 or transport stream. ffprobe works out a file's
  bit rate from its size and length, so the two always agree, and for most
  of these it reads the length from how much is there: a cut file looks like
  a shorter one. There is no number in the probe to hold the size against,
  except for uncompressed sound in a file that counts its samples.
- A fragmented MP4 (moof boxes) that stops early. That layout exists so a
  recording survives being interrupted, and what is there plays.
- A photograph that opens and is cut off further down, and every RAW and
  HEIF format: Pillow cannot read those here, which says nothing about the
  file.
- Blackmagic RAW, which ffprobe does not read.

A file that could not be looked at (the share dropped, ffprobe ran out of
time) is a third answer, `NOT_CHECKED`. It is not damage, and it is not a
clean bill either: a file already marked damaged keeps its mark.
"""

import enum
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Final

import structlog

from framefound.media.detect import extension_of
from framefound.processing.probe import SUBPROCESS_TIMEOUT_S
from framefound.scanner.stability import ZERO_LENGTH_REASON

log = structlog.get_logger()

# `assets.processing_status` of a file `check_media` found something wrong
# with. The maintenance sweeps select on "pending" and "ready", so a damaged
# file is never re-queued; a fresh copy changes its size or mtime, and the
# scanner sets it back to "pending".
DAMAGED_STATUS = "damaged"


class NotChecked(enum.Enum):
    """The one answer of `check_media` that is neither a reason nor None."""

    NOT_CHECKED = "not checked"


# What `check_media` answers when it could not look at the file. Kept apart
# from None ("looked, and nothing is wrong"): for a new file the two mean
# the same, not known to be damaged. For a file already marked damaged they
# do not. A second look that read nothing must not wipe the mark.
NOT_CHECKED: Final = NotChecked.NOT_CHECKED

# The names of the box family (ISO base media, and QuickTime before it)
# among those FrameFound reads (media/detect.py), with the phone formats of
# the same family. HEIF photographs and Canon's CR3 are box files as well and
# are left out: they are photographs, and have no moov box to look for.
BOXED_EXTENSIONS = frozenset({"mp4", "m4v", "mov", "m4a", "3gp", "3g2"})

# What can stand at the top level of such a file: the types FFmpeg's own
# probe takes as the start of one, and the ISO ones for fragments. Only a
# box with one of these names is believed when it claims to run past the end
# of the file. Cameras and phones append their own data after the last box,
# and eight bytes of that read as a "box" of some enormous length.
TOP_LEVEL_BOXES = frozenset(
    {
        b"ftyp",
        b"styp",
        b"moov",
        b"moof",
        b"mdat",
        b"free",
        b"skip",
        b"wide",
        b"junk",
        b"pnot",
        b"pict",
        b"udta",
        b"uuid",
        b"prfl",
        b"ediw",
        b"meta",
        b"sidx",
        b"mfra",
    }
)

# The boxes a clip cannot do without: what kind of file it is, its index, and
# its picture and sound. Any other box at the top level is padding, or data
# about the clip, and a clip is all there without the end of one.
ESSENTIAL_BOXES = frozenset({b"ftyp", b"moov", b"mdat"})

# A whole file has under ten boxes at its top level. Past this many the file
# is laid out in some way this walk does not know, and it says nothing.
MAX_BOXES = 2000

# Uncompressed sound, as ffprobe names it, with the bits each sample takes.
_UNCOMPRESSED = re.compile(r"^pcm_[suf](8|16|24|32|64)(?:le|be)?$")

# A file of uncompressed sound is flagged when it holds less than this share
# of the bytes its stated length needs. The sum is exact (seconds x samples a
# second x channels x bytes a sample: nothing varies), so the margin is only
# for how a length is rounded.
SOUND_FLOOR = 0.9

# The sound files that rule is for: one track, and a stated length that is
# the count of its samples. Matroska, AVI and MXF state where their last
# timestamp falls, over every track. A recording split into pieces, a clock
# that starts at an hour, or a second and longer track gives a whole file a
# length its uncompressed track does not fill, so no size follows from it.
# (A cut WAV never fails the rule: ffprobe reads it as a shorter file.)
SAMPLE_COUNTED_EXTENSIONS = frozenset({"aif", "aiff", "wav"})

# What ffprobe says, after the file's name, when it has read the file and
# cannot make it out as anything. Any other failure (a share that dropped, a
# file it may not open, a program that would not start) is about this
# machine and not about the file.
_REFUSALS = ("Invalid data found when processing input", "End of file")

# The photographs Pillow opens here whatever else is installed. Not opening
# says nothing about any other kind: RAW formats and HEIF are read by other
# tools.
PILLOW_EXTENSIONS = frozenset({"jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff"})

# How a picture file can begin. One that begins like this and still does not
# open is a kind of JPEG or TIFF Pillow does not know, or another format
# under the wrong name, which other tools may read. Neither is damage.
_PICTURE_STARTS = (
    b"\xff\xd8",  # JPEG
    b"\x89PNG",
    b"GIF8",
    b"BM",
    b"II*\x00",  # TIFF, and most RAW formats
    b"MM\x00*",
    b"II+\x00",  # BigTIFF
    b"MM\x00+",
    b"RIFF",  # WebP
    b"8BPS",  # Photoshop
    b"\x00\x00\x00\x0cjP  ",  # JPEG 2000
    b"\xff\x4f\xff\x51",
    b"\xff\x0a",  # JPEG XL
    b"\x00\x00\x00\x0cJXL ",
)

NO_INDEX_REASON = (
    "no moov atom (the index a player needs): the recording was not finished, "
    "or the copy stopped before its end"
)


@dataclass(frozen=True)
class _Boxes:
    """What the lengths written at the top level of a box file add up to."""

    index: bool  # a moov box is there
    short_by: int  # bytes a box claims beyond the end of the file; 0 when none does
    # The box that runs past the end is not one a clip needs, and a whole
    # index and at least one whole box of picture data stand before it.
    spare: bool = False


def _amount(count: float) -> str:
    """A number of bytes as the status tool prints a file's size: 107.2 MB."""
    if count < 1024:
        return f"{count:.0f} byte{'' if round(count) == 1 else 's'}"
    for unit in ("KB", "MB", "GB"):
        count /= 1024
        if count < 1024:
            return f"{count:.1f} {unit}"
    return f"{count / 1024:.1f} TB"


def _read_boxes(handle: BinaryIO, size: int) -> _Boxes | None:
    """Step from box to box by the length each states, reading sixteen bytes
    of each and nothing inside it. None when the file does not begin with a
    box, or has more of them than a file of this kind has: then the walk has
    nothing to say, and what the probe read decides."""
    offset = 0
    index = False
    media = False  # a whole mdat box has been stepped over
    stepped = 0
    while size - offset >= 8:
        if stepped == MAX_BOXES:
            return None
        stepped += 1
        handle.seek(offset)
        header = handle.read(16)
        if len(header) < 8:
            break
        length = int.from_bytes(header[:4], "big")
        name = header[4:8]
        known = name in TOP_LEVEL_BOXES
        # A length of 1 says the real one follows the name, in eight bytes:
        # how a box of more than 4 GB is written.
        extended = length == 1
        if extended:
            if len(header) < 16:
                break
            length = int.from_bytes(header[8:16], "big")
        elif length == 0:
            length = size - offset  # "to the end of the file"
        if length < (16 if extended else 8) or not (known or _could_be_a_name(name)):
            break  # not a box: what a camera appends, padding, or not this kind of file
        if offset + length > size:
            if not known:
                break
            return _Boxes(
                index=index or name == b"moov",
                short_by=offset + length - size,
                spare=index and media and name not in ESSENTIAL_BOXES,
            )
        if name == b"moov":
            index = True
        elif name == b"mdat":
            media = True
        elif name == b"moof":
            # Fragments from here on. Where the last one ends is where the
            # recording stopped, which is what this layout is for.
            return _Boxes(index=index, short_by=0)
        offset += length
    return _Boxes(index=index, short_by=0) if offset else None


def _could_be_a_name(name: bytes) -> bool:
    return all(0x20 <= byte <= 0x7E for byte in name)


def _probe_read_it(fields: dict[str, Any]) -> bool:
    """Whether ffprobe made anything of the file: a length, or a stream."""
    return any(fields.get(key) for key in ("duration_s", "video_codec", "audio_codec"))


def _probe_read_streams(fields: dict[str, Any]) -> bool:
    """Whether ffprobe found a picture or a sound track in the file."""
    return bool(fields.get("video_codec") or fields.get("audio_codec"))


def _box_problem(boxes: _Boxes, fields: dict[str, Any]) -> str | None:
    if boxes.short_by:
        if boxes.spare and _probe_read_streams(fields):
            # The index and the picture data are whole and the probe read
            # the clip. What is short is padding or a camera's own data
            # after them, or a line of text whose first bytes read as a box
            # ("The free space left" is a `free` box of 1.3 GB). Nothing of
            # the clip is missing, and marking it would cost it its
            # thumbnail, proxy and transcript. With no whole picture data
            # before the short box (an export cut in the padding after its
            # index), the probe reads the streams just the same and there
            # is not a frame in the file: that stays a cut.
            return None
        early = f"cut short: it ends at least {_amount(boxes.short_by)} early"
        if boxes.index:
            return f"{early}; the copy stopped partway"
        # A camera cannot write the length of a take it has not finished,
        # so this is nearly always the copy. Some recorders claim their
        # space first, though, and both read the same from here.
        return (
            f"{early}, before its moov atom (the index); the copy or the recording stopped partway"
        )
    if not boxes.index and not _probe_read_it(fields):
        # FFmpeg knows places to find an index that this walk does not look
        # in. Where it read the streams, it found one.
        return NO_INDEX_REASON
    return None


def _ffprobe_refuses(path: Path) -> bool | None:
    """Ask ffprobe once more, and hear why it fails. The fields the metadata
    stage was given are empty for a file ffprobe cannot make out, and just
    as empty when ffprobe is not installed, timed out on a slow share or
    could not open the file. Only the first is about the file.

    True when ffprobe read the file and cannot make it out, False when it
    read it this time, and None when it could not be asked or failed for a
    reason of its own: then nothing has looked at the file."""
    if shutil.which("ffprobe") is None:
        return None
    argv = ["ffprobe", "-v", "error", "-show_entries", "format=format_name", str(path)]
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=SUBPROCESS_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode == 0:
        return False
    said = completed.stderr.decode("utf-8", errors="replace").strip()
    if completed.returncode > 0 and said.endswith(
        tuple(f"{path}: {refusal}" for refusal in _REFUSALS)
    ):
        return True
    return None


def _sound_problem(size: int, fields: dict[str, Any]) -> str | None:
    """A file of uncompressed sound that holds less than its stated length
    needs. A sound file only: beside a picture, the sound may be the shorter
    of the two, and the length is the longer one's."""
    if fields.get("video_codec"):
        return None
    depth = _UNCOMPRESSED.match(str(fields.get("audio_codec") or ""))
    try:
        seconds, rate, channels = (
            float(fields[key]) for key in ("duration_s", "sample_rate", "channels")
        )
    except (KeyError, TypeError, ValueError):
        return None
    if depth is None or min(seconds, rate, channels) <= 0:
        return None
    needed = seconds * rate * channels * int(depth[1]) / 8
    if size >= needed * SOUND_FLOOR:
        return None
    return (
        f"cut short: it holds {_amount(size)}, and {seconds:.0f} s of "
        f"uncompressed sound needs {_amount(needed)}"
    )


def _picture_problem(path: Path, head: bytes, fields: dict[str, Any]) -> str | NotChecked | None:
    if "width" in fields:
        return None  # Pillow or ExifTool has already read its size
    if head.startswith(_PICTURE_STARTS) or head[4:8] == b"ftyp":
        return None
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        return NOT_CHECKED
    try:
        with Image.open(path):
            return None
    except UnidentifiedImageError:
        kind = extension_of(path.name).upper()
        return f"not a readable {kind} file: it does not begin like a picture of any kind"
    except Exception:  # noqa: BLE001 - too large, or unreadable just now: not a verdict
        return NOT_CHECKED


def _check(path: Path, media_type: str, fields: dict[str, Any]) -> str | NotChecked | None:
    kind = extension_of(path.name)
    boxed = kind in BOXED_EXTENSIONS
    # Unbuffered: each read asks the share for the few bytes wanted, and not
    # for a block around them.
    with path.open("rb", buffering=0) as handle:
        size = os.fstat(handle.fileno()).st_size
        if size == 0:
            return ZERO_LENGTH_REASON
        if media_type == "image":
            if kind not in PILLOW_EXTENSIONS:
                return None
            return _picture_problem(path, handle.read(16), fields)
        if media_type not in ("video", "audio") or kind == "braw":
            return None
        if boxed:
            boxes = _read_boxes(handle, size)
            problem = None if boxes is None else _box_problem(boxes, fields)
            if problem is not None:
                return problem
    if not _probe_read_it(fields):
        refused = _ffprobe_refuses(path)
        if refused is None:
            # The probe read nothing and ffprobe cannot say why. Whether
            # that is the file or this machine is not known.
            return NOT_CHECKED
        if refused:
            found = "sound" if media_type == "audio" else "picture or sound"
            return f"not a readable {kind.upper()} file: no {found} could be found in it"
    return _sound_problem(size, fields) if kind in SAMPLE_COUNTED_EXTENSIONS else None


def check_media(path: Path, media_type: str, fields: dict[str, Any]) -> str | NotChecked | None:
    """Why `path` cannot be used as it stands, in a few words ("no moov
    atom"), or None when it was looked at and nothing is wrong with it.
    `fields` is what `probe_media` read from it. Runs in a worker thread:
    blocking reads are fine, and it must not raise on a file it cannot read.

    `NOT_CHECKED` when the file could not be looked at: gone, the share
    down, not permitted, or the probe read nothing and ffprobe was missing
    or ran out of time when asked why. That is not known to be damage, so a
    new file goes on and the stage that needs it says what it finds. It is
    not "nothing wrong" either, so a file already marked damaged keeps its
    mark (the integrity hook in processing/tasks.py)."""
    try:
        answer = _check(path, media_type, fields)
    except OSError as err:
        log.info("integrity.not_checked", path=str(path), error=str(err))
        return NOT_CHECKED
    except Exception:  # noqa: BLE001 - a check must never fail the stage that asked
        log.warning("integrity.check_failed", path=str(path), exc_info=True)
        return NOT_CHECKED
    if answer is NOT_CHECKED:
        log.info(
            "integrity.not_checked",
            path=str(path),
            error="the tool that reads this kind of file could not be asked",
        )
    return answer
