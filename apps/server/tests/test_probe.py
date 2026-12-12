"""Probe helper tests (pure parsing; binary-dependent paths run on the VM)."""

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from framefound.processing.probe import _fps_from_ratio, _parse_capture_datetime, probe_pillow


def test_fps_ratio_parsing() -> None:
    assert _fps_from_ratio("30000/1001") == 29.97
    assert _fps_from_ratio("25/1") == 25.0
    assert _fps_from_ratio("0/0") is None
    assert _fps_from_ratio("garbage") is None


def test_exif_datetime_parsing() -> None:
    parsed = _parse_capture_datetime("2026:07:12 10:30:00")
    assert parsed == datetime(2026, 7, 12, 10, 30, tzinfo=UTC)
    assert _parse_capture_datetime("2026:07:12 10:30:00-04:00") is not None
    assert _parse_capture_datetime("not a date") is None


def test_probe_pillow_reads_dimensions(tmp_path: Path) -> None:
    pil = pytest.importorskip("PIL.Image")
    img_path = tmp_path / "img.png"
    pil.new("RGB", (320, 240)).save(img_path)
    assert probe_pillow(img_path) == {"width": 320, "height": 240}


def test_probe_pillow_tolerates_garbage(tmp_path: Path) -> None:
    pytest.importorskip("PIL.Image")
    bad = tmp_path / "bad.jpg"
    bad.write_bytes(b"this is not an image")
    assert probe_pillow(bad) == {}


# --- what external tools actually emit ------------------------------------
#
# 872 metadata extractions failed on the reference deployment with
# "invalid input for query argument $16: 'undef' (must be real number, not
# str)". ExifTool writes the literal string `undef` for a tag it could not
# read, even under -n, and it went straight into a FLOAT column. The 230
# assets involved then sat in `processing` for three days looking like work in
# flight.


def test_exiftools_undef_never_reaches_a_float_column() -> None:
    """The exact production failure, as a unit."""
    from framefound.processing.probe import coerce_fields

    assert "aperture_f" not in coerce_fields({"aperture_f": "undef"})


@pytest.mark.parametrize("junk", ["undef", "", "  ", "n/a", None, "not a number"])
def test_unusable_numbers_are_dropped_rather_than_defaulted(junk: object) -> None:
    """Dropped, not zeroed. A missing aperture is honest; an aperture of 0.0 is
    a lie that will be believed by everything downstream."""
    from framefound.processing.probe import coerce_fields

    assert coerce_fields({"aperture_f": junk}) == {}


@pytest.mark.parametrize("bad", ["inf", "-inf", "nan", float("inf"), float("nan")])
def test_infinities_and_nan_are_refused(bad: object) -> None:
    """Postgres will accept these in a float column, and then every consumer
    has to cope with a duration that is not a number."""
    from framefound.processing.probe import coerce_fields

    assert coerce_fields({"duration_s": bad}) == {}


def test_numbers_arriving_as_strings_are_kept() -> None:
    """ffprobe returns everything as a string; refusing those would throw away
    the metadata this whole stage exists to collect."""
    from framefound.processing.probe import coerce_fields

    out = coerce_fields({"duration_s": "12.5", "width": "1920", "bitrate": "48000000"})
    assert out == {"duration_s": 12.5, "width": 1920, "bitrate": 48000000}


def test_a_float_valued_integer_field_is_truncated_not_rejected() -> None:
    """ffprobe reports some integer fields as floats."""
    from framefound.processing.probe import coerce_fields

    assert coerce_fields({"width": 1920.0})["width"] == 1920


def test_booleans_are_not_numbers() -> None:
    """True would otherwise become 1 and silently pass as a real measurement."""
    from framefound.processing.probe import coerce_fields

    assert coerce_fields({"iso": True}) == {}


def test_string_sentinels_do_not_become_camera_names() -> None:
    from framefound.processing.probe import coerce_fields

    assert coerce_fields({"camera_make": "undef", "camera_model": "  "}) == {}


def test_unmapped_fields_pass_through_untouched() -> None:
    """captured_at is a datetime and has no coercion; it must survive."""
    from datetime import UTC, datetime

    from framefound.processing.probe import coerce_fields

    when = datetime(2026, 7, 31, tzinfo=UTC)
    assert coerce_fields({"captured_at": when})["captured_at"] == when


# --- when a file says it was shot ---------------------------------------------
#
# The probe reports what the file says and leaves the zone to
# media/capture_time.py (ADR-0025). Two things went wrong here before
# 2026-12: a time with no offset was stamped UTC, and a time with fractions
# of a second lost its offset, because the text was cut at the full stop.
#
# The tag listings below are what ExifTool 12.76 printed (`-json -n -G1`)
# for small files made for the purpose, except where a test says the shape
# comes from ExifTool's own tag tables: no Canon or Sony original was at
# hand when this was written.


