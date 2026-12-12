"""Which zone a camera's clock was in (media/capture_time.py, ADR-0025).

Written for 2026-12-10: a day at three golf courses with a Canon EOS R8 and
a DJI drone. The Canon writes the time on its own clock into a field the
container defines as UTC, and it was stored as UTC. MVI_5218, shot at 9:20
in the morning at Coatesville, read 09:20 UTC: the sun 31 degrees under the
horizon and the light "night". Every Canon clip of the day sorted five hours
ahead of the drone clips shot beside it.

The coordinates are the ones used to sort that day's files.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Library
from framefound.media import capture_time
from framefound.media.capture_time import Reading, place
from framefound.media.sun import light_class, sun_position

NEW_YORK = "America/New_York"
COATESVILLE = (40.000328, -75.860016)
LEHIGH = (40.5513742, -75.5132048)
METEDECONK = (40.1593276, -74.3369488)
R8 = "Canon EOS R8"


def _container(wall: datetime) -> Reading:
    """A time read from a video's container, which claims it is UTC."""
    return Reading(wall=wall, claims_utc=True, field="QuickTime:CreateDate")


def _light(when: datetime, place_: tuple[float, float]) -> str:
    return light_class(sun_position(when, place_[0], place_[1])[0])


# --- the day it went wrong -----------------------------------------------------


