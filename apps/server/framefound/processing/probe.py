"""Technical/capture metadata extraction via ffprobe, ExifTool, and Pillow.

Subprocess safety rules (threat model / brief §23): argv arrays only — a
filename is data, never shell text; hard timeouts; stderr discarded from
results; absence of a tool degrades gracefully to whatever the others give.

When a file was shot is read here and placed elsewhere. The probe reports
what the file says: the digits of its clock, the offset from UTC when the
file states one, and the tag they came from (the `captured_*` keys). Which
zone a clock with no offset was set to is the library's knowledge, not the
file's: media/capture_time.py decides that (ADR-0025).
"""

import contextlib
import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger()

SUBPROCESS_TIMEOUT_S = 60

# assets.frame_count is a 32-bit INTEGER column. PostgreSQL refuses a larger
# number, and it refused the clip's whole metadata update with it: a file
# whose table said 2,415,919,104 frames ended `metadata_failed` with no
# duration or rate stored either. SQLite stores any number, so no test saw
# it. No recording is this long (414 days at 60 frames a second).
MAX_FRAME_COUNT = 2**31 - 1
# How far, in frames, a container's count may sit from the length of its
# video stream and still be kept: rounding in the two numbers it is checked
# against, and no more.
FRAME_COUNT_SLACK = 1.5
# How far into the file its picture may start and the count still be kept.
# An encoder that stores frames out of order shows its first one a few
# frames in. A picture that starts later than this is laid out some other
# way, and a count of its frames says nothing about where in the file they
# fall.
LATE_START_S = 0.5


def _run_json_tool(argv: list[str]) -> Any | None:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binaries, argv form, no shell
            argv, capture_output=True, timeout=SUBPROCESS_TIMEOUT_S, check=False
        )
        if completed.returncode != 0:
            return None
        return json.loads(completed.stdout.decode("utf-8", errors="replace"))
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        log.warning("probe.tool_failed", tool=argv[0])
        return None


def _run_exiftool(argv: list[str]) -> list[dict[str, Any]] | None:
    """The first record of each command in one ExifTool run.

    `-execute` lets one process answer two questions about a file, which
    costs a third of starting Perl twice. Each command prints its own JSON
    array, one after the other.

    None when ExifTool could not be started or ran out of time: asking it
    again would fail the same way, and a file that makes it hang would be
    waited on twice. [] when it ran and refused the question."""
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=SUBPROCESS_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        log.warning("probe.tool_failed", tool=argv[0])
        return None
    if completed.returncode != 0:
        return []
    text = completed.stdout.decode("utf-8", errors="replace")
    decoder = json.JSONDecoder()
    records: list[dict[str, Any]] = []
    at = 0
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            return records
        try:
            parsed, at = decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            log.warning("probe.tool_failed", tool=argv[0])
            return records
        first = parsed[0] if isinstance(parsed, list) and parsed else None
        records.append(first if isinstance(first, dict) else {})


# --- when a file says it was shot --------------------------------------------

# The keys that describe one reading of a file's clock. They travel
# together: a wall clock from one tool beside an offset from another would
# describe a moment neither of them reported.
CAPTURE_KEYS = (
    "captured_at",  # the moment the file claims, in UTC (no offset: its digits as UTC)
    "captured_wall",  # the digits of its clock, with no zone
    "captured_offset",  # minutes east of UTC, only when the file states an offset
    "captured_field",  # the tag the reading came from
    "captured_claims_utc",  # True when that tag is UTC by its container's rule
    "captured_container",  # the container's own creation time (digits), when it has one
    "captured_gps",  # the GPS receiver's time, which is UTC wherever the camera is
)

# No zone on Earth is further than this from UTC; a larger number is a
# damaged tag, not an offset.
MAX_OFFSET_MIN = 14 * 60

# Two times in one file this close together are one clock written twice,
# not a wall clock beside real UTC: no zone but UTC itself is within an hour
# of UTC, and a container's time can be written when a long take ends.
SAME_CLOCK_S = 45 * 60