def test_fractions_of_a_second_no_longer_take_the_offset_with_them() -> None:
    """'10:30:00.45-04:00' was cut at the full stop and stored as 10:30 UTC,
    four hours early: the form every camera that writes sub-seconds and an
    offset uses."""
    parsed = _parse_capture_datetime("2026:07:12 10:30:00.45-04:00")

    assert parsed == datetime(2026, 7, 12, 14, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("text", "wall", "offset"),
    [
        ("2026:12:10 09:20:15", datetime(2026, 12, 10, 9, 20, 15), None),
        ("2026:07:12 10:30:00.45-04:00", datetime(2026, 7, 12, 10, 30), -240),
        ("2026:07:12 10:30:00+0530", datetime(2026, 7, 12, 10, 30), 330),
        ("2026:07:12 14:30:01Z", datetime(2026, 7, 12, 14, 30, 1), 0),
        ("2026-12-10T09:20:15.000000Z", datetime(2026, 12, 10, 9, 20, 15), 0),
    ],
)
def test_a_time_is_read_as_its_digits_and_its_offset(
    text: str, wall: datetime, offset: int | None
) -> None:
    from framefound.processing.probe import parse_stamp

    assert parse_stamp(text) == (wall, offset)


@pytest.mark.parametrize(
    "junk", ["0000:00:00 00:00:00", "    :  :     :  :  ", "2026:07:12", 45, None]
)
def test_a_clock_that_was_never_set_is_no_time_at_all(junk: object) -> None:
    from framefound.processing.probe import parse_stamp

    assert parse_stamp(junk) is None


def test_a_canon_clips_container_time_is_reported_as_a_claim_not_a_fact() -> None:
    """The R8 writes its wall clock into the QuickTime creation time, which
    the format defines as UTC. The probe used to pass that on as UTC; it now
    says where the digits came from and that UTC is only the field's claim."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "SourceFile": "MVI_5218.MP4",
            "System:FileModifyDate": "2026:12:11 12:45:04+00:00",
            "QuickTime:CreateDate": "2026:12:10 09:20:15",
            "QuickTime:ModifyDate": "2026:12:10 09:20:15",
            "Track1:TrackCreateDate": "2026:12:10 09:20:15",
            "Track1:MediaCreateDate": "2026:12:10 09:20:15",
        }
    )

    assert read["captured_wall"] == datetime(2026, 12, 10, 9, 20, 15)
    assert read["captured_field"] == "QuickTime:CreateDate"
    assert read["captured_claims_utc"] is True
    assert "captured_offset" not in read
    # What the file claims, for callers that know nothing of zones: unchanged.
    assert read["captured_at"] == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)


def test_a_photograph_with_an_offset_tag_is_read_with_it() -> None:
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "IFD0:Make": "Canon",
            "ExifIFD:DateTimeOriginal": "2026:07:12 10:30:00",
            "ExifIFD:CreateDate": "2026:07:12 10:30:00",
            "ExifIFD:OffsetTime": "-04:00",
            "ExifIFD:OffsetTimeOriginal": "-04:00",
            "ExifIFD:SubSecTimeOriginal": 45,
            "Composite:SubSecDateTimeOriginal": "2026:07:12 10:30:00.45-04:00",
        }
    )

    assert read["captured_wall"] == datetime(2026, 7, 12, 10, 30)
    assert read["captured_offset"] == -240
    assert read["captured_at"] == datetime(2026, 7, 12, 14, 30, tzinfo=UTC)
    assert "captured_claims_utc" not in read


def test_a_photograph_with_no_offset_is_a_wall_clock_with_no_claim() -> None:
    """A drone still: EXIF gives the digits and nothing about a zone."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {"IFD0:Make": "DJI", "ExifIFD:DateTimeOriginal": "2026:12:10 10:02:11"}
    )

    assert read["captured_wall"] == datetime(2026, 12, 10, 10, 2, 11)
    assert read["captured_field"] == "ExifIFD:DateTimeOriginal"
    assert "captured_offset" not in read
    assert "captured_claims_utc" not in read


def test_an_exposure_time_that_repeats_the_containers_is_the_same_claim() -> None:
    """A clip can carry its start time twice, once as EXIF and once in the
    container. The same digits twice are one clock, and say nothing the
    container did not: a drone that writes UTC in both must not be moved
    five hours because one copy has an EXIF name. (No camera's clip that
    carries both was at hand; the shape is how ExifTool names the tags.)"""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:12:10 15:02:11",
            "QuickTime:CreateDate": "2026:12:10 15:02:13",
        }
    )

    assert read["captured_wall"] == datetime(2026, 12, 10, 15, 2, 11)
    assert read["captured_field"] == "ExifIFD:DateTimeOriginal"
    assert read["captured_claims_utc"] is True


def test_an_exposure_time_hours_from_the_containers_is_a_wall_clock() -> None:
    """Local time as EXIF and real UTC in the container: the EXIF digits
    are the wall clock, and the container's time is kept as a second
    opinion for the report. (The same caveat: a made-up listing.)"""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:12:10 10:02:11",
            "QuickTime:CreateDate": "2026:12:10 15:02:11",
        }
    )

    assert read["captured_wall"] == datetime(2026, 12, 10, 10, 2, 11)
    assert "captured_claims_utc" not in read
    assert read["captured_container"] == datetime(2026, 12, 10, 15, 2, 11)


