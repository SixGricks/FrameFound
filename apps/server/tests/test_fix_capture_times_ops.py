"""Going back over a catalogue's capture times (ops/fix_capture_times.py).

The catalogue of 2026-12-10 as it stood: Canon clips stored five hours
early, their shots lit as "night", and the drone clips beside them right
all along. The cases that matter most are the ones the tool must leave
alone: the drone, a file that states its own offset, a library nobody has
given a zone, and everything on a second run.

A file's own account of its time is stubbed here (the tool's
`read_capture`); tests/test_probe.py covers how it is read from a file.
"""

import csv
import shutil
import subprocess
import unicodedata
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, AuditLog, Library, ShotWindow
from framefound.ops import fix_capture_times as tool

NEW_YORK = "America/New_York"
COATESVILLE = (40.000328, -75.860016)
METEDECONK = (40.1593276, -74.3369488)
GROUND = "Coatesville CC/2026/Ground"
DRONE = "Coatesville CC/2026/Drone"

Files = dict[str, dict[str, Any]]


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'fix.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "fix-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("FRAMEFOUND_ROOT_MAP", raising=False)
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
    get_settings.cache_clear()


@pytest.fixture()
def files(monkeypatch: pytest.MonkeyPatch) -> Files:
    """What each file says of itself, by name; a test fills it in. Reading
    a file that is not listed is a failure: the tool opened something it
    had no reason to."""
    said: Files = {}

    def read(path: Path, _media_type: str) -> dict[str, Any]:
        return dict(said[path.name])

    monkeypatch.setattr(tool, "read_capture", read)
    return said


def container(wall: datetime, **extra: Any) -> dict[str, Any]:
    """A video whose only time is its container's."""
    return {
        "captured_at": wall.replace(tzinfo=UTC),
        "captured_wall": wall,
        "captured_field": "QuickTime:CreateDate",
        "captured_claims_utc": True,
        "captured_container": wall,
        **extra,
    }


async def _library(db: AsyncSession, root: Path, **kwargs: Any) -> Library:
    library = Library(**{"name": "GELCO", "root_path": str(root / "GELCO"), **kwargs})
    db.add(library)
    await db.flush()
    return library


async def _asset(
    db: AsyncSession, library: Library, rel: str, stored: datetime | None, **kwargs: Any
) -> Asset:
    """A row as the catalogue held it, and its file on the share."""
    on_disk = Path(library.root_path) / rel
    on_disk.parent.mkdir(parents=True, exist_ok=True)
    on_disk.write_bytes(b"x")
    fields: dict[str, Any] = {"media_type": "video", "availability": "online", **kwargs}
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=PurePosixPath(rel).name,
        extension=PurePosixPath(rel).suffix.lstrip(".").lower(),
        size_bytes=1,
        mtime=datetime(2026, 12, 10, tzinfo=UTC),
        processing_status="ready",
        captured_at=stored,
        **fields,
    )
    db.add(asset)
    await db.flush()
    return asset


async def _canon(
    db: AsyncSession, library: Library, rel: str, wall: datetime, files: Files
) -> Asset:
    """A Canon clip as it was catalogued: its wall clock stored as UTC."""
    files[PurePosixPath(rel).name] = container(wall)
    return await _asset(
        db,
        library,
        rel,
        wall.replace(tzinfo=UTC),
        camera_make="Canon",
        camera_model="Canon EOS R8",
    )


async def _shot(db: AsyncSession, asset: Asset, elevation: float, light: str) -> ShotWindow:
    window = ShotWindow(
        asset_id=asset.id,
        idx=0,
        start_ms=0,
        end_ms=20_000,
        move="static",
        sun_elevation=elevation,
        light=light,
        look={"located_by": "folder"},
    )
    db.add(window)
    await db.flush()
    return window


