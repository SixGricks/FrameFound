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