def test_an_iphone_clip_is_read_from_the_tag_that_carries_its_offset() -> None:
    """Apple writes real UTC in the container and the local time with its
    offset beside it. The second is the one that says where the phone was."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "QuickTime:CreateDate": "2026:12:10 09:20:15",
            "Track1:MediaCreateDate": "2026:12:10 09:20:15",
            "Keys:CreationDate": "2026:12:10 04:20:15-05:00",
            "Keys:Make": "Apple",
        }
    )

    assert read["captured_field"] == "Keys:CreationDate"
    assert (read["captured_wall"], read["captured_offset"]) == (
        datetime(2026, 12, 10, 4, 20, 15),
        -300,
    )
    assert read["captured_at"] == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    # Kept beside it, so a report can check what this camera's container holds.
    assert read["captured_container"] == datetime(2026, 12, 10, 9, 20, 15)


def test_an_export_with_an_xmp_date_is_read_from_the_one_with_an_offset() -> None:
    """Two CreateDates in one file. ExifTool's plain listing shows one of
    them and does not say which, which is why the times are read with their
    groups."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "QuickTime:CreateDate": "2026:12:10 09:20:15",
            "XMP-xmp:CreateDate": "2026:12:10 15:03:22-05:00",
        }
    )

    assert read["captured_field"] == "XMP-xmp:CreateDate"
    assert read["captured_at"] == datetime(2026, 12, 10, 20, 3, 22, tzinfo=UTC)


def test_a_canon_time_zone_tag_is_minutes_from_utc() -> None:
    """Shape from ExifTool's Canon.pm (TimeInfo: TimeZone is int32s minutes
    under -n, and already includes daylight saving), not from an R8 file."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "QuickTime:CreateDate": "2026:12:10 09:20:15",
            "ExifIFD:DateTimeOriginal": "2026:12:10 09:20:15",
            "Canon:TimeZone": -300,
            "Canon:TimeZoneCity": 27,
            "Canon:DaylightSavings": 0,
        }
    )

    assert read["captured_field"] == "ExifIFD:DateTimeOriginal+Canon:TimeZone"
    assert read["captured_offset"] == -300
    assert read["captured_at"] == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)


def test_another_makers_time_zone_tag_is_not_read_as_canons() -> None:
    """Several makers have a tag called TimeZone, in different units."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {"ExifIFD:DateTimeOriginal": "2026:12:10 09:20:15", "Nikon:TimeZone": "+01:00"}
    )

    assert "captured_offset" not in read


def test_a_sony_clip_is_read_from_its_creation_date_value() -> None:
    """Shape as ExifTool names Sony's XML block (CreationDateValue, with an
    offset), from its documentation, not from a Sony file."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "QuickTime:CreateDate": "2026:12:10 14:20:15",
            "XML:CreationDateValue": "2026:12:10 09:20:15-05:00",
            "XML:DeviceManufacturer": "Sony",
        }
    )

    assert read["captured_field"] == "XML:CreationDateValue"
    assert read["captured_at"] == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)


def test_a_files_modification_time_is_never_its_capture_time() -> None:
    from framefound.processing.probe import capture_from_tags

    assert capture_from_tags({"System:FileModifyDate": "2026:12:11 12:45:04+00:00"}) == {}
    assert capture_from_tags({"QuickTime:CreateDate": "0000:00:00 00:00:00"}) == {}


def test_gps_time_is_kept_as_a_second_opinion() -> None:
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:07:12 10:30:00",
            "Composite:GPSDateTime": "2026:07:12 14:30:01Z",
        }
    )

    assert read["captured_gps"] == datetime(2026, 7, 12, 14, 30, 1, tzinfo=UTC)


def test_exiftools_reading_replaces_the_containers_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wall clock from one tool beside a claim from the other would
    describe a moment neither of them reported."""
    from framefound.processing import probe

    wall = datetime(2026, 12, 10, 4, 20, 15)
    monkeypatch.setattr(
        probe,
        "probe_ffprobe",
        lambda _p: {
            "duration_s": 12.0,
            "captured_at": datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC),
            "captured_wall": datetime(2026, 12, 10, 9, 20, 15),
            "captured_field": "ffprobe:creation_time",
            "captured_claims_utc": True,
        },
    )
    monkeypatch.setattr(
        probe,
        "probe_exiftool",
        lambda _p: {
            "captured_at": datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC),
            "captured_wall": wall,
            "captured_offset": -300,
            "captured_field": "Keys:CreationDate",
        },
    )

    fields = probe.probe_media(Path("clip.mov"), "video")

    assert fields["captured_field"] == "Keys:CreationDate"
    assert fields["captured_wall"] == wall
    assert "captured_claims_utc" not in fields
    assert fields["duration_s"] == 12.0


# --- the same, through the real tools -------------------------------------------

needs_exiftool = pytest.mark.skipif(shutil.which("exiftool") is None, reason="needs exiftool")
needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)