def test_a_canon_clip_shot_at_920_at_coatesville_is_morning_light_not_night() -> None:
    """MVI_5218 read 2026-12-10T09:20:15Z, five hours before it was shot,
    and its light came out as night."""
    wall = datetime(2026, 12, 10, 9, 20, 15)
    assert _light(wall.replace(tzinfo=UTC), COATESVILLE) == "night"  # as it was stored

    placed = place(_container(wall), camera=R8, folder="To Sort", time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert placed.rule == "zone:America/New_York"
    assert _light(placed.when, COATESVILLE) == "low sun"


def test_a_canon_clip_shot_at_415_at_metedeconk_is_evening_light_not_midday() -> None:
    """MVI_5249 read 16:15Z, which is 11:15 in the morning there: "mid sun"
    on an interview shot forty minutes before sunset."""
    wall = datetime(2026, 12, 10, 16, 15, 0)
    assert _light(wall.replace(tzinfo=UTC), METEDECONK) == "mid sun"  # as it was stored

    placed = place(_container(wall), camera=R8, folder="To Sort", time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 12, 10, 21, 15, 0, tzinfo=UTC)
    assert _light(placed.when, METEDECONK) in ("golden hour", "low sun")


@pytest.mark.parametrize("course", [COATESVILLE, LEHIGH, METEDECONK])
def test_no_canon_clip_of_that_working_day_says_night(course: tuple[float, float]) -> None:
    """Every Canon clip of the day had the wrong light class, and the ones
    from before ten in the morning said night."""
    wall = datetime(2026, 12, 10, 8, 0)
    while wall <= datetime(2026, 12, 10, 16, 30):
        placed = place(_container(wall), camera=R8, time_zone=NEW_YORK)
        assert _light(placed.when, course) != "night", wall
        wall += timedelta(minutes=5)


# --- the zone ------------------------------------------------------------------


def test_a_july_clip_is_four_hours_from_utc_and_a_december_one_five() -> None:
    """One fixed offset for a library would be wrong for half of every
    year: the zone carries its own daylight saving."""
    july = place(_container(datetime(2026, 7, 10, 9, 0)), camera=R8, time_zone=NEW_YORK)
    december = place(_container(datetime(2026, 12, 10, 9, 0)), camera=R8, time_zone=NEW_YORK)

    assert july.when == datetime(2026, 7, 10, 13, 0, tzinfo=UTC)
    assert december.when == datetime(2026, 12, 10, 14, 0, tzinfo=UTC)


def test_the_hour_that_happens_twice_is_read_as_its_first_pass() -> None:
    """On the night the clocks go back, 01:30 happens twice and nothing in
    the digits says which. The first (daylight time) is taken, every time,
    so the same file never lands in two places."""
    placed = place(Reading(datetime(2026, 11, 1, 1, 30)), camera=R8, time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)  # 01:30 EDT


def test_the_hour_that_never_happens_is_read_as_a_clock_not_yet_put_forward() -> None:
    """02:30 on the night the clocks go forward does not exist. A camera
    showing it is still on standard time, so that is how it is read; it
    must not fail, and it must not land an hour early."""
    placed = place(Reading(datetime(2026, 3, 8, 2, 30)), camera=R8, time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)  # 02:30 EST = 03:30 EDT


def test_a_folder_shot_elsewhere_is_read_in_its_own_zone() -> None:
    """A trip to another zone is one folder, not a reason to move the
    whole library's clock."""
    rules = {"folders": {"Trips/Scotland 2027": "Europe/London", "Trips": "America/Chicago"}}
    wall = datetime(2027, 6, 1, 12, 0)

    def placed(folder: str) -> capture_time.Placed:
        return place(Reading(wall), camera=R8, folder=folder, time_zone=NEW_YORK, rules=rules)

    deep = placed("Trips/Scotland 2027/Day 2/Drone")
    assert deep.rule == "folder:Europe/London"
    assert deep.when == datetime(2027, 6, 1, 11, 0, tzinfo=UTC)
    assert placed("trips/scotland 2027").rule == "folder:Europe/London"  # as typed, any case
    assert placed("Trips/Texas").rule == "folder:America/Chicago"  # the nearest one above
    assert placed("Trips/Scotland 2027 extras").rule == "folder:America/Chicago"  # whole names
    assert placed("Coatesville/2027/Drone").rule == "zone:America/New_York"


def test_a_library_with_no_zone_reads_exactly_as_it_always_did() -> None:
    """Nothing may move in a library until someone has said where its
    cameras' clocks are set. The digits stand as UTC, and the rule says so,
    so they can be found and placed once a zone is given."""
    wall = datetime(2026, 12, 10, 9, 20, 15)
    for reading in (_container(wall), Reading(wall, field="ExifIFD:DateTimeOriginal")):
        placed = place(reading, camera=R8, folder="To Sort", time_zone=None, rules={})
        assert placed.when == wall.replace(tzinfo=UTC)
        assert placed.rule == "no-zone"


def test_a_zone_this_machine_cannot_load_is_treated_as_not_set() -> None:
    """A bad zone name must not stop a file being catalogued."""
    wall = datetime(2026, 12, 10, 9, 20, 15)

    placed = place(_container(wall), camera=R8, time_zone="America/Coatesville")

    assert (placed.when, placed.rule) == (wall.replace(tzinfo=UTC), "no-zone")


# --- what the file says, and which camera wrote it ---------------------------


def test_a_file_that_states_its_own_offset_ignores_the_librarys_zone() -> None:
    """A phone knows where it is. Its files were stored as wall-clock digits
    taken as UTC whenever the time had fractions of a second (the offset
    was cut off with them); a zone must not now be laid over them either."""
    reading = Reading(datetime(2026, 7, 12, 10, 30), offset_min=-7 * 60)  # shot in Los Angeles

    placed = place(reading, camera="Apple iPhone 15 Pro", time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 7, 12, 17, 30, tzinfo=UTC)
    assert placed.rule == "offset:-07:00"


def test_a_drone_clip_is_left_exactly_where_it_was() -> None:
    """The drone was right on the day: it writes real UTC. A rule that
    fixed the Canon by moving every video would have broken it."""
    wall = datetime(2026, 12, 10, 15, 2, 11)

    placed = place(_container(wall), camera="DJI FC8482", folder="To Sort", time_zone=NEW_YORK)

    assert placed.when == wall.replace(tzinfo=UTC)
    assert placed.rule == "utc"


def test_a_drone_still_is_a_wall_clock_like_any_photograph() -> None:
    """EXIF's DateTimeOriginal is local time by the standard, whoever made
    the camera; only the container's time is UTC on a drone."""
    reading = Reading(datetime(2026, 12, 10, 10, 2, 11), field="ExifIFD:DateTimeOriginal")

    placed = place(reading, camera="DJI FC8482", time_zone=NEW_YORK)

    assert placed.when == datetime(2026, 12, 10, 15, 2, 11, tzinfo=UTC)


def test_a_file_that_names_no_camera_keeps_its_containers_utc() -> None:
    """An export from an editing program has no camera and a container time
    that really is UTC. Read as a wall clock, every finished video in the
    library would have moved five hours the wrong way."""
    wall = datetime(2026, 12, 10, 20, 3, 22)

    placed = place(_container(wall), camera="", folder="Exports", time_zone=NEW_YORK)

    assert (placed.when, placed.rule) == (wall.replace(tzinfo=UTC), "utc")


def test_a_camera_nothing_is_known_about_is_read_as_a_wall_clock_and_says_so() -> None:
    placed = place(
        _container(datetime(2026, 12, 10, 9, 0)), camera="Panasonic DC-GH6", time_zone=NEW_YORK
    )

    assert placed.when == datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    assert "not known" in placed.why


def test_the_librarys_word_about_a_camera_beats_what_the_camera_says() -> None:
    """A camera whose own time-zone setting was never touched stamps every
    file +00:00 with the right local digits. The owner can say so."""
    wrong_zone = Reading(datetime(2026, 12, 10, 9, 20, 15), offset_min=0)
    rules = {"cameras": {"canon eos r8": "wall-clock"}}

    trusted = place(wrong_zone, camera=R8, time_zone=NEW_YORK)
    overruled = place(wrong_zone, camera=R8, time_zone=NEW_YORK, rules=rules)

    assert trusted.rule == "offset:+00:00"
    assert overruled.when == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert overruled.rule == "zone:America/New_York"


def test_a_camera_rule_can_say_one_camera_writes_utc_after_all() -> None:
    """The built-in list is by maker. One model that does it differently
    is one line in the library's rules, and the longer name wins."""
    rules = {"cameras": {"Canon": "wall-clock", "Canon XF605": "utc"}}
    wall = datetime(2026, 12, 10, 14, 0)

    cinema = place(_container(wall), camera="Canon XF605", time_zone=NEW_YORK, rules=rules)
    mirrorless = place(_container(wall), camera=R8, time_zone=NEW_YORK, rules=rules)

    assert (cinema.when, cinema.rule) == (wall.replace(tzinfo=UTC), "utc")
    assert mirrorless.rule == "zone:America/New_York"


def test_canon_says_its_maker_once() -> None:
    assert capture_time.camera_name("Canon", "Canon EOS R8") == R8
    assert capture_time.camera_name("DJI", "FC8482") == "DJI FC8482"
    assert capture_time.camera_name(None, "ILCE-7M4") == "ILCE-7M4"
    assert capture_time.camera_name(None, None) == ""


# --- the row remembers enough to be placed again -----------------------------


@pytest.mark.parametrize(
    ("reading", "camera"),
    [
        (_container(datetime(2026, 12, 10, 9, 20, 15)), R8),
        (_container(datetime(2026, 12, 10, 15, 2, 11)), "DJI FC8482"),
        (_container(datetime(2026, 12, 10, 20, 3, 22)), ""),
        (Reading(datetime(2026, 12, 10, 10, 2, 11)), "DJI FC8482"),
        (Reading(datetime(2026, 7, 12, 10, 30), offset_min=-240), "Apple iPhone 15 Pro"),
        (Reading(datetime(2026, 7, 12, 10, 30), offset_min=330), "Apple iPhone 15 Pro"),
    ],
)
def test_a_row_is_placed_the_same_from_what_it_keeps_as_from_its_file(
    reading: Reading, camera: str
) -> None:
    """The digits and the rule are all a row keeps. If placing from them
    gave a different answer than placing from the file, a second run of the
    fix would move times the first run had put right."""
    first = place(reading, camera=camera, folder="To Sort", time_zone=NEW_YORK)

    kept = capture_time.reading_from_row(reading.wall, first.rule)
    assert kept is not None
    again = place(kept, camera=camera, folder="To Sort", time_zone=NEW_YORK)

    assert (again.when, again.rule) == (first.when, first.rule)


def test_a_row_kept_before_the_zone_was_set_moves_once_it_is() -> None:
    wall = datetime(2026, 12, 10, 9, 20, 15)
    before = place(_container(wall), camera=R8, time_zone=None)

    kept = capture_time.reading_from_row(wall, before.rule)
    assert kept is not None
    after = place(kept, camera=R8, time_zone=NEW_YORK)

    assert after.when == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)