async def _the_day(
    db: AsyncSession, tmp_path: Path, files: Files, **library: Any
) -> dict[str, Any]:
    """2026-12-10 at Coatesville: one Canon interview, one drone clip, one
    drone still that carries the course's position."""
    gelco = await _library(db, tmp_path, **library)
    mvi = await _canon(
        db, gelco, f"{GROUND}/MVI_5218.MP4", datetime(2026, 12, 10, 9, 20, 15), files
    )
    shot = await _shot(db, mvi, -32.47, "night")
    drone_wall = datetime(2026, 12, 10, 15, 2, 11)  # real UTC: 10:02 on the day
    files["DJI_0027.MP4"] = container(drone_wall)
    drone = await _asset(
        db,
        gelco,
        f"{DRONE}/DJI_0027.MP4",
        drone_wall.replace(tzinfo=UTC),
        camera_make="DJI",
        camera_model="FC8482",
    )
    drone_shot = await _shot(db, drone, 22.03, "mid sun")
    still_wall = datetime(2026, 12, 10, 15, 4, 0)
    files["DJI_0031.JPG"] = {
        "captured_at": still_wall.replace(tzinfo=UTC),
        "captured_wall": datetime(2026, 12, 10, 10, 4, 0),
        "captured_offset": -300,
        "captured_field": "Composite:SubSecDateTimeOriginal",
        "captured_gps": still_wall.replace(tzinfo=UTC),
    }
    still = await _asset(
        db,
        gelco,
        f"{DRONE}/DJI_0031.JPG",
        # As it was stored: the offset was dropped with the sub-seconds.
        datetime(2026, 12, 10, 10, 4, 0, tzinfo=UTC),
        media_type="image",
        camera_make="DJI",
        camera_model="FC8482",
        gps_lat=COATESVILLE[0],
        gps_lon=COATESVILLE[1],
        gps_source="exif",
    )
    await db.commit()
    return {
        "library": gelco,
        "mvi": mvi,
        "shot": shot,
        "drone": drone,
        "drone_shot": drone_shot,
        "still": still,
    }


def _as_utc(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=UTC) if when is not None else None


async def _audits(db: AsyncSession) -> list[AuditLog]:
    return list((await db.execute(select(AuditLog))).scalars().all())


# --- the report ----------------------------------------------------------------