def _exiftool_write(path: Path, *tags: str) -> None:
    subprocess.run(  # noqa: S603 - fixed binary, argv form
        ["exiftool", "-q", "-overwrite_original", *tags, str(path)],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=60,
    )


def _clip_with_creation_time(path: Path, stamp: str) -> None:
    subprocess.run(  # noqa: S603 - fixed binary, argv form
        [  # noqa: S607
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30",
            "-t", "0.5", "-pix_fmt", "yuv420p", "-metadata", f"creation_time={stamp}", str(path),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )  # fmt: skip


@needs_exiftool
def test_a_real_photograph_keeps_its_offset_and_its_other_fields(tmp_path: Path) -> None:
    """Asking ExifTool a second question in the same run must not change
    the answers to the first: the signed longitude is one of them."""
    from framefound.processing.probe import probe_media, read_capture

    pil = pytest.importorskip("PIL.Image")
    photo = tmp_path / "IMG_0001.jpg"
    pil.new("RGB", (64, 48), (90, 120, 60)).save(photo)
    _exiftool_write(
        photo,
        "-Make=Apple",
        "-Model=iPhone 15 Pro",
        "-DateTimeOriginal=2026:07:12 10:30:00",
        "-SubSecTimeOriginal=45",
        "-OffsetTimeOriginal=-04:00",
        "-GPSLatitude=40.0",
        "-GPSLatitudeRef=N",
        "-GPSLongitude=75.86",
        "-GPSLongitudeRef=W",
        "-GPSDateStamp=2026:07:12",
        "-GPSTimeStamp=14:30:01",
    )

    fields = probe_media(photo, "image")

    assert fields["captured_at"] == datetime(2026, 7, 12, 14, 30, tzinfo=UTC)
    assert fields["captured_wall"] == datetime(2026, 7, 12, 10, 30)
    assert fields["captured_offset"] == -240
    assert fields["captured_gps"] == datetime(2026, 7, 12, 14, 30, 1, tzinfo=UTC)
    assert (fields["camera_make"], fields["camera_model"]) == ("Apple", "iPhone 15 Pro")
    assert fields["gps_lon"] == -75.86
    assert (fields["width"], fields["height"]) == (64, 48)
    again = read_capture(photo, "image")
    assert {k: v for k, v in fields.items() if k.startswith("captured_")} == {
        k: v for k, v in again.items() if k.startswith("captured_")
    }
    assert again["camera_model"] == "iPhone 15 Pro"


@needs_exiftool
@needs_ffmpeg
def test_a_real_clips_container_time_is_read_as_a_claim(tmp_path: Path) -> None:
    from framefound.processing.probe import probe_media, read_capture

    clip = tmp_path / "MVI_5218.MP4"
    _clip_with_creation_time(clip, "2026-12-10T09:20:15.000000Z")

    fields = probe_media(clip, "video")

    assert fields["captured_wall"] == datetime(2026, 12, 10, 9, 20, 15)
    assert fields["captured_field"] == "QuickTime:CreateDate"
    assert fields["captured_claims_utc"] is True
    assert fields["captured_at"] == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    assert fields["frame_count"] == 15
    assert read_capture(clip, "video")["captured_claims_utc"] is True


@needs_ffmpeg
def test_without_exiftool_the_containers_time_is_still_only_a_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ffprobe prints the creation time with a Z. That Z is the format
    speaking, not the camera."""
    from framefound.processing import probe

    clip = tmp_path / "MVI_5218.MP4"
    _clip_with_creation_time(clip, "2026-12-10T09:20:15.000000Z")
    monkeypatch.setattr(probe, "probe_exiftool", lambda _p: {})

    fields = probe.probe_media(clip, "video")

    assert fields["captured_field"] == "ffprobe:creation_time"
    assert fields["captured_wall"] == datetime(2026, 12, 10, 9, 20, 15)
    assert fields["captured_claims_utc"] is True
    assert "captured_offset" not in fields


# --- the frame count a container gives ------------------------------------------
#
# Review of 2026-12. The count a container states was kept whatever it was.
# A file trimmed without re-encoding lists 615 frames and shows 600; a
# fragmented file lists the 30 of its first fragment; a damaged table can
# say 2,415,919,104, which the INTEGER column refuses on PostgreSQL, and
# that failed the clip's whole metadata stage. The count is now kept only
# where counting that many frames from the start of the file ends where the
# video stream itself ends.


def _video_stream(nb_frames: object, seconds: object, **more: object) -> dict[str, object]:
    return {
        "codec_type": "video",
        "codec_name": "h264",
        "width": 1920,
        "height": 1080,
        "avg_frame_rate": "30000/1001",
        "r_frame_rate": "30000/1001",
        "start_time": "0.000000",
        "duration": seconds,
        "nb_frames": nb_frames,
        **more,
    }


def _probed(
    monkeypatch: pytest.MonkeyPatch, stream: dict[str, object], container_s: str = "30.030000"
) -> dict[str, object]:
    """What probe_ffprobe makes of an answer from ffprobe, without ffprobe."""
    from framefound.processing import probe

    answer = {
        "format": {"duration": container_s, "start_time": "0.000000"},
        "streams": [stream, {"codec_type": "audio", "codec_name": "aac", "channels": 2}],
    }
    monkeypatch.setattr(probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(probe, "_run_json_tool", lambda _argv: answer)
    return probe.probe_ffprobe(Path("clip.mp4"))


def test_a_count_that_matches_the_picture_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """DJI_0027 as ffprobe reports it, and an export whose music runs a
    second and a half past its 900 frames: the picture's own length is what
    the count is checked against, not the container's."""
    drone = _video_stream(
        "5746", "95.862433", avg_frame_rate="60000/1001", r_frame_rate="60000/1001"
    )
    assert _probed(monkeypatch, drone, "95.862433")["frame_count"] == 5746

    export = _probed(monkeypatch, _video_stream("900", "30.030000"), "31.500000")
    assert export["frame_count"] == 900
    assert export["duration_s"] == 31.5

    # Frames stored out of order with no edit list: the first one shown is
    # two frames in, and the sound starts at nought. All 90 are there.
    reordered = _video_stream("90", "3.003000", start_time="0.066733")
    assert _probed(monkeypatch, reordered, "3.069733")["frame_count"] == 90


@pytest.mark.parametrize(
    ("stream", "what"),
    [
        (_video_stream("615", "20.030000"), "trimmed without re-encoding: 600 are shown"),
        (
            _video_stream("30", "20.021354", avg_frame_rate="1152000/38441", r_frame_rate="30/1"),
            "fragmented: the table lists its first fragment",
        ),
        (_video_stream("90", "3.003000", start_time="2.000000"), "the picture starts 2 s in"),
        (_video_stream("900", None), "no length to check the count against"),
        (_video_stream("900", "30.030000", avg_frame_rate="0/0", r_frame_rate="0/0"), "no rate"),
        (_video_stream("N/A", "30.030000"), "the container keeps no count"),
        (_video_stream("0", "30.030000"), "nothing counted"),
        (_video_stream("-5", "30.030000"), "not a count"),
    ],
    ids=["trimmed", "fragmented", "late start", "no length", "no rate", "N/A", "zero", "negative"],
)
def test_a_count_that_is_not_the_pictures_length_is_not_kept(
    monkeypatch: pytest.MonkeyPatch, stream: dict[str, object], what: str
) -> None:
    fields = _probed(monkeypatch, stream)
    assert "frame_count" not in fields, what
    # The rest of what the file says is still read.
    assert fields["video_codec"] == "h264" and fields["duration_s"] == 30.03


def test_a_count_the_column_cannot_hold_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """assets.frame_count is a 32-bit INTEGER. SQLite stores any number, so
    only the value can show this: PostgreSQL refused 2,415,919,104 and the
    clip ended `metadata_failed` with none of its other fields stored."""
    from framefound.processing import probe

    assert probe.MAX_FRAME_COUNT == 2_147_483_647

    def says(count: int) -> dict[str, object]:
        seconds = repr(count / 30)  # a picture that really would be that long
        stream = _video_stream(str(count), seconds, avg_frame_rate="30/1", r_frame_rate="30/1")
        return _probed(monkeypatch, stream, seconds)

    assert says(2_147_483_647)["frame_count"] == 2_147_483_647
    assert "frame_count" not in says(2_147_483_648)
    # The file the review made: 15 frames whose table says 0x90000000.
    odd = _video_stream("2415919104", "0.500000", avg_frame_rate="30/1", r_frame_rate="30/1")
    fields = _probed(monkeypatch, odd, "0.500000")
    assert "frame_count" not in fields
    assert (fields["duration_s"], fields["fps"]) == (0.5, 30.0)


def test_why_a_count_is_not_kept_is_said_in_words() -> None:
    """The maintenance tool names each such file with this sentence."""
    from framefound.processing.probe import frame_count_of

    assert frame_count_of(_video_stream("900", "30.030000")) == (900, None)
    assert frame_count_of(_video_stream("N/A", "30.030000")) == (None, None)
    assert frame_count_of(_video_stream("615", "20.030000")) == (
        None,
        "it lists 615 frames, and its picture is 600 frames long",
    )
    assert frame_count_of(_video_stream("90", "3.003000", start_time="2.000000")) == (
        None,
        "it lists 90 frames, and its picture starts 2.0 s into the file",
    )
    # Late is measured from where the file starts, and a few frames are not
    # late: an encoder that reorders frames shows its first one that far in.
    late = _video_stream("90", "3.003000", start_time="2.000000")
    assert frame_count_of(late, "2.000000") == (90, None)
    assert frame_count_of(_video_stream("90", "3.003000", start_time="0.066733")) == (90, None)
    assert frame_count_of(_video_stream("90", "3.003000", start_time="0.500000")) == (90, None)
    assert frame_count_of(_video_stream("90", "3.003000", start_time="0.534000"))[0] is None
    assert frame_count_of(_video_stream("2415919104", "0.500000")) == (
        None,
        "it lists 2,415,919,104 frames, more than any recording holds",
    )
    assert frame_count_of(_video_stream("900", None)) == (
        None,
        "it lists 900 frames and gives no picture length to check that against",
    )


def _generated(path: Path, *args: str) -> Path:
    subprocess.run(  # noqa: S603 - fixed binary, argv form
        ["ffmpeg", "-v", "error", "-y", *args, str(path)],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=120,
    )
    return path


# 90 frames of 29.97 with a keyframe every 30 and no reordering, and sound
# that lasts a second and a half longer.
_PICTURE = ("-f", "lavfi", "-t", "3.003", "-i", "testsrc2=size=160x90:rate=30000/1001")
_SOUND = ("-f", "lavfi", "-t", "4.5", "-i", "sine=frequency=440:sample_rate=48000")
_ENCODED = ("-pix_fmt", "yuv420p", "-c:v", "libx264", "-g", "30", "-bf", "0")


@needs_ffmpeg
def test_ffprobe_gives_a_generated_clip_its_frame_count(tmp_path: Path) -> None:
    """Needs only ffmpeg. The one assertion that the probe returns a count
    at all sat in a test that also needs ExifTool."""
    from framefound.processing.probe import probe_ffprobe

    clip = _generated(tmp_path / "fifteen.mp4", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30",
                      "-frames:v", "15", "-pix_fmt", "yuv420p")  # fmt: skip
    fields = probe_ffprobe(clip)
    assert (fields["frame_count"], fields["fps"], fields["duration_s"]) == (15, 30.0, 0.5)

    voice = _generated(tmp_path / "voice.m4a", *_SOUND, "-c:a", "aac")
    heard = probe_ffprobe(voice)
    assert heard["audio_codec"] == "aac" and "frame_count" not in heard


@needs_ffmpeg
def test_real_files_keep_a_count_only_where_it_is_the_pictures_length(tmp_path: Path) -> None:
    """The three files of the review, made small: sound that runs a second
    and a half past the picture (the count stands), a trim that copies the
    stream from the keyframe before the cut (45 listed, 30 shown), and a
    fragmented file (the 30 of its first fragment listed, 90 there)."""
    from framefound.processing.probe import probe_ffprobe

    source = _generated(tmp_path / "source.mp4", *_PICTURE, *_ENCODED)
    assert probe_ffprobe(source)["frame_count"] == 90

    with_tail = _generated(tmp_path / "tail.mp4", *_PICTURE, *_SOUND, *_ENCODED, "-c:a", "aac")
    fields = probe_ffprobe(with_tail)
    assert fields["frame_count"] == 90
    assert fields["duration_s"] == pytest.approx(4.5, abs=0.05)  # the picture is 3.003 s

    trimmed = _generated(tmp_path / "trimmed.mp4", "-ss", "1.5", "-i", str(source), "-c", "copy",
                         "-t", "1")  # fmt: skip
    assert "frame_count" not in probe_ffprobe(trimmed)

    fragmented = _generated(tmp_path / "fragmented.mp4", "-i", str(source), "-c", "copy",
                            "-movflags", "frag_keyframe")  # fmt: skip
    assert "frame_count" not in probe_ffprobe(fragmented)

    # Frames stored out of order and no edit list: the picture's first
    # frame is two frames into the file. That is not a late start.
    out_of_order = ("-pix_fmt", "yuv420p", "-c:v", "libx264", "-bf", "2", "-use_editlist", "0")
    reordered = _generated(tmp_path / "reordered.mp4", *_PICTURE, *_SOUND, *out_of_order)
    assert probe_ffprobe(reordered)["frame_count"] == 90


# --- review of the capture times, 2026-12 ----------------------------------------
#
# What the review of ADR-0025's first cut found in how a time is read.


def test_an_avchd_summer_time_keeps_its_offset_past_the_dst_suffix() -> None:
    """ExifTool prints an AVCHD time shot in daylight saving as
    '…-04:00 DST'. The suffix made the whole value unreadable, and a
    transport stream has no container time to fall back on: every summer
    clip from such a camera was catalogued with no capture time at all."""
    from framefound.processing.probe import capture_from_tags, parse_stamp

    assert parse_stamp("2012:07:12 10:25:11-04:00 DST") == (datetime(2012, 7, 12, 10, 25, 11), -240)

    summer = capture_from_tags({"H264:DateTimeOriginal": "2012:07:12 10:25:11-04:00 DST"})
    winter = capture_from_tags({"H264:DateTimeOriginal": "2012:12:12 10:25:11-05:00"})

    # The offset as printed already includes the daylight-saving hour.
    assert summer["captured_at"] == datetime(2012, 7, 12, 14, 25, 11, tzinfo=UTC)
    assert summer["captured_wall"] == datetime(2012, 7, 12, 10, 25, 11)
    assert summer["captured_offset"] == -240
    assert summer["captured_field"] == "H264:DateTimeOriginal"
    assert winter["captured_at"] == datetime(2012, 12, 12, 15, 25, 11, tzinfo=UTC)
    assert winter["captured_offset"] == -300


@pytest.mark.parametrize(
    "tags",
    [
        {"ExifIFD:DateTimeOriginal": "9999:12:31 23:59:59"},
        {"ExifIFD:DateTimeOriginal": "0001:01:01 00:00:00"},
        {
            "ExifIFD:DateTimeOriginal": "0001:01:01 00:00:00",
            "ExifIFD:OffsetTimeOriginal": "+05:30",
        },
        {
            "ExifIFD:DateTimeOriginal": "9999:12:31 23:59:59",
            "ExifIFD:OffsetTimeOriginal": "-05:00",
        },
        {"QuickTime:CreateDate": "9999:12:31 23:59:59"},
        {"XMP-xmp:CreateDate": "0001:01:02 12:00:00+14:00"},
    ],
)
def test_a_date_at_the_edge_of_the_calendar_is_a_clock_never_set(tags: dict[str, str]) -> None:
    """0001:01:01 is what some software writes for no date, and 9999:12:31
    the same at the other end. An offset or a zone applied to either steps
    off the calendar: the metadata stage failed for the file, and one such
    file stopped a whole `fix_capture_times` run."""
    from framefound.processing.probe import capture_from_tags, parse_stamp

    assert capture_from_tags(tags) == {}
    assert all(parse_stamp(value) is None for value in tags.values() if " " in value)


def test_a_date_near_the_edge_but_not_at_it_is_still_read() -> None:
    from framefound.processing.probe import parse_stamp

    assert parse_stamp("0001:01:03 00:00:00") == (datetime(1, 1, 3), None)
    assert parse_stamp("9999:12:29 23:59:59") == (datetime(9999, 12, 29, 23, 59, 59), None)


@pytest.mark.parametrize(
    "created",
    ["9999-12-31T23:59:59.000000Z", "0001-01-01T00:00:00.000000Z", "0001-01-01T00:00:00+05:30"],
)
def test_a_containers_time_at_the_edge_of_the_calendar_is_not_read(
    monkeypatch: pytest.MonkeyPatch, created: str
) -> None:
    """ffprobe's creation time does not pass through `parse_stamp`; it gets
    the same check."""
    from framefound.processing import probe

    answer = {
        "format": {"duration": "1.0", "tags": {"creation_time": created}},
        "streams": [],
    }
    monkeypatch.setattr(probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(probe, "_run_json_tool", lambda _argv: answer)

    fields = probe.probe_ffprobe(Path("clip.mp4"))

    assert fields == {"duration_s": 1.0}


def test_a_containers_ordinary_time_is_still_read_without_exiftool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from framefound.processing import probe

    answer = {
        "format": {"duration": "1.0", "tags": {"creation_time": "2026-12-10T09:20:15.000000Z"}},
        "streams": [],
    }
    monkeypatch.setattr(probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(probe, "_run_json_tool", lambda _argv: answer)

    fields = probe.probe_ffprobe(Path("clip.mp4"))

    assert fields["captured_wall"] == datetime(2026, 12, 10, 9, 20, 15)
    assert fields["captured_claims_utc"] is True


def _exiftool_starts(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> list[tuple[list[str], float | None]]:
    """Stand in for every process the probe starts: each call is noted, and
    `answer` is raised if it is an exception, else returned."""
    from framefound.processing import probe

    started: list[tuple[list[str], float | None]] = []

    def run(argv: list[str], **kwargs: object) -> object:
        timeout = kwargs.get("timeout")
        started.append((argv, timeout if isinstance(timeout, int | float) else None))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(probe.subprocess, "run", run)
    return started


def test_an_exiftool_that_hangs_is_waited_for_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file that makes ExifTool hang was given a second ExifTool, the
    one kept for versions too old for the time question: two minutes on a
    stalled share where one was the limit."""
    from framefound.processing import probe

    started = _exiftool_starts(monkeypatch, subprocess.TimeoutExpired(["exiftool"], 60))

    assert probe.probe_exiftool(Path("stalled.mp4")) == {}

    assert [argv[0] for argv, _timeout in started] == ["exiftool"]
    assert sum(timeout or 0 for _argv, timeout in started) == probe.SUBPROCESS_TIMEOUT_S


def test_an_exiftool_that_cannot_start_is_not_tried_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    from framefound.processing import probe

    started = _exiftool_starts(monkeypatch, OSError("exec format error"))

    assert probe.probe_exiftool(Path("clip.mp4")) == {}
    assert probe.read_capture(Path("photo.jpg"), "image") == {}

    assert len(started) == 2  # one for each question asked, none repeated


def test_an_exiftool_too_old_for_the_time_question_is_still_asked_the_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reason the second start exists: an ExifTool that refuses the
    two-question run exits with an error, and the plain listing is then
    asked for on its own. That stays."""
    from framefound.processing import probe

    refused = subprocess.CompletedProcess(["exiftool"], 1, stdout=b"", stderr=b"")
    started = _exiftool_starts(monkeypatch, refused)

    assert probe.probe_exiftool(Path("clip.mp4")) == {}

    assert len(started) == 2
    assert "-execute" in started[0][0]
    assert "-execute" not in started[1][0]


def test_a_containers_time_is_read_before_a_create_date_with_no_offset() -> None:
    """An export with both: QuickTime's creation time, and an XMP
    CreateDate with no offset. The container's is the one read, as a claim
    of UTC. Before 2026-12 the XMP digits were stored as UTC, so this file
    can move on a re-read in a library with no zone set (ADR-0025 says so).
    The order is deliberate; this pins it."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "QuickTime:CreateDate": "2026:12:10 20:03:22",
            "XMP-xmp:CreateDate": "2026:12:10 15:03:22",
        }
    )

    assert read["captured_field"] == "QuickTime:CreateDate"
    assert read["captured_claims_utc"] is True
    assert read["captured_wall"] == datetime(2026, 12, 10, 20, 3, 22)
    assert read["captured_at"] == datetime(2026, 12, 10, 20, 3, 22, tzinfo=UTC)


def test_an_offset_on_the_xmp_copy_of_the_exposure_time_is_used() -> None:
    """The same exposure time written twice, and only the XMP copy says
    its offset. The EXIF copy was read first and the offset never looked
    at: a still shot in Los Angeles was placed by a New York library's
    zone, three hours early."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:07:10 10:00:00",
            "XMP-exif:DateTimeOriginal": "2026:07:10 10:00:00-07:00",
        }
    )

    assert read["captured_offset"] == -420
    assert read["captured_field"] == "XMP-exif:DateTimeOriginal"
    assert read["captured_wall"] == datetime(2026, 7, 10, 10, 0)
    assert read["captured_at"] == datetime(2026, 7, 10, 17, 0, tzinfo=UTC)


def test_an_xmp_copy_with_other_digits_does_not_lend_its_offset() -> None:
    """A second time that differs is a different statement (an edit, a
    conversion), not the same moment with its zone: the EXIF reading stays
    as it was."""
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:07:10 10:00:00",
            "XMP-exif:DateTimeOriginal": "2026:07:10 17:00:00-07:00",
        }
    )

    assert read["captured_field"] == "ExifIFD:DateTimeOriginal"
    assert "captured_offset" not in read
    assert read["captured_wall"] == datetime(2026, 7, 10, 10, 0)