# --- the library's rules, as typed -------------------------------------------


def test_rules_are_tidied_to_the_two_parts_they_have() -> None:
    tidy = capture_time.check_rules(
        {
            "cameras": {"  Canon   EOS R8 ": "Wall-Clock", "DJI": "utc"},
            "folders": {"/Trips\\Scotland 2027/": " Europe/London "},
        }
    )

    assert tidy == {
        "cameras": {"Canon EOS R8": "wall-clock", "DJI": "utc"},
        "folders": {"Trips/Scotland 2027": "Europe/London"},
    }
    assert capture_time.check_rules({}) == {}
    assert capture_time.check_rules({"cameras": {}, "folders": None}) == {}


@pytest.mark.parametrize(
    ("rules", "says"),
    [
        ({"camera": {"Canon": "utc"}}, "'camera'"),
        ({"cameras": ["Canon"]}, "'cameras' must be an object"),
        ({"cameras": {"Canon": "local"}}, "must be 'wall-clock'"),
        ({"cameras": {"Canon": True}}, "must be 'wall-clock'"),
        ({"cameras": {"  ": "utc"}}, "make and model"),
        ({"cameras": {"Canon": "utc", "canon": "wall-clock"}}, "listed twice"),
        ({"folders": {"Trips": "Europe/Edinburgh"}}, "not a time zone name"),
        ({"folders": {"Trips": ""}}, "needs a time zone name"),
        ({"folders": {"../elsewhere": "Europe/London"}}, "without '..'"),
        ({"folders": {"": "Europe/London"}}, "needs a name"),
    ],
)
def test_a_rule_that_could_never_match_is_refused_with_the_reason(
    rules: dict[str, Any], says: str
) -> None:
    """A mistyped rule that is quietly accepted leaves every time where it
    was, and looks like a rule that worked."""
    with pytest.raises(ValueError, match=says):
        capture_time.check_rules(rules)