# 'YYYY:MM:DD HH:MM:SS' as ExifTool prints it, or ISO as ffprobe does, with
# optional fractions of a second and an optional offset. ExifTool adds
# ' DST' after the offset of an AVCHD time shot in daylight saving
# ('2012:07:12 10:25:11-04:00 DST'). The offset already includes that hour,
# so the word is read past and nothing more is done with it.
_STAMP = re.compile(
    r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?"
    r"\s*(Z|[+\-]\d{2}:?\d{2})?(?:\s*DST)?$"
)
_OFFSET = re.compile(r"^([+\-])(\d{2}):?(\d{2})$")

# A date this close to either end of the calendar is a clock that was never
# set ('0001:01:01 00:00:00' is what some software writes for no date). It is
# also one that an offset or a zone carries off the calendar, which raised
# OverflowError where the time was placed. No offset or zone is two days.
_CALENDAR_EDGE = timedelta(days=2)


def _never_set(wall: datetime) -> bool:
    """True for digits at the very start or end of the calendar."""
    return wall - datetime.min < _CALENDAR_EDGE or datetime.max - wall < _CALENDAR_EDGE


def _offset_minutes(value: Any) -> int | None:
    """'-05:00' (or 'Z') as minutes east of UTC; None when it is not one."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text == "Z":
        return 0
    match = _OFFSET.match(text)
    if match is None:
        return None
    minutes = int(match[2]) * 60 + int(match[3])
    if minutes > MAX_OFFSET_MIN:
        return None
    return -minutes if match[1] == "-" else minutes


def parse_stamp(value: Any) -> tuple[datetime, int | None] | None:
    """A time as a tool prints it: the digits of the clock, with no zone, and
    the offset from UTC in minutes when the text carries one.

    Fractions of a second are dropped, as they always were. They used to
    take the offset with them: '10:30:00.45-04:00' was cut at the full stop
    and stored as 10:30 UTC, four hours early, which is how most cameras
    that write an offset at all write it."""
    if not isinstance(value, str):
        return None
    match = _STAMP.match(value.strip())
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(match[i]) for i in range(1, 7))
    try:
        wall = datetime(year, month, day, hour, minute, second)  # noqa: DTZ001 - a wall clock
    except ValueError:
        return None  # '0000:00:00 00:00:00', a clock that was never set
    if _never_set(wall):
        return None
    return wall, _offset_minutes(match[7])


def _as_utc(wall: datetime, offset_min: int | None) -> datetime:
    """The moment a clock reading names: with its offset, or as UTC without."""
    return (wall - timedelta(minutes=offset_min or 0)).replace(tzinfo=UTC)


def _parse_capture_datetime(value: str) -> datetime | None:
    """ExifTool emits 'YYYY:MM:DD HH:MM:SS' with optional subseconds/offset.
    The moment it names, in UTC; a time with no offset is taken as UTC."""
    parsed = parse_stamp(value)
    return _as_utc(*parsed) if parsed else None


def _named(tags: dict[str, Any]) -> dict[str, list[tuple[str, Any]]]:
    """ExifTool's `Group:Tag` keys by tag name, in the order it printed
    them: {"CreateDate": [("QuickTime", ...), ("XMP-xmp", ...)]}."""
    named: dict[str, list[tuple[str, Any]]] = {}
    for key, value in tags.items():
        group, _, name = key.rpartition(":")
        named.setdefault(name, []).append((group, value))
    return named


def capture_from_tags(tags: dict[str, Any]) -> dict[str, Any]:
    """What a file says about when it was shot, from ExifTool's tags printed
    with their groups (`-G1 -n`): the `CAPTURE_KEYS` it can fill, or {}.

    One reading is chosen, the first of these the file has:

    1. the moment of exposure (DateTimeOriginal), with the offset the camera
       wrote beside it (OffsetTimeOriginal, or Canon's own TimeZone tag),
       or the offset on another copy of the same tag with the same digits.
       With no offset, and the same digits as the container's creation time,
       it is the same clock written twice and says no more than 3 does;
    2. a creation time that states its offset: Apple's CreationDate, Sony's
       CreationDateValue, an XMP CreateDate;
    3. the container's creation time (QuickTime CreateDate), which the
       format defines as UTC. Phones and drones write UTC there. Most
       cameras write their wall clock, so this one is marked as a claim
       (`captured_claims_utc`) for media/capture_time.py to judge by camera;
    4. any other creation time, as a wall clock.

    Nothing here is guessed: a tag that is missing is simply not used. A
    file's modification time is never a capture time.
    """
    named = _named(tags)

    def stamps(name: str, first: str = "") -> Iterator[tuple[str, str, datetime, int | None]]:
        """(group, label, digits, offset) for each readable `name` tag, the
        `first` group's before the others."""
        for group, value in sorted(named.get(name, []), key=lambda found: found[0] != first):
            parsed = parse_stamp(value)
            if parsed is not None:
                yield group, f"{group}:{name}" if group else name, parsed[0], parsed[1]

    def offset_of(name: str) -> int | None:
        for _group, value in named.get(name, []):
            if (minutes := _offset_minutes(value)) is not None:
                return minutes
        return None

    def canon_zone() -> int | None:
        # Minutes east of UTC under -n, daylight saving included (ExifTool's
        # Canon.pm lists New York as -05:00 with it off and -04:00 with it on).
        for group, value in named.get("TimeZone", []):
            minutes = _as_int(value) if group == "Canon" else None
            if minutes is not None and abs(minutes) <= MAX_OFFSET_MIN:
                return minutes
        return None

    # The movie's own CreateDate, else a track's: the other two names exist
    # only in QuickTime tracks. A CreateDate from EXIF or XMP is not the
    # container's, and makes no claim to be UTC.
    container: tuple[str, datetime] | None = None
    for name in ("CreateDate", "MediaCreateDate", "TrackCreateDate"):
        for group, label, wall, offset in stamps(name, "QuickTime"):
            if offset is None and (group == "QuickTime" or name != "CreateDate"):
                container = (label, wall)
                break
        if container is not None:
            break

    def chosen() -> tuple[str, datetime, int | None, bool] | None:
        for name, first in (
            ("SubSecDateTimeOriginal", "Composite"),
            ("DateTimeOriginal", "ExifIFD"),
        ):
            found = list(stamps(name, first))
            for group, label, wall, offset in found:
                if offset is not None:
                    return label, wall, offset, False
                if group in ("Composite", "ExifIFD", ""):
                    if (beside := offset_of("OffsetTimeOriginal")) is not None:
                        return f"{label}+OffsetTimeOriginal", wall, beside, False
                    if (zone := canon_zone()) is not None:
                        return f"{label}+Canon:TimeZone", wall, zone, False
                # The same moment written twice, where only the other copy
                # states its offset (EXIF without, XMP with): that copy is
                # the one read. Other digits are another statement and lend
                # nothing.
                for _group, other, digits, stated in found[1:]:
                    if stated is not None and digits == wall:
                        return other, wall, stated, False
                same_clock = (
                    container is not None
                    and abs((wall - container[1]).total_seconds()) < SAME_CLOCK_S
                )
                return label, wall, None, same_clock
        for name, first in (
            ("CreationDate", "Keys"),
            ("CreationDateValue", ""),
            ("CreateDate", ""),
        ):
            for group, label, wall, offset in stamps(name, first):
                if offset is not None and group != "QuickTime":
                    return label, wall, offset, False
        for group, label, wall, _none in stamps("CreateDate", "ExifIFD"):
            if group == "ExifIFD" and (beside := offset_of("OffsetTimeDigitized")) is not None:
                return f"{label}+OffsetTimeDigitized", wall, beside, False
        if container is not None:
            return container[0], container[1], None, True
        for name, first in (
            ("CreateDate", "ExifIFD"),
            ("CreationDate", ""),
            ("CreationDateValue", ""),
        ):
            for group, label, wall, offset in stamps(name, first):
                if group != "QuickTime":
                    return label, wall, offset, False
        return None

    reading = chosen()
    if reading is None:
        return {}
    label, wall, offset, claims_utc = reading
    out: dict[str, Any] = {
        "captured_at": _as_utc(wall, offset),
        "captured_wall": wall,
        "captured_field": label,
    }
    if offset is not None:
        out["captured_offset"] = offset
    if claims_utc:
        out["captured_claims_utc"] = True
    if container is not None:
        out["captured_container"] = container[1]
    for _group, _label, gps_wall, gps_offset in stamps("GPSDateTime", "Composite"):
        out["captured_gps"] = _as_utc(gps_wall, gps_offset)
        break
    return out


def _fps_from_ratio(ratio: str) -> float | None:
    with contextlib.suppress(ValueError, ZeroDivisionError):
        num, _, den = ratio.partition("/")
        return round(float(num) / float(den or 1), 3)
    return None


def _ratio(text: Any) -> float | None:
    """'30000/1001' as a number, not rounded; None for '0/0' and the like."""
    if not isinstance(text, str):
        return None
    with contextlib.suppress(ValueError, ZeroDivisionError):
        num, _, den = text.partition("/")
        value = float(num) / float(den or 1)
        if 0 < value < float("inf"):
            return value
    return None


def frame_count_of(
    stream: dict[str, Any], container_start: Any = None
) -> tuple[int | None, str | None]:
    """The frames a container says its video stream holds, when that number
    is the length of the picture: `(count, None)`. `(None, None)` when the
    container keeps no count (Matroska, a transport stream). `(None, why)`
    when it gives one that is not kept; `why` is a sentence for a report.

    `stream` is one of ffprobe's streams and `container_start` its format's
    `start_time`. Both places that read a count go through here (the
    metadata stage, and ops/frame_counts.py for older files).

    A count is kept when that many frames at the stream's own average rate
    last as long as the stream does, give or take a frame and a half, and
    the picture starts where the file does. A camera's file passes, and so
    does an export whose sound runs past its picture: the stream's length is
    the picture's, where the container's covers the sound. What does not
    pass:

    - a file trimmed without re-encoding, whose table still lists the
      frames before the cut (615 listed, 600 shown);
    - a fragmented file, whose table lists its first fragment (30 of 600);
    - a picture that starts more than `LATE_START_S` into the file;
    - a number past `MAX_FRAME_COUNT`, or one with no stream length or rate
      to check it against.

    Cuts are held to the stored count (nle/fcp7.py). One that is not the
    picture's length would drop footage that is there, or point past the
    last frame; with none, a cut is held to the duration as it always was.
    """
    counted = _as_int(stream.get("nb_frames"))
    if counted is None or counted <= 0:
        return None, None
    if counted > MAX_FRAME_COUNT:
        return None, f"it lists {counted:,} frames, more than any recording holds"
    seconds = _as_float(stream.get("duration"))
    rate = _ratio(stream.get("avg_frame_rate")) or _ratio(stream.get("r_frame_rate"))
    if not seconds or seconds <= 0 or not rate:
        return (
            None,
            f"it lists {counted:,} frames and gives no picture length to check that against",
        )
    length = seconds * rate
    if abs(counted - length) > FRAME_COUNT_SLACK:
        return (
            None,
            f"it lists {counted:,} frames, and its picture is {round(length):,} frames long",
        )
    starts = _as_float(stream.get("start_time")) or 0.0
    late = starts - (_as_float(container_start) or 0.0)
    if late > LATE_START_S:
        return (
            None,
            f"it lists {counted:,} frames, and its picture starts {late:.1f} s into the file",
        )
    return counted, None


def probe_ffprobe(path: Path) -> dict[str, Any]:
    if shutil.which("ffprobe") is None:
        return {}
    data = _run_json_tool(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    if not isinstance(data, dict):
        return {}
    fields: dict[str, Any] = {}
    fmt = data.get("format", {})
    # KeyError, not just TypeError/ValueError: a container with no duration
    # in its format block raises straight past a suppressor that only lists the
    # conversion errors, which is exactly how four extractions died with a
    # traceback whose entire message was "'duration'".
    fields["duration_s"] = _as_float(fmt.get("duration"))
    fields["bitrate"] = _as_int(fmt.get("bit_rate"))
    created = fmt.get("tags", {}).get("creation_time")
    if isinstance(created, str):
        with contextlib.suppress(ValueError):
            stamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
            if _never_set(stamp.replace(tzinfo=None)):
                raise ValueError(created)  # no time at all, as `parse_stamp` has it
            offset = stamp.utcoffset()
            fields["captured_at"] = stamp if offset is not None else stamp.replace(tzinfo=UTC)
            fields["captured_wall"] = stamp.replace(tzinfo=None)
            fields["captured_field"] = "ffprobe:creation_time"
            if offset:
                fields["captured_offset"] = int(offset.total_seconds() // 60)
            elif offset is not None:
                # 'Z' is what the container says of every creation time,
                # not something this camera measured: a Canon writes its
                # wall clock here all the same (media/capture_time.py).
                fields["captured_claims_utc"] = True
                fields["captured_container"] = fields["captured_wall"]

    for stream in data.get("streams", []):
        codec_type = stream.get("codec_type")
        if codec_type == "video" and "video_codec" not in fields:
            fields["video_codec"] = stream.get("codec_name")
            fields["width"] = stream.get("width")
            fields["height"] = stream.get("height")
            rate = stream.get("avg_frame_rate") or stream.get("r_frame_rate") or ""
            if (fps := _fps_from_ratio(rate)) and fps > 0:
                fields["fps"] = fps
            # The container's own count of video frames (an MP4's sample
            # table), not duration times rate: that product lands a frame
            # short about half the time (DJI_0027: 5745 against 5746), and
            # the format's duration includes audio that can outlast the
            # picture. Matroska and transport streams do not say; None then.
            # Kept only where it is the picture's length (`frame_count_of`).
            counted, why_not = frame_count_of(stream, fmt.get("start_time"))
            if counted is not None:
                fields["frame_count"] = counted
            elif why_not:
                log.info("probe.frame_count_not_kept", reason=why_not)
        elif codec_type == "audio" and "audio_codec" not in fields:
            fields["audio_codec"] = stream.get("codec_name")
            fields["sample_rate"] = _as_int(stream.get("sample_rate"))
            fields["channels"] = stream.get("channels")
    return coerce_fields(fields)


def _as_float(value: Any) -> float | None:
    """A real number, or nothing.

    ExifTool emits the literal string `undef` for a tag it could not read, even
    under `-n`. Passed through untouched it reaches a FLOAT column and asyncpg
    refuses it — which is how 872 metadata extractions failed on this
    deployment, taking 230 assets with them. The assets then sat in
    `processing` for three days looking like work in flight.

    `inf` and `nan` are rejected for the same reason: Postgres will take them
    in a float column, and every consumer downstream then has to cope with a
    duration that is not a number.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    try:
        return int(number)
    except (OverflowError, ValueError):
        return None


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    # ExifTool's own sentinels for "no value", which are not names.
    if not text or text.lower() in ("undef", "unknown", "n/a"):
        return None
    return text


# field -> the coercion its column requires. Every value crossing this boundary
# comes from an external tool, so none of them is trusted to already have the
# right type. exiftool and ffprobe both emit strings, sentinels and occasional
# nonsense regardless of the flags they are given.
#
# (Do not start a comment line with "# type:" — Python treats that as a PEP 484
# type comment, and mypy reports the prose after it as a syntax error on a line
# that is visibly just a comment.)
_COERCE = {
    "duration_s": _as_float,
    "fps": _as_float,
    "focal_length_mm": _as_float,
    "aperture_f": _as_float,
    "gps_lat": _as_float,
    "gps_lon": _as_float,
    "width": _as_int,
    "height": _as_int,
    "sample_rate": _as_int,
    "channels": _as_int,
    "bitrate": _as_int,
    "orientation": _as_int,
    "frame_count": _as_int,
    "iso": _as_int,
    "camera_make": _as_str,
    "camera_model": _as_str,
    "lens": _as_str,
    "video_codec": _as_str,
    "audio_codec": _as_str,
    "shutter_speed": _as_str,
}


def coerce_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Force every probed field to the type its column accepts.

    Anything that will not coerce is dropped rather than defaulted: a missing
    aperture is honest, an aperture of 0.0 is a lie that will be believed.
    """
    out: dict[str, Any] = {}
    for key, value in fields.items():
        convert = _COERCE.get(key)
        cleaned = convert(value) if convert else value
        if cleaned is not None:
            out[key] = cleaned
    return out


_EXIF_FIELD_MAP = {
    "Make": "camera_make",
    "Model": "camera_model",
    # Sony names the camera in its XML block, not in Make and Model, on the
    # clips ExifTool reads it from. Used only when those two are absent.
    "DeviceManufacturer": "camera_make",
    "DeviceModelName": "camera_model",
    "LensModel": "lens",
    "LensID": "lens",
    "FocalLength": "focal_length_mm",
    "FNumber": "aperture_f",
    "ISO": "iso",
    "Orientation": "orientation",
    "GPSLatitude": "gps_lat",
    "GPSLongitude": "gps_lon",
    "ImageWidth": "width",
    "ImageHeight": "height",
}


# The second question asked of ExifTool: every time tag with the group it
# came from. The plain listing above it keeps one value per tag name, so a
# file with two CreateDates (the container's and an XMP one) shows only one,
# with no word on which. Whether a time is the container's is exactly what
# decides how far to trust it.
_TIME_ARGS = [
    "-json",
    "-n",
    "-G1",
    # As the file holds it. A user's ExifTool config can switch this on, and
    # a Canon's wall clock then comes back "converted" from UTC with this
    # machine's offset attached, which reads as something the file said.
    "-api",
    "QuickTimeUTC=0",
    "-time:all",
    "-CreationDateValue",  # Sony's, not in the time group
    "-Make",
    "-Model",
    "-DeviceManufacturer",
    "-DeviceModelName",
]


def probe_exiftool(path: Path) -> dict[str, Any]:
    if shutil.which("exiftool") is None:
        return {}
    records = _run_exiftool(
        ["exiftool", "-json", "-n", str(path), "-execute", *_TIME_ARGS, str(path)]
    )
    if records is None:
        return {}  # it did not run or did not finish; a second start would not either
    if not records:
        # An ExifTool too old for the second question still answers the
        # first. Its times then come without groups, which is enough to
        # read them and not enough to tell a container's from a camera's.
        data = _run_json_tool(["exiftool", "-json", "-n", str(path)])
        records = [data[0]] if isinstance(data, list) and data else []
    if not records or not records[0]:
        return {}
    raw = records[0]
    timed = records[1] if len(records) > 1 and records[1] else raw
    fields: dict[str, Any] = {}
    for exif_key, field in _EXIF_FIELD_MAP.items():
        value = raw.get(exif_key)
        if value is not None and field not in fields:
            fields[field] = value
    exposure = raw.get("ExposureTime")
    if isinstance(exposure, int | float) and exposure > 0:
        fields["shutter_speed"] = f"1/{round(1 / exposure)}" if exposure < 1 else f"{exposure:g}s"
    fields.update(capture_from_tags(timed))
    return coerce_fields(fields)


def read_capture(path: Path, media_type: str) -> dict[str, Any]:
    """Only what a file says about when it was shot and on which camera:
    the `CAPTURE_KEYS` and the camera's make and model, as `probe_media`
    would report them, without reading anything else.

    For going back over a catalogue (ops/fix_capture_times.py). It asks the
    same question of the same tools in the same order as the metadata stage,
    so a file read again is placed as it would be on a fresh ingest."""
    fields: dict[str, Any] = {}
    if shutil.which("exiftool") is not None:
        records = _run_exiftool(["exiftool", *_TIME_ARGS, str(path)])
        if records:
            named = _named(records[0])
            for tag, field in _EXIF_FIELD_MAP.items():
                if field in ("camera_make", "camera_model") and field not in fields:
                    values = [v for _group, v in named.get(tag, []) if _as_str(v)]
                    if values:
                        fields[field] = values[0]
            fields.update(capture_from_tags(records[0]))
    if "captured_at" not in fields and media_type in ("video", "audio"):
        probed = probe_ffprobe(path)
        fields.update({key: probed[key] for key in CAPTURE_KEYS if key in probed})
    return coerce_fields(fields)


def probe_pillow(path: Path) -> dict[str, Any]:
    try:
        from PIL import Image
    except ImportError:
        return {}
    try:
        with Image.open(path) as img:
            return {"width": img.width, "height": img.height}
    except Exception:
        # Never trust file contents: a corrupt/hostile image just yields nothing.
        return {}


def probe_media(path: Path, media_type: str) -> dict[str, Any]:
    """Merged metadata for one file. Later sources win only for keys the
    earlier ones didn't fill; EXIF beats container tags for capture fields."""
    fields: dict[str, Any] = {}
    if path.suffix.lower() == ".braw":
        from framefound.processing.braw import probe_braw

        fields.update(probe_braw(path))  # {} when the decoder isn't installed
    elif media_type in ("video", "audio"):
        fields.update(probe_ffprobe(path))
    else:
        fields.update(probe_pillow(path))
    exif = probe_exiftool(path)
    if "captured_at" in exif:
        # One reading of the clock, whole: ExifTool's replaces the
        # container's, never mixes with it.
        for key in CAPTURE_KEYS:
            fields.pop(key, None)
    for key, value in exif.items():
        if key in ("camera_make", "camera_model", "lens", *CAPTURE_KEYS) or key not in fields:
            fields[key] = value
    return fields