def test_an_offset_tag_beside_the_exif_time_still_comes_first() -> None:
    from framefound.processing.probe import capture_from_tags

    read = capture_from_tags(
        {
            "ExifIFD:DateTimeOriginal": "2026:07:10 10:00:00",
            "ExifIFD:OffsetTimeOriginal": "-04:00",
            "XMP-exif:DateTimeOriginal": "2026:07:10 10:00:00-07:00",
        }
    )

    assert read["captured_offset"] == -240
    assert read["captured_field"] == "ExifIFD:DateTimeOriginal+OffsetTimeOriginal"


@needs_exiftool
def test_a_real_still_with_its_offset_only_in_xmp_is_read_with_it(tmp_path: Path) -> None:
    from framefound.processing.probe import probe_media, read_capture

    pil = pytest.importorskip("PIL.Image")
    photo = tmp_path / "IMG_0002.jpg"
    pil.new("RGB", (64, 48), (90, 120, 60)).save(photo)
    _exiftool_write(
        photo,
        "-ExifIFD:DateTimeOriginal=2026:07:10 10:00:00",
        "-XMP-exif:DateTimeOriginal=2026:07:10 10:00:00-07:00",
    )

    for fields in (probe_media(photo, "image"), read_capture(photo, "image")):
        assert fields["captured_offset"] == -420
        assert fields["captured_at"] == datetime(2026, 7, 10, 17, 0, tzinfo=UTC)