# --- on the asset, at ingest ---------------------------------------------------


def _clip(**kwargs: Any) -> Asset:
    return Asset(relative_path="To Sort/MVI_5218.MP4", filename="MVI_5218.MP4", **kwargs)


def test_apply_writes_the_moment_the_digits_and_the_rule() -> None:
    asset = _clip(camera_make="Canon", camera_model="Canon EOS R8")
    library = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone=NEW_YORK)
    wall = datetime(2026, 12, 10, 9, 20, 15)

    capture_time.apply(
        asset,
        library,
        {
            "captured_at": wall.replace(tzinfo=UTC),
            "captured_wall": wall,
            "captured_field": "QuickTime:CreateDate",
            "captured_claims_utc": True,
        },
    )

    assert asset.captured_at == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert asset.captured_wall == wall
    assert asset.captured_rule == "zone:America/New_York"


def test_a_file_with_no_time_leaves_the_asset_as_it_was() -> None:
    """A second reading that finds nothing (ExifTool missing that day) must
    not wipe what the first one found."""
    earlier = datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    asset = _clip(captured_at=earlier, captured_rule="zone:America/New_York")
    library = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone=NEW_YORK)

    capture_time.apply(asset, library, {"width": 3840})

    assert (asset.captured_at, asset.captured_rule) == (earlier, "zone:America/New_York")


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'ct.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "ct-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
    get_settings.cache_clear()


async def test_the_metadata_stage_stores_a_canon_clip_in_the_librarys_zone(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole of the bug, at the place it happened: the metadata stage
    copied the probe's 09:20:15Z onto the asset and nothing questioned it."""
    from framefound.processing import tasks as task_module

    wall = datetime(2026, 12, 10, 9, 20, 15)
    probed = {
        "camera_make": "Canon",
        "camera_model": "Canon EOS R8",
        "captured_at": wall.replace(tzinfo=UTC),
        "captured_wall": wall,
        "captured_field": "QuickTime:CreateDate",
        "captured_claims_utc": True,
    }
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: probed)
    monkeypatch.setattr(task_module.integrity, "check_media", lambda *_a: None)
    for name in ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"):
        monkeypatch.setattr(getattr(task_module, name), "delay", lambda _id: None)
    library = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone=NEW_YORK)
    db.add(library)
    await db.flush()
    asset = Asset(
        library_id=library.id,
        relative_path="To Sort/MVI_5218.MP4",
        filename="MVI_5218.MP4",
        extension="mp4",
        media_type="video",
        size_bytes=10,
        mtime=datetime(2026, 12, 10, tzinfo=UTC),
    )
    db.add(asset)
    await db.commit()

    await task_module._extract(db, asset, library, Path("unused"))

    await db.refresh(asset)
    assert asset.captured_at is not None
    assert asset.captured_at.replace(tzinfo=UTC) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert asset.captured_wall == wall
    assert asset.captured_rule == "zone:America/New_York"