async def test_the_report_changes_nothing(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """A correction to existing data reports first. The report must be safe
    to run on the live catalogue at any time."""
    day = await _the_day(db, tmp_path, files)

    assert await tool.main(["--library", "GELCO", "--zone", NEW_YORK]) == 0

    for row in day.values():
        await db.refresh(row)
    assert _as_utc(day["mvi"].captured_at) == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    assert (day["mvi"].captured_wall, day["mvi"].captured_rule) == (None, None)
    assert (day["shot"].sun_elevation, day["shot"].light) == (-32.47, "night")
    assert day["library"].time_zone is None
    assert await _audits(db) == []
    out = capsys.readouterr().out
    assert "Dry run: nothing was changed." in out
    assert "2026-12-10 09:20:15 -> 2026-12-10 14:20:15 UTC (+5 h, zone:America/New_York)" in out


async def test_the_report_names_each_camera_its_rule_and_why(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """Which rule each camera uses is asked of the catalogue where it
    lives: one line per camera and kind of file, with the reason, and a
    check against whatever else the file offers."""
    await _the_day(db, tmp_path, files)

    p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK)
    text = tool.describe(p)

    canon = p.cameras[("Canon EOS R8", "video")]
    assert canon.rules == {"zone:America/New_York": 1}
    assert "Canon writes its wall clock" in canon.why["zone:America/New_York"]
    assert p.cameras[("DJI FC8482", "video")].rules == {"utc": 1}
    still = p.cameras[("DJI FC8482", "image")]
    assert still.rules == {"offset:-05:00": 1}
    assert (still.offset_agrees, still.gps_agrees) == (1, 1)
    assert "Canon EOS R8, video: 1 file(s)" in text
    assert "its own offset agrees with the zone for 1 of 1" in text
    assert "GPS time agrees for 1 of 1" in text
    assert "night -> low sun" in text
    assert f"{GROUND}/MVI_5218.MP4 0:00-0:20" in text  # which shot, not only how many


async def test_a_camera_whose_own_zone_setting_is_wrong_is_pointed_out(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """A Canon left on its factory zone stamps +00:00 on local digits. The
    file's offset is believed, as the rule says, and the report shows that
    it disagrees with the library's zone and how to overrule it."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    wall = datetime(2026, 12, 10, 9, 20, 15)
    files["IMG_0412.CR3"] = {
        "captured_at": wall.replace(tzinfo=UTC),
        "captured_wall": wall,
        "captured_offset": 0,
        "captured_field": "Composite:SubSecDateTimeOriginal",
    }
    await _asset(
        db,
        gelco,
        "Coatesville CC/2026/Photo/IMG_0412.CR3",
        wall.replace(tzinfo=UTC),
        media_type="image",
        camera_make="Canon",
        camera_model="Canon EOS R8",
    )
    await db.commit()

    p = await tool.plan(db, library_name="GELCO")
    text = tool.describe(p)

    assert p.moved == []
    assert "the file says +00:00, America/New_York is -05:00 then" in text
    assert '{"Canon EOS R8": "wall-clock"}' in text


async def test_a_wall_clock_is_checked_against_the_containers_time(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """A camera nobody has listed is assumed to show local time. Where its
    clip also holds a container time, real UTC there lands on the moment
    the zone gives, and the report says for how many it did: the evidence
    for or against the zone and the assumption."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    for name, held in (("C0001.MP4", 15), ("C0002.MP4", 16)):
        files[name] = {
            "captured_at": datetime(2026, 12, 10, 10, 2, 11, tzinfo=UTC),
            "captured_wall": datetime(2026, 12, 10, 10, 2, 11),
            "captured_field": "ExifIFD:DateTimeOriginal",
            "captured_container": datetime(2026, 12, 10, held, 2, 11),
        }
        await _asset(
            db,
            gelco,
            f"{GROUND}/{name}",
            datetime(2026, 12, 10, 10, 2, 11, tzinfo=UTC),
            camera_make="Sony",
            camera_model="ILCE-7M4",
        )
    await db.commit()

    p = await tool.plan(db, library_name="GELCO")

    line = p.cameras[("Sony ILCE-7M4", "video")]
    assert (line.container_utc, line.container_wall, line.container_other) == (1, 0, 1)
    assert "the container's time is real UTC in 1 of 2, the wall clock in 0, neither in 1" in (
        tool.describe(p)
    )


# --- storing -------------------------------------------------------------------


async def test_apply_puts_the_canon_clip_and_its_shots_right(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """MVI_5218 read 09:20:15Z and "night" for a clip shot at 9:20 in the
    morning."""
    day = await _the_day(db, tmp_path, files)

    assert await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"]) == 0

    for row in day.values():
        await db.refresh(row)
    mvi, shot = day["mvi"], day["shot"]
    assert _as_utc(mvi.captured_at) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert mvi.captured_wall == datetime(2026, 12, 10, 9, 20, 15)
    assert mvi.captured_rule == "zone:America/New_York"
    assert shot.light == "low sun"
    assert shot.sun_elevation == pytest.approx(17.4, abs=0.1)
    assert shot.look == {"located_by": "folder"}  # nothing else about the shot is touched
    assert day["library"].time_zone == NEW_YORK  # so the next file in is placed the same way
    (audit,) = await _audits(db)
    assert audit.event == "capture_times.fixed"
    assert audit.detail["moved_by_camera"] == {"Canon EOS R8, video": 1, "DJI FC8482, image": 1}
    assert (audit.detail["zone"], audit.detail["zone_set"]) == (NEW_YORK, True)
    assert audit.detail["light_changed"] == 1


async def test_the_drone_clip_does_not_move(db: AsyncSession, tmp_path: Path, files: Files) -> None:
    """The drone was right on the day. Its time and its light stay; only
    the reading is kept, so it never has to be opened again."""
    day = await _the_day(db, tmp_path, files)

    await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"])

    await db.refresh(day["drone"])
    await db.refresh(day["drone_shot"])
    assert _as_utc(day["drone"].captured_at) == datetime(2026, 12, 10, 15, 2, 11, tzinfo=UTC)
    assert day["drone"].captured_rule == "utc"
    assert day["drone"].captured_wall == datetime(2026, 12, 10, 15, 2, 11)
    assert (day["drone_shot"].sun_elevation, day["drone_shot"].light) == (22.03, "mid sun")


async def test_a_second_apply_changes_nothing(
    db: AsyncSession,
    tmp_path: Path,
    files: Files,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fix that moved a time again each time it ran could never be run
    twice, and nobody could tell how often it had been."""
    day = await _the_day(db, tmp_path, files)
    await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"])
    for row in day.values():
        await db.refresh(row)
    first = {
        key: (row.captured_at, row.captured_wall, row.captured_rule)
        for key, row in day.items()
        if isinstance(row, Asset)
    }
    first_shot = (day["shot"].sun_elevation, day["shot"].light)
    files.clear()  # every reading is kept now: no file may be opened again
    capsys.readouterr()

    assert await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"]) == 0
    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    assert capsys.readouterr().out.count("Nothing to change.") == 2
    for row in day.values():
        await db.refresh(row)
    for key, was in first.items():
        assert (day[key].captured_at, day[key].captured_wall, day[key].captured_rule) == was
    assert (day["shot"].sun_elevation, day["shot"].light) == first_shot
    assert len(await _audits(db)) == 1


async def test_the_afternoon_interview_is_evening_light_and_no_canon_clip_says_night(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """MVI_5249 read 16:15Z, "mid sun", for an interview shot at a quarter
    past four as the sun went down at Metedeconk. Across the day, no Canon
    clip shot in working hours may still say night."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    walls = [datetime(2026, 12, 10, hour, minute) for hour in range(8, 17) for minute in (0, 30)]
    clips = []
    for n, wall in enumerate(walls):
        rel = f"Metedeconk/2026/Interview/MVI_{5200 + n}.MP4"
        clip = await _canon(db, gelco, rel, wall, files)
        clips.append((clip, await _shot(db, clip, -40.0, "night")))
    late = await _canon(
        db, gelco, "Metedeconk/2026/Interview/MVI_5249.MP4", datetime(2026, 12, 10, 16, 15), files
    )
    late_shot = await _shot(db, late, 26.39, "mid sun")
    await _asset(
        db,
        gelco,
        "Metedeconk/2026/Drone/DJI_0090.JPG",
        None,
        media_type="image",
        gps_lat=METEDECONK[0],
        gps_lon=METEDECONK[1],
        gps_source="exif",
    )
    await db.commit()

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    await db.refresh(late)
    await db.refresh(late_shot)
    assert _as_utc(late.captured_at) == datetime(2026, 12, 10, 21, 15, tzinfo=UTC)
    assert late_shot.light in ("golden hour", "low sun")
    for clip, shot in clips:
        await db.refresh(shot)
        assert shot.light not in ("night", None), clip.filename


async def test_a_library_with_no_zone_only_moves_files_that_state_their_offset(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """Until someone says where the cameras' clocks are set, a wall clock
    stays exactly where it was. A file that says its own offset needs
    nobody's word."""
    day = await _the_day(db, tmp_path, files)

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    for row in day.values():
        await db.refresh(row)
    assert _as_utc(day["mvi"].captured_at) == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    assert day["mvi"].captured_rule == "no-zone"
    assert (day["shot"].sun_elevation, day["shot"].light) == (-32.47, "night")
    assert _as_utc(day["still"].captured_at) == datetime(2026, 12, 10, 15, 4, 0, tzinfo=UTC)
    assert day["still"].captured_rule == "offset:-05:00"
    assert day["library"].time_zone is None

    # And once the zone is given, the Canon clip moves from the reading
    # kept on its row, without its file.
    files.clear()
    assert await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"]) == 0
    await db.refresh(day["mvi"])
    assert _as_utc(day["mvi"].captured_at) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)


async def test_a_folder_with_its_own_zone_wins_over_the_librarys(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    gelco = await _library(
        db,
        tmp_path,
        time_zone=NEW_YORK,
        capture_time_rules={"folders": {"Trips/Chicago 2026": "America/Chicago"}},
    )
    wall = datetime(2026, 12, 10, 9, 20, 15)
    away = await _canon(db, gelco, "Trips/Chicago 2026/Ground/MVI_6001.MP4", wall, files)
    home = await _canon(db, gelco, f"{GROUND}/MVI_5218.MP4", wall, files)
    await db.commit()

    await tool.main(["--library", "GELCO", "--apply"])

    await db.refresh(away)
    await db.refresh(home)
    assert _as_utc(away.captured_at) == datetime(2026, 12, 10, 15, 20, 15, tzinfo=UTC)
    assert away.captured_rule == "folder:America/Chicago"
    assert _as_utc(home.captured_at) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)


async def test_all_lists_every_file_that_moves(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report shows the first few of each camera so it fits a screen.
    Before storing a few thousand corrections, each one can be read."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    for n in range(7):
        await _canon(
            db, gelco, f"{GROUND}/MVI_52{n:02d}.MP4", datetime(2026, 12, 10, 9, n, 0), files
        )
    await db.commit()

    p = await tool.plan(db, library_name="GELCO")
    short, full = tool.describe(p), tool.describe(p, full=True)

    assert short.count(" -> 2026-12-10 14:") == 5
    assert "… and 2 more (--all lists them)" in short
    assert full.count(" -> 2026-12-10 14:") == 7
    assert await tool.main(["--library", "GELCO", "--all"]) == 0
    assert capsys.readouterr().out.count(" -> 2026-12-10 14:") == 7


async def test_a_clip_nobody_can_place_keeps_the_light_it_has(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """The sun needs a position. Where none can be found for a clip, its
    time is still put right, and its shots are left as they are: clearing
    them would lose something to gain nothing."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    clip = await _canon(
        db, gelco, f"{GROUND}/MVI_5218.MP4", datetime(2026, 12, 10, 9, 20, 15), files
    )
    shot = await _shot(db, clip, -32.47, "night")
    await db.commit()

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    await db.refresh(clip)
    await db.refresh(shot)
    assert _as_utc(clip.captured_at) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert (shot.sun_elevation, shot.light) == (-32.47, "night")


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("exiftool") is None,
    reason="needs ffmpeg and exiftool",
)
async def test_a_real_clip_is_opened_read_and_moved(db: AsyncSession, tmp_path: Path) -> None:
    """Every other case here is told what a file says. This one makes a
    clip whose container reads 09:20:15 "UTC", as the Canon's does, and
    lets the tool open it."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    clip = await _asset(
        db,
        gelco,
        f"{GROUND}/MVI_5218.MP4",
        datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC),
        camera_make="Canon",
        camera_model="Canon EOS R8",
    )
    subprocess.run(  # noqa: ASYNC221, S603
        [  # noqa: S607
            "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30",
            "-t", "0.5", "-metadata", "creation_time=2026-12-10T09:20:15Z",
            str(Path(gelco.root_path) / clip.relative_path),
        ],
        check=True,
    )  # fmt: skip
    await db.commit()

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    await db.refresh(clip)
    assert _as_utc(clip.captured_at) == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert clip.captured_wall == datetime(2026, 12, 10, 9, 20, 15)
    assert clip.captured_rule == "zone:America/New_York"


# --- what it leaves alone ------------------------------------------------------


async def test_a_file_out_of_reach_is_counted_and_left(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """Originals are only read, and a file that cannot be read is not
    guessed at: its row stays as it was and the report says how many."""
    day = await _the_day(db, tmp_path, files)
    (Path(day["library"].root_path) / day["mvi"].relative_path).unlink()

    p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK)

    assert p.unreachable == 1
    assert day["mvi"].id not in {item.asset.id for item in p.items}
    assert "1 could not be reached" in tool.describe(p)


async def test_a_share_that_is_not_mounted_moves_nothing(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """An unmounted share looks like every file having gone."""
    day = await _the_day(db, tmp_path, files)
    root = Path(day["library"].root_path)
    root.rename(root.with_name("GELCO-unmounted"))
    files.clear()

    assert await tool.main(["--library", "GELCO", "--zone", NEW_YORK, "--apply"]) == 0

    await db.refresh(day["mvi"])
    assert _as_utc(day["mvi"].captured_at) == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK)
    assert (p.unreachable, p.items) == (3, [])
    assert "not reachable" in tool.describe(p)


async def test_files_with_no_time_and_rows_never_timed_are_left(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    files["title.mov"] = {}  # read, and it holds no time
    emptied = await _asset(
        db, gelco, "Graphics/title.mov", datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    )
    await _asset(db, gelco, "Graphics/logo.png", None, media_type="image")  # never opened
    await db.commit()

    p = await tool.plan(db, library_name="GELCO")

    assert (p.no_time, p.untimed, p.items) == (1, 1, [])
    await db.refresh(emptied)
    assert _as_utc(emptied.captured_at) == datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


async def test_a_second_zone_is_not_laid_over_a_library_that_has_one(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """--zone gives a zone to a library without one. Used on a library
    that has one, with a folder in mind, it would move the whole library's
    clock; that is what a folder rule is for."""
    day = await _the_day(db, tmp_path, files, time_zone=NEW_YORK)

    assert await tool.main(["--library", "GELCO", "--zone", "Europe/London", "--apply"]) == 1

    await db.refresh(day["library"])
    await db.refresh(day["mvi"])
    assert day["library"].time_zone == NEW_YORK
    assert day["mvi"].captured_rule is None
    assert await _audits(db) == []
    assert "add a folder rule" in capsys.readouterr().out


async def test_an_unknown_library_or_zone_is_an_error(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    await _the_day(db, tmp_path, files)

    with pytest.raises(SystemExit, match="GELKO"):
        await tool.plan(db, library_name="GELKO")
    with pytest.raises(SystemExit, match="not a time zone name"):
        await tool.plan(db, library_name="GELCO", zone="Eastern")


# --- narrowing a run -----------------------------------------------------------


async def test_camera_folder_and_limit_narrow_it(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    day = await _the_day(db, tmp_path, files)

    async def chosen(**kwargs: Any) -> list[str]:
        p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK, **kwargs)
        return [item.asset.filename for item in p.items]

    assert await chosen(camera="canon") == ["MVI_5218.MP4"]
    assert await chosen(folder=DRONE) == ["DJI_0027.MP4", "DJI_0031.JPG"]
    assert await chosen(folder="Coatesville CC/2026/Dro") == []  # whole folder names
    limited = await tool.plan(db, library_name="GELCO", zone=NEW_YORK, limit=1)
    assert [item.asset.filename for item in limited.items] == ["DJI_0027.MP4"]
    assert limited.stopped_at == f"{DRONE}/DJI_0031.JPG"
    assert day["mvi"].id not in {item.asset.id for item in limited.items}


async def test_reread_opens_a_file_whose_reading_is_kept(
    db: AsyncSession, tmp_path: Path, files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kept reading is trusted, which is what makes a second run cheap.
    --reread is the way back to the file when the reading itself is in
    doubt."""
    day = await _the_day(db, tmp_path, files, time_zone=NEW_YORK)
    await tool.main(["--library", "GELCO", "--apply"])
    for row in day.values():
        await db.refresh(row)
    opened: list[str] = []

    def read(path: Path, _media_type: str) -> dict[str, Any]:
        opened.append(path.name)
        return dict(files[path.name])

    monkeypatch.setattr(tool, "read_capture", read)

    kept = await tool.plan(db, library_name="GELCO")
    assert opened == []
    assert [item.from_file for item in kept.items] == [False, False, False]

    again = await tool.plan(db, library_name="GELCO", reread=True)
    assert sorted(opened) == ["DJI_0027.MP4", "DJI_0031.JPG", "MVI_5218.MP4"]
    assert [item.from_file for item in again.items] == [True, True, True]
    assert again.to_store == []  # and the files say what the rows already hold


async def test_relight_brings_stale_shots_into_line_with_a_time_already_right(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """A clip whose file changed on disk is read again by the scanner: the
    metadata stage puts its time right and leaves its shots with the sun of
    the old time. The time no longer moves, so only asking finds them."""
    day = await _the_day(db, tmp_path, files, time_zone=NEW_YORK)
    day["mvi"].captured_at = datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    day["mvi"].captured_wall = datetime(2026, 12, 10, 9, 20, 15)
    day["mvi"].captured_rule = "zone:America/New_York"
    await db.commit()

    assert (await tool.plan(db, library_name="GELCO", camera="Canon")).relit == []
    assert await tool.main(["--library", "GELCO", "--camera", "Canon", "--relight", "--apply"]) == 0

    await db.refresh(day["shot"])
    assert day["shot"].light == "low sun"


# --- review of the tool, 2026-12 -------------------------------------------------


async def test_a_file_the_tool_may_not_look_at_is_counted_not_a_traceback(
    db: AsyncSession, tmp_path: Path, files: Files, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder the worker may not enter, or a share that stalls: asking
    whether the file is there raises for anything but "no such file". One
    such file ended the run with a traceback and no report for any file."""
    day = await _the_day(db, tmp_path, files)
    is_file = Path.is_file

    def locked(self: Path) -> bool:
        if self.name == "MVI_5218.MP4":
            raise PermissionError(13, "Permission denied", str(self))
        return is_file(self)

    monkeypatch.setattr(Path, "is_file", locked)

    p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK)

    assert p.unreachable == 1
    assert [item.asset.filename for item in p.items] == ["DJI_0027.MP4", "DJI_0031.JPG"]
    assert day["mvi"].id not in {item.asset.id for item in p.items}
    assert "1 could not be reached" in tool.describe(p)


async def test_folder_is_matched_whatever_its_case_on_a_database_that_minds_case(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """PostgreSQL's LIKE minds case and SQLite's does not, so `--folder
    "coatesville cc/2026/drone"` found the files here and nothing in
    production. SQLite is told to mind case for this test, which is what
    the live database does."""
    await _the_day(db, tmp_path, files)
    await db.execute(text("PRAGMA case_sensitive_like = ON"))

    async def chosen(folder: str) -> list[str]:
        p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK, folder=folder)
        return [item.asset.filename for item in p.items]

    assert await chosen(DRONE) == ["DJI_0027.MP4", "DJI_0031.JPG"]
    assert await chosen(DRONE.lower()) == ["DJI_0027.MP4", "DJI_0031.JPG"]
    assert await chosen(f"/{DRONE.upper()}/") == ["DJI_0027.MP4", "DJI_0031.JPG"]
    assert await chosen("Coatesville CC/2026/Dro") == []  # whole folder names, still
    assert await chosen("Coatesville CC/2026/Dron_") == []  # and no wildcards


async def test_folder_is_matched_however_its_accents_are_stored(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """The catalogue holds a path as the disk spells it. A Mac spells
    'é' as 'e' and an accent; a keyboard types it as one character."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    typed = "Trips/Montr\u00e9al 2027"
    on_disk = unicodedata.normalize("NFD", typed)
    assert typed != on_disk
    await _canon(db, gelco, f"{on_disk}/MVI_7001.MP4", datetime(2027, 1, 15, 12, 0), files)
    await _canon(db, gelco, f"{GROUND}/MVI_5218.MP4", datetime(2026, 12, 10, 9, 20, 15), files)
    await db.commit()

    for asked in (typed, on_disk, typed.upper()):
        p = await tool.plan(db, library_name="GELCO", folder=asked)
        assert [item.asset.filename for item in p.items] == ["MVI_7001.MP4"], asked


async def test_a_folder_that_matches_nothing_is_said_not_just_nothing_to_change(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """A mistyped folder ended in "Nothing to change.", which reads as a
    library already put right."""
    await _the_day(db, tmp_path, files)

    assert await tool.main(["--library", "GELCO", "--folder", "Coatsville CC", "--apply"]) == 0

    out = capsys.readouterr().out
    assert "No catalogued file is in the folder 'Coatsville CC' of GELCO." in out
    assert "Check the spelling" in out
    found = await tool.plan(db, library_name="GELCO", folder="coatesville cc")
    assert "No catalogued file" not in tool.describe(found)
    assert await _audits(db) == []


async def test_a_file_dated_at_the_edge_of_the_calendar_does_not_stop_the_run(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A still dated 9999:12:31 in a library west of Greenwich: the zone
    carried it off the calendar, and the OverflowError took the report for
    every other file with it. The file is read here by the tool's own
    reader, from what ExifTool would print."""
    from framefound.processing import probe

    printed = {
        "unset.jpg": {"ExifIFD:DateTimeOriginal": "9999:12:31 23:59:59"},
        "MVI_5218.MP4": {
            "QuickTime:CreateDate": "2026:12:10 09:20:15",
            "IFD0:Make": "Canon",
            "IFD0:Model": "Canon EOS R8",
        },
    }
    monkeypatch.setattr(probe.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(probe, "_run_exiftool", lambda argv: [printed[Path(argv[-1]).name]])
    gelco = await _library(db, tmp_path)
    await _asset(
        db,
        gelco,
        "Stills/unset.jpg",
        datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC),
        media_type="image",
    )
    clip = await _asset(
        db,
        gelco,
        f"{GROUND}/MVI_5218.MP4",
        datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC),
        camera_make="Canon",
        camera_model="Canon EOS R8",
    )
    await db.commit()

    p = await tool.plan(db, library_name="GELCO", zone=NEW_YORK)

    assert p.no_time == 1
    assert [item.asset.id for item in p.items] == [clip.id]
    assert p.items[0].placed.when == datetime(2026, 12, 10, 14, 20, 15, tzinfo=UTC)
    assert "1 hold no time" in tool.describe(p)


async def test_reread_opens_a_row_that_was_never_given_a_time(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """The report sent the operator to Reprocess for a row with no capture
    time. Reprocess does not read a file's metadata again, and neither did
    --reread: such a row (a summer AVCHD clip from before its time could be
    read, a probe that timed out) had no way to a time at all."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    wall = datetime(2012, 7, 12, 10, 25, 11)
    files["00012.MTS"] = {
        "captured_at": datetime(2012, 7, 12, 14, 25, 11, tzinfo=UTC),
        "captured_wall": wall,
        "captured_offset": -240,
        "captured_field": "H264:DateTimeOriginal",
    }
    clip = await _asset(db, gelco, "Archive/2012/00012.MTS", None)
    await db.commit()

    default = await tool.plan(db, library_name="GELCO")

    assert (default.untimed, default.items) == (1, [])
    said = tool.describe(default)
    assert "1 have no capture time on record (--reread opens them)" in said
    assert "Reprocess" not in said

    again = await tool.plan(db, library_name="GELCO", reread=True)

    assert again.untimed == 0
    (item,) = again.items
    assert (item.asset.id, item.old, item.from_file) == (clip.id, None, True)
    assert item.placed.when == datetime(2012, 7, 12, 14, 25, 11, tzinfo=UTC)
    assert "Archive/2012/00012.MTS: none -> 2012-07-12 14:25:11 UTC (new, offset:-04:00)" in (
        tool.describe(again)
    )

    assert await tool.main(["--library", "GELCO", "--reread", "--apply"]) == 0
    await db.refresh(clip)
    assert _as_utc(clip.captured_at) == datetime(2012, 7, 12, 14, 25, 11, tzinfo=UTC)
    assert clip.captured_rule == "offset:-04:00"


async def test_reread_counts_an_untimed_row_whose_file_still_holds_no_time(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    files["logo.png"] = {}
    await _asset(db, gelco, "Graphics/logo.png", None, media_type="image")
    await db.commit()

    p = await tool.plan(db, library_name="GELCO", reread=True)

    assert (p.untimed, p.no_time, p.items) == (0, 1, [])


def test_the_tools_own_account_of_itself_does_not_send_anyone_to_reprocess() -> None:
    """Reprocess reads metadata again only for a file marked damaged
    (api/v1/assets.py). What reads a time again is this tool's --reread,
    and the scanner when a file changes on disk."""
    assert tool.__doc__ is not None
    assert "Reprocess" not in tool.__doc__
    assert "--reread" in tool.__doc__


async def _eight_canon_clips(db: AsyncSession, tmp_path: Path, files: Files) -> Library:
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    for n in range(8):
        await _canon(
            db, gelco, f"{GROUND}/MVI_60{n:02d}.MP4", datetime(2026, 12, 10, 9, n, 15), files
        )
    await db.commit()
    return gelco


def _records(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "data" / "capture_times").glob("*.csv"))


async def test_apply_keeps_a_record_of_every_time_it_replaced(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report shows five files of a camera and the audit row holds
    counts, so an --apply over a few thousand clips left the old time of
    all but five recorded nowhere. Every one is now written to a file
    before anything is stored."""
    await _eight_canon_clips(db, tmp_path, files)

    assert await tool.main(["--library", "GELCO"]) == 0
    assert _records(tmp_path) == []  # a report writes nothing

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    (record,) = _records(tmp_path)
    assert record.name.startswith("GELCO-")
    with record.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["path"] for row in rows] == [f"{GROUND}/MVI_60{n:02d}.MP4" for n in range(8)]
    assert [row["old_utc"] for row in rows] == [f"2026-12-10T09:0{n}:15Z" for n in range(8)]
    assert [row["new_utc"] for row in rows] == [f"2026-12-10T14:0{n}:15Z" for n in range(8)]
    assert {row["rule"] for row in rows} == {"zone:America/New_York"}
    out = capsys.readouterr().out
    assert "Stored: 8 capture time(s) corrected" in out
    assert str(record) in out
    (audit,) = await _audits(db)
    assert audit.detail["record"] == str(record)
    assert audit.detail["moved"] == 8


async def test_a_record_is_a_new_file_every_time(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """Two runs in the same second must not share a file: the first one's
    old times would be gone."""
    await _eight_canon_clips(db, tmp_path, files)
    p = await tool.plan(db, library_name="GELCO")
    now = datetime(2026, 12, 12, 10, 15, 0, tzinfo=UTC)

    first = tool.write_record(p, now)
    second = tool.write_record(p, now)

    assert first.name == "GELCO-20261212T101500Z.csv"
    assert second != first
    assert first.read_text(encoding="utf-8") == second.read_text(encoding="utf-8")
    assert len(_records(tmp_path)) == 2


async def test_a_row_given_its_first_time_is_recorded_with_no_old_one(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    gelco = await _library(db, tmp_path, name="Trips / 2027", time_zone=NEW_YORK)
    files["00012.MTS"] = container(datetime(2027, 1, 15, 12, 0))
    await _asset(db, gelco, "Archive/00012.MTS", None)
    await db.commit()

    assert await tool.main(["--library", "Trips / 2027", "--reread", "--apply"]) == 0

    (record,) = _records(tmp_path)
    assert "/" not in record.name and " " not in record.name  # a library's name is not a path
    with record.open(newline="", encoding="utf-8") as handle:
        (row,) = list(csv.DictReader(handle))
    assert (row["old_utc"], row["new_utc"]) == ("", "2027-01-15T12:00:00Z")


async def test_nothing_is_stored_when_the_record_cannot_be_written(
    db: AsyncSession, tmp_path: Path, files: Files, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record is the only copy of the old times. Without it the times
    stay as they are, and the operator is told why and what to do."""
    day = await _the_day(db, tmp_path, files, time_zone=NEW_YORK)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "capture_times").write_text("a file where the folder should be")

    assert await tool.main(["--library", "GELCO", "--apply"]) == 1

    await db.refresh(day["mvi"])
    assert _as_utc(day["mvi"].captured_at) == datetime(2026, 12, 10, 9, 20, 15, tzinfo=UTC)
    assert day["mvi"].captured_rule is None
    assert await _audits(db) == []
    out = capsys.readouterr().out
    assert "Not stored" in out
    assert "Nothing was changed" in out


async def test_an_apply_that_moves_no_time_writes_no_record(
    db: AsyncSession, tmp_path: Path, files: Files
) -> None:
    """Keeping a reading beside a time that stays where it is replaces
    nothing."""
    gelco = await _library(db, tmp_path, time_zone=NEW_YORK)
    wall = datetime(2026, 12, 10, 15, 2, 11)
    files["DJI_0027.MP4"] = container(wall)
    await _asset(
        db,
        gelco,
        f"{DRONE}/DJI_0027.MP4",
        wall.replace(tzinfo=UTC),
        camera_make="DJI",
        camera_model="FC8482",
    )
    await db.commit()

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    assert _records(tmp_path) == []
    (audit,) = await _audits(db)
    assert "record" not in audit.detail