@needs_exiftool
def test_a_real_still_dated_at_the_edge_of_the_calendar_has_no_time(tmp_path: Path) -> None:
    from framefound.processing.probe import probe_media, read_capture

    pil = pytest.importorskip("PIL.Image")
    photo = tmp_path / "unset.jpg"
    pil.new("RGB", (64, 48), (90, 120, 60)).save(photo)
    _exiftool_write(photo, "-DateTimeOriginal=0001:01:01 00:00:00", "-OffsetTimeOriginal=+05:30")

    fields = probe_media(photo, "image")

    assert not [key for key in fields if key.startswith("captured_")]
    assert (fields["width"], fields["height"]) == (64, 48)
    assert read_capture(photo, "image") == {}


@needs_exiftool
@needs_ffmpeg
def test_a_real_export_with_an_xmp_date_is_read_from_its_container(tmp_path: Path) -> None:
    from framefound.processing.probe import probe_media

    clip = tmp_path / "export.mp4"
    _clip_with_creation_time(clip, "2026-12-10T20:03:22.000000Z")
    _exiftool_write(clip, "-XMP-xmp:CreateDate=2026:12:10 15:03:22")

    fields = probe_media(clip, "video")

    assert fields["captured_field"] == "QuickTime:CreateDate"
    assert fields["captured_claims_utc"] is True
    assert fields["captured_wall"] == datetime(2026, 12, 10, 20, 3, 22)