# --- review of the capture times, 2026-12 ----------------------------------------

NFC_FOLDER = "Trips/Montr\u00e9al 2027"  # as typed in the web form: one character for the e-acute
NFD_FOLDER = "Trips/Montre\u0301al 2027"  # as a Mac's disk spells it: e, then the accent


def test_a_folder_rule_matches_the_folder_however_its_accents_are_stored() -> None:
    """The same name can be stored two ways: 'é' as one character, or as
    'e' followed by an accent, which is how macOS and some NAS shares hand
    names back. A rule typed one way did not match the folder spelled the
    other, and its files were placed by the library's zone with no word."""
    assert NFC_FOLDER != NFD_FOLDER
    rules = {"folders": {NFC_FOLDER: "America/Toronto"}}
    wall = datetime(2027, 1, 15, 12, 0)

    def placed(folder: str, held: dict[str, Any] = rules) -> capture_time.Placed:
        return place(Reading(wall), camera=R8, folder=folder, time_zone="Europe/London", rules=held)

    assert placed(NFC_FOLDER).rule == "folder:America/Toronto"
    assert placed(NFD_FOLDER + "/Day 1").rule == "folder:America/Toronto"
    assert placed(NFD_FOLDER).when == datetime(2027, 1, 15, 17, 0, tzinfo=UTC)
    # And the other way round: a rule saved in the disk's spelling.
    assert (
        placed(NFC_FOLDER.upper(), {"folders": {NFD_FOLDER: "America/Toronto"}}).rule
        == "folder:America/Toronto"
    )
    assert placed("Trips/Montreal 2027").rule == "zone:Europe/London"  # another name


def test_the_same_folder_or_camera_spelled_two_ways_is_refused_as_listed_twice() -> None:
    with pytest.raises(ValueError, match="listed twice"):
        capture_time.check_rules(
            {"folders": {NFC_FOLDER: "America/Toronto", NFD_FOLDER: "America/New_York"}}
        )
    with pytest.raises(ValueError, match="listed twice"):
        capture_time.check_rules(
            {"cameras": {"Caf\u00e9 Cam X1": "utc", "Cafe\u0301 cam X1": "wall-clock"}}
        )


def test_a_camera_rule_matches_the_camera_however_its_accents_are_stored() -> None:
    rules = {"cameras": {"Caf\u00e9 Cam": "utc"}}
    reading = Reading(datetime(2026, 12, 10, 9, 20, 15))

    placed = place(reading, camera="Cafe\u0301 Cam X1", time_zone=NEW_YORK, rules=rules)

    assert placed.rule == "utc"


@pytest.mark.parametrize(
    ("tags", "zone"),
    [
        ({"ExifIFD:DateTimeOriginal": "9999:12:31 23:59:59"}, NEW_YORK),
        ({"ExifIFD:DateTimeOriginal": "0001:01:01 00:00:00"}, "Europe/Berlin"),
        (
            {
                "ExifIFD:DateTimeOriginal": "0001:01:01 00:00:00",
                "ExifIFD:OffsetTimeOriginal": "+05:30",
            },
            NEW_YORK,
        ),
        (
            {
                "ExifIFD:DateTimeOriginal": "9999:12:31 23:59:59",
                "ExifIFD:OffsetTimeOriginal": "-05:00",
            },
            NEW_YORK,
        ),
    ],
)
def test_a_date_at_the_edge_of_the_calendar_leaves_the_asset_as_it_was(
    tags: dict[str, str], zone: str
) -> None:
    """A zone or an offset applied to the first or last day of the calendar
    steps off it, which raised OverflowError and failed the file's metadata
    stage. Such a date is a clock that was never set: the file gives no
    time, and the row keeps what it had."""
    from framefound.processing.probe import capture_from_tags

    library = Library(name="GELCO", root_path="/mnt/gelco", time_zone=zone)
    asset = Asset(relative_path="To Sort/unset.jpg", media_type="image")
    fields = capture_from_tags(tags)

    assert capture_time.reading_from_fields(fields) is None
    capture_time.apply(asset, library, fields)

    assert (asset.captured_at, asset.captured_wall, asset.captured_rule) == (None, None, None)
