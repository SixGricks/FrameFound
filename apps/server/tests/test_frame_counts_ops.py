"""The hand-run frame count fill (framefound/ops/frame_counts.py).

Written for 2026-12: the Premiere files said DJI_0027 held 5745 frames when
ffprobe counts 5746, and cuts made to the end of a Quick 30 export ran past
its last picture. The probe now keeps the container's count for a file as
it is catalogued; this fills it for the files catalogued before. The cases
that matter are what it must not do: write anything before `--apply`, stop
at a file it cannot reach, or store a count for a file that already has
one.
"""

import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, AuditLog, Library
from framefound.ops import frame_counts as tool

BASE = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'fc.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "fc-test-secret")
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


class FakeProbe:
    """Stands in for ffprobe: `says` holds, per file name, a count, None for
    a container that keeps none, or a sentence for a file it cannot read.
    `asked` is the files it was asked about, in order."""

    def __init__(self) -> None:
        self.says: dict[str, int | str | None] = {}
        self.asked: list[str] = []

    def __call__(self, path: Path) -> int | None:
        self.asked.append(path.name)
        answer = self.says[path.name]
        if isinstance(answer, str):
            raise tool.Unreadable(answer)
        return answer


@pytest.fixture()
def ffprobe(monkeypatch: pytest.MonkeyPatch) -> FakeProbe:
    probe = FakeProbe()
    monkeypatch.setattr(tool, "count_frames", probe)
    monkeypatch.setattr(tool.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    return probe


async def _library(db: AsyncSession, root: Path, name: str = "GELCO") -> Library:
    (root / name).mkdir(parents=True, exist_ok=True)
    library = Library(name=name, root_path=str(root / name))
    db.add(library)
    await db.flush()
    return library


async def _video(db: AsyncSession, library: Library, rel: str, **kwargs: object) -> Asset:
    """A catalogued video; its file is on disk unless `on_disk=False`."""
    on_disk = kwargs.pop("on_disk", True)
    fields: dict = {
        "media_type": "video",
        "availability": "online",
        "processing_status": "ready",
        "fps": 59.94,
        "duration_s": 95.862433,
        **kwargs,
    }
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=PurePosixPath(rel).name,
        extension=PurePosixPath(rel).suffix.lstrip(".").lower(),
        size_bytes=1000,
        mtime=BASE,
        **fields,
    )
    db.add(asset)
    await db.flush()
    if on_disk:
        path = Path(library.root_path) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return asset


async def _count_of(db: AsyncSession, asset: Asset) -> int | None:
    return (
        await db.execute(
            select(Asset.frame_count)
            .where(Asset.id == asset.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def test_the_report_says_what_it_would_fill_and_what_differs(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """DJI_0027 is the brief's clip: 5746 frames counted, 5745 from its
    duration. The interview's count agrees with its duration. Nothing is
    written until --apply."""
    gelco = await _library(db, tmp_path)
    drone = await _video(db, gelco, "Coatesville CC/2026/Drone/DJI_0027.MP4")
    talk = await _video(
        db, gelco, "Coatesville CC/2026/Interview/MVI_5218.MP4", fps=29.97, duration_s=60.06
    )
    await db.commit()
    ffprobe.says.update({"DJI_0027.MP4": 5746, "MVI_5218.MP4": 1800})

    assert await tool.main(["--library", "GELCO"]) == 0

    said = capsys.readouterr().out
    assert "To fill: 2" in said and "  GELCO: 2" in said
    assert "Of those, 1 differ from duration times rate" in said
    assert "     1  +1 frame" in said
    assert (
        "GELCO/Coatesville CC/2026/Drone/DJI_0027.MP4: 5746 counted, 5745 from its duration (+1)"
    ) in said
    assert "Dry run: 2 to fill. Re-run with --apply to store them." in said
    assert await _count_of(db, drone) is None and await _count_of(db, talk) is None
    assert (await db.execute(select(AuditLog))).first() is None


async def test_apply_stores_the_counts_and_records_it(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gelco = await _library(db, tmp_path)
    drone = await _video(db, gelco, "Coatesville CC/2026/Drone/DJI_0027.MP4")
    talk = await _video(db, gelco, "Interview/MVI_5218.MP4", fps=29.97, duration_s=60.06)
    await db.commit()
    ffprobe.says.update({"DJI_0027.MP4": 5746, "MVI_5218.MP4": 1800})

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    assert "Stored the frame count of 2 file(s)." in capsys.readouterr().out
    assert await _count_of(db, drone) == 5746
    assert await _count_of(db, talk) == 1800
    audit = (await db.execute(select(AuditLog))).scalars().one()
    assert audit.event == "frame_counts.filled"
    assert audit.detail == {
        "library": "GELCO",
        "filled": 2,
        "libraries": {"GELCO": 2},
        "differ_from_duration": 1,
        "no_count": 0,
        "count_not_kept": 0,
        "could_not_be_read": 0,
    }
    # A second run finds nothing left to ask about, and records nothing.
    assert await tool.main(["--library", "GELCO", "--apply"]) == 0
    assert "Nothing to store." in capsys.readouterr().out
    assert len((await db.execute(select(AuditLog))).scalars().all()) == 1


async def test_only_online_videos_without_a_count_are_asked_about(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path
) -> None:
    gelco = await _library(db, tmp_path)
    wanted = await _video(db, gelco, "Drone/DJI_0049.MP4")
    await _video(db, gelco, "Drone/DJI_0010.MP4", frame_count=1802)  # probed since 0037
    await _video(db, gelco, "Drone/DJI_0011.MP4", availability="missing", on_disk=False)
    await _video(db, gelco, "Photo/IMG_0001.JPG", media_type="image", fps=None, duration_s=None)
    await _video(db, gelco, "Audio/voice.wav", media_type="audio", fps=None)
    original = await _video(db, gelco, "Interview/x.MOV", frame_count=10)
    await _video(db, gelco, "Interview/Proxies/x_Proxy.mp4", proxy_of_id=original.id)
    intel = await _library(db, tmp_path, "Intel")
    elsewhere = await _video(db, intel, "2026/walk.MP4")
    await db.flush()

    found, over, offline = await tool.candidates(db, library_name="GELCO")
    assert [c.asset_id for c in found] == [wanted.id]
    assert (over, offline) == (0, 1)
    assert found[0].shown == "GELCO/Drone/DJI_0049.MP4"

    everywhere, _, _ = await tool.candidates(db)
    assert [c.asset_id for c in everywhere] == [wanted.id, elsewhere.id]


async def test_a_file_that_cannot_be_read_is_counted_and_the_rest_carry_on(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One file gone from the share, one ffprobe cannot read, one in a
    container that keeps no count: each is reported, none stops the run,
    and none is given a count."""
    gelco = await _library(db, tmp_path)
    gone = await _video(db, gelco, "Drone/DJI_0001.MP4", on_disk=False)
    broken = await _video(db, gelco, "Drone/DJI_0002.MP4")
    matroska = await _video(db, gelco, "Drone/screen.mkv", fps=30.0, duration_s=10.0)
    good = await _video(db, gelco, "Drone/DJI_0063.MP4")
    await db.commit()
    ffprobe.says.update(
        {"DJI_0002.MP4": "ffprobe could not read it", "screen.mkv": None, "DJI_0063.MP4": 5746}
    )

    assert await tool.main(["--apply"]) == 0

    said = capsys.readouterr().out
    assert ffprobe.asked == ["DJI_0002.MP4", "DJI_0063.MP4", "screen.mkv"]  # not the missing one
    assert "To fill: 1" in said
    assert (
        "No count in the container, left without one: 1 (for example GELCO/Drone/screen.mkv)"
        in said
    )
    assert "Could not be read: 2" in said
    assert "     1  not there (is the share mounted?)" in said
    assert "     1  ffprobe could not read it" in said
    assert await _count_of(db, good) == 5746
    for left in (gone, broken, matroska):
        assert await _count_of(db, left) is None
    audit = (await db.execute(select(AuditLog))).scalars().one()
    assert (audit.detail["filled"], audit.detail["no_count"]) == (1, 1)
    assert audit.detail["could_not_be_read"] == 2


async def test_a_variable_rate_clip_is_named_as_one(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A phone clip that dropped frames: 1770 of them in 60 s, 29.516 a
    second on average, on a timeline that counts it at 30. The writer does
    not cut by that count, and the report says which files those are and
    why, where it used to list this one only as '-28 frames'."""
    gelco = await _library(db, tmp_path)
    phone = await _video(db, gelco, "Ground/IMG_0412.MOV", fps=29.516, duration_s=60.0)
    part = await _video(db, gelco, "Ground/screen.mp4", fps=29.97, duration_s=600.0)
    drone = await _video(db, gelco, "Drone/DJI_0027.MP4")
    await db.commit()
    ffprobe.says.update({"IMG_0412.MOV": 1770, "screen.mp4": 450, "DJI_0027.MP4": 5746})

    assert await tool.main(["--apply"]) == 0

    said = capsys.readouterr().out
    assert (
        "Of those, 2 will not be used for cuts, which keep using the duration for these files:"
        in said
    )
    assert "     1  variable frame rate" in said
    assert "     1  under half the frames its duration holds" in said
    assert (
        "  GELCO/Ground/IMG_0412.MOV: 1770 counted, 1800 from its duration (variable frame rate)"
    ) in said
    assert (
        "  GELCO/Ground/screen.mp4: 450 counted, 17982 from its duration "
        "(under half the frames its duration holds)"
    ) in said
    assert "more than a second away" not in said
    # What the container says is still stored; the writer decides each time.
    assert await _count_of(db, phone) == 1770
    assert await _count_of(db, part) == 450
    assert await _count_of(db, drone) == 5746


async def test_limit_leaves_the_rest_for_another_run(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gelco = await _library(db, tmp_path)
    first = await _video(db, gelco, "Drone/DJI_0027.MP4")
    second = await _video(db, gelco, "Drone/DJI_0049.MP4")
    await db.commit()
    ffprobe.says.update({"DJI_0027.MP4": 5746, "DJI_0049.MP4": 5746})

    assert await tool.main(["--limit", "1", "--apply"]) == 0

    assert "(and 1 more past --limit, left for another run)" in capsys.readouterr().out
    assert ffprobe.asked == ["DJI_0027.MP4"]
    assert await _count_of(db, first) == 5746 and await _count_of(db, second) is None


async def test_a_count_that_arrived_meanwhile_is_kept(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path
) -> None:
    """A rescan can probe the file again while a long run is asking about
    the others; the probe's count is the newer one and is not written over."""
    gelco = await _library(db, tmp_path)
    drone = await _video(db, gelco, "Drone/DJI_0027.MP4")
    await db.commit()
    ffprobe.says["DJI_0027.MP4"] = 5745
    found, _, _ = await tool.candidates(db)
    report = await tool.survey(found, quiet=True)
    drone.frame_count = 5746  # the probe got there first
    await db.commit()

    assert await tool.store(db, report.counted) == 0
    assert await _count_of(db, drone) == 5746


# --- review of 2026-12 -------------------------------------------------------------


def _ffprobe_says(monkeypatch: pytest.MonkeyPatch, answers: dict[str, dict[str, Any]]) -> list[str]:
    """Run the real `count_frames` over what ffprobe would print for each
    file name: `answers` holds the video stream's fields. Returns the list
    the asked file names are added to."""
    asked: list[str] = []

    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        name = Path(argv[-1]).name
        asked.append(name)
        stream = {
            "avg_frame_rate": "30000/1001",
            "r_frame_rate": "30000/1001",
            "start_time": "0.000000",
            **answers[name],
        }
        printed = {"streams": [stream], "format": {"start_time": "0.000000"}}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(printed).encode(), stderr=b"")

    monkeypatch.setattr(tool.subprocess, "run", run)
    monkeypatch.setattr(tool.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    return asked


async def test_a_count_the_catalogue_cannot_hold_does_not_stop_the_rest(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A damaged sample table said 2,415,919,104 frames. PostgreSQL refuses
    that in an INTEGER column, so `--apply` stopped with a traceback and
    stored nothing for any file, on every run. SQLite stores it, so this
    looks at the values: the two good files get their counts, the odd one
    gets none and is named with the reason."""
    gelco = await _library(db, tmp_path)
    first = await _video(db, gelco, "Drone/a_good.mp4", fps=30.0, duration_s=0.5)
    odd = await _video(db, gelco, "Drone/odd.mp4", fps=30.0, duration_s=0.5)
    last = await _video(db, gelco, "Drone/z_good.mp4", fps=30.0, duration_s=0.5)
    await db.commit()
    half_a_second = {"duration": "0.500000", "avg_frame_rate": "30/1", "r_frame_rate": "30/1"}
    asked = _ffprobe_says(
        monkeypatch,
        {
            "a_good.mp4": {"nb_frames": "15", **half_a_second},
            "odd.mp4": {"nb_frames": "2415919104", **half_a_second},
            "z_good.mp4": {"nb_frames": "15", **half_a_second},
        },
    )

    assert await tool.main(["--library", "GELCO", "--apply"]) == 0

    said = capsys.readouterr().out
    assert asked == ["a_good.mp4", "odd.mp4", "z_good.mp4"]
    assert "To fill: 2" in said
    assert "Count not kept: 1" in said
    assert (
        "  GELCO/Drone/odd.mp4: it lists 2,415,919,104 frames, more than any recording holds"
    ) in said
    assert "Stored the frame count of 2 file(s)." in said
    assert [await _count_of(db, a) for a in (first, odd, last)] == [15, None, 15]
    audit = (await db.execute(select(AuditLog))).scalars().one()
    assert (audit.detail["filled"], audit.detail["count_not_kept"]) == (2, 1)


async def test_a_count_that_is_not_the_pictures_length_is_named_with_its_reason(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The count is checked where the video stream's own length is known.
    An export whose music runs a second and a half past its picture keeps
    its 900. A file trimmed without re-encoding (615 listed, 600 shown) and
    a fragmented one (the 30 of its first fragment) get no count."""
    gelco = await _library(db, tmp_path)
    export = await _video(db, gelco, "Exports/Quick 30.mp4", fps=29.97, duration_s=31.5)
    trimmed = await _video(db, gelco, "Exports/trimmed.mp4", fps=29.97, duration_s=20.03)
    fragmented = await _video(db, gelco, "Screen/capture.mp4", fps=29.968, duration_s=20.021354)
    await db.commit()
    _ffprobe_says(
        monkeypatch,
        {
            "Quick 30.mp4": {"nb_frames": "900", "duration": "30.030000"},
            "trimmed.mp4": {"nb_frames": "615", "duration": "20.030000"},
            "capture.mp4": {
                "nb_frames": "30",
                "duration": "20.021354",
                "avg_frame_rate": "1152000/38441",
                "r_frame_rate": "30/1",
            },
        },
    )

    assert await tool.main(["--apply"]) == 0

    said = capsys.readouterr().out
    assert "To fill: 1" in said
    assert (
        "Count not kept: 2 (not the length of the file's picture; "
        "cuts keep using the duration for these files)"
    ) in said
    assert (
        "  GELCO/Exports/trimmed.mp4: it lists 615 frames, and its picture is 600 frames long"
    ) in said
    assert (
        "  GELCO/Screen/capture.mp4: it lists 30 frames, and its picture is 600 frames long"
    ) in said
    # The export's count is one the writer goes by, so it is not listed as unused.
    assert "cuts keep using the duration for these files:" not in said
    assert await _count_of(db, export) == 900
    assert await _count_of(db, trimmed) is None and await _count_of(db, fragmented) is None


async def test_a_limited_run_carries_on_after_the_last_file_it_asked(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Three AVCHD clips keep no count and sort before the drone clip. Every
    run with --limit 3 asked about those three again and never reached the
    fourth file, however often it was run."""
    gelco = await _library(db, tmp_path)
    for n in range(3):
        await _video(db, gelco, f"AVCHD/0000{n}.MTS")
    drone = await _video(db, gelco, "Coatesville CC/2026-12-10/DJI_0027.MP4")
    intel = await _library(db, tmp_path, "Intel")
    walk = await _video(db, intel, "2026/walk.MP4")
    await db.commit()
    ffprobe.says.update(
        {"00000.MTS": None, "00001.MTS": None, "00002.MTS": None, "DJI_0027.MP4": 5746}
    )
    ffprobe.says["walk.MP4"] = 5746

    assert await tool.main(["--library", "GELCO", "--limit", "3", "--apply"]) == 0

    said = capsys.readouterr().out
    assert ffprobe.asked == ["00000.MTS", "00001.MTS", "00002.MTS"]
    assert "(and 1 more past --limit, left for another run)" in said
    assert "Last file asked: GELCO/AVCHD/00002.MTS" in said
    assert "To carry on from there, add: --after GELCO/AVCHD/00002.MTS" in said
    assert await _count_of(db, drone) is None

    # Carrying on reaches the fourth file. Without --library the order is
    # the report's: by library, then by path.
    ffprobe.asked.clear()
    assert await tool.main(["--limit", "1", "--apply", "--after", "GELCO/AVCHD/00002.MTS"]) == 0

    said = capsys.readouterr().out
    assert ffprobe.asked == ["DJI_0027.MP4"]
    assert await _count_of(db, drone) == 5746
    last = "GELCO/Coatesville CC/2026-12-10/DJI_0027.MP4"
    assert f"Last file asked: {last}" in said
    assert f"To carry on from there, add: --after '{last}'" in said  # quoted for a shell

    ffprobe.asked.clear()
    assert await tool.main(["--limit", "1", "--apply", "--after", last]) == 0

    said = capsys.readouterr().out
    assert ffprobe.asked == ["walk.MP4"]
    assert await _count_of(db, walk) == 5746
    assert "Last file asked: Intel/2026/walk.MP4" in said
    assert "To carry on" not in said  # nothing is left past it


async def test_after_must_be_a_file_as_the_report_names_it(
    db: AsyncSession, tmp_path: Path
) -> None:
    await _library(db, tmp_path)
    await db.commit()
    with pytest.raises(SystemExit, match="does not start with a library's name"):
        await tool.candidates(db, after="AVCHD/00002.MTS")
    with pytest.raises(SystemExit, match="is not in the library 'GELCO'"):
        await tool.candidates(db, library_name="GELCO", after="Intel/2026/walk.MP4")


def _remember_sessions(monkeypatch: pytest.MonkeyPatch) -> list[AsyncSession]:
    """Every database session the tool opens, so a test can look at them
    while the tool is in the middle of its work."""
    opened: list[AsyncSession] = []
    real = tool.async_sessionmaker

    def remembering(*args: Any, **kwargs: Any) -> Any:
        factory = real(*args, **kwargs)

        def make() -> AsyncSession:
            session = factory()
            opened.append(session)
            return session

        return make

    monkeypatch.setattr(tool, "async_sessionmaker", remembering)
    return opened


async def test_no_transaction_is_held_open_while_files_are_asked(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One ffprobe per file over a share can take hours. The tool's
    connection sat 'idle in transaction' for all of it, holding a lock on
    the assets table against the next migration."""
    gelco = await _library(db, tmp_path)
    clips = [await _video(db, gelco, f"Drone/DJI_000{n}.MP4") for n in range(5)]
    await db.commit()
    opened = _remember_sessions(monkeypatch)
    monkeypatch.setattr(tool, "STORE_EVERY", 2)
    in_transaction: list[bool] = []

    def asked(path: Path) -> int:
        in_transaction.extend(session.in_transaction() for session in opened)
        return 5746

    monkeypatch.setattr(tool, "count_frames", asked)

    assert await tool.main(["--apply"]) == 0

    assert len(in_transaction) == 5 and not any(in_transaction)
    assert [await _count_of(db, clip) for clip in clips] == [5746] * 5
    audit = (await db.execute(select(AuditLog))).scalars().one()  # one row, not one a batch
    assert audit.detail["filled"] == 5 and "interrupted" not in audit.detail


async def test_a_run_cut_short_keeps_the_counts_it_had_stored(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing was stored until the last file had been asked, so Ctrl-C (or
    the Mac sleeping, or the share dropping) on file five of five threw
    away the four counts already read. Counts are now stored as the run
    goes, a batch at a time, and what was stored is on record."""
    gelco = await _library(db, tmp_path)
    clips = [await _video(db, gelco, f"Drone/DJI_000{n}.MP4") for n in range(5)]
    await db.commit()
    monkeypatch.setattr(tool, "STORE_EVERY", 2)

    def stopped_on_the_fifth(path: Path) -> int:
        if path.name == "DJI_0004.MP4":
            raise KeyboardInterrupt
        return 5746

    monkeypatch.setattr(tool, "count_frames", stopped_on_the_fifth)

    with pytest.raises(KeyboardInterrupt):
        await tool.main(["--apply"])

    assert [await _count_of(db, clip) for clip in clips] == [5746, 5746, 5746, 5746, None]
    audit = (await db.execute(select(AuditLog))).scalars().one()
    assert audit.event == "frame_counts.filled"
    assert (audit.detail["filled"], audit.detail["interrupted"]) == (4, True)

    # The next run asks only about what is left.
    monkeypatch.setattr(tool, "count_frames", ffprobe)
    ffprobe.says["DJI_0004.MP4"] = 5746
    assert await tool.main(["--apply"]) == 0
    assert ffprobe.asked == ["DJI_0004.MP4"]
    assert await _count_of(db, clips[4]) == 5746


async def test_a_report_cut_short_stores_and_records_nothing(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gelco = await _library(db, tmp_path)
    clips = [await _video(db, gelco, f"Drone/DJI_000{n}.MP4") for n in range(3)]
    await db.commit()
    monkeypatch.setattr(tool, "STORE_EVERY", 1)

    def stopped_on_the_third(path: Path) -> int:
        if path.name == "DJI_0002.MP4":
            raise KeyboardInterrupt
        return 5746

    monkeypatch.setattr(tool, "count_frames", stopped_on_the_third)

    with pytest.raises(KeyboardInterrupt):
        await tool.main([])

    assert [await _count_of(db, clip) for clip in clips] == [None, None, None]
    assert (await db.execute(select(AuditLog))).first() is None


async def test_an_unknown_library_is_an_error(db: AsyncSession) -> None:
    with pytest.raises(SystemExit, match="GELKO"):
        await tool.candidates(db, library_name="GELKO")


async def test_without_ffprobe_it_says_so_and_asks_nothing(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(tool.shutil, "which", lambda _name: None)
    assert await tool.main(["--apply"]) == 1
    assert "ffprobe is not installed" in capsys.readouterr().out


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_ffprobe_gives_the_containers_count_without_decoding(tmp_path: Path) -> None:
    """Against real files: an MP4 says how many frames it holds, Matroska
    does not, and a file that is not media is an error, not a count."""

    def make(name: str) -> Path:
        out = tmp_path / name
        subprocess.run(  # noqa: S603
            [  # noqa: S607
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=60000/1001",
                "-frames:v",
                "7",
                "-pix_fmt",
                "yuv420p",
                str(out),
            ],
            check=True,
            timeout=120,
        )
        return out

    seven = make("seven frames.mp4")
    assert tool.count_frames(seven) == 7
    assert tool.count_frames(make("seven frames.mkv")) is None
    # A fragmented copy lists no frames in its table at all, or only its
    # first fragment's; either way it is not given the count of a part.
    fragmented = tmp_path / "fragmented.mp4"
    subprocess.run(  # noqa: S603
        ["ffmpeg", "-y", "-v", "error", "-i", str(seven), "-c", "copy", "-movflags",  # noqa: S607
         "frag_keyframe+empty_moov", "-frag_duration", "30000", str(fragmented)],
        check=True,
        timeout=120,
    )  # fmt: skip
    try:
        assert tool.count_frames(fragmented) is None
    except tool.NotKept as refused:
        assert "its picture is 7 frames long" in str(refused)
    not_media = tmp_path / "MVI_5243.MP4"  # came over as 0 bytes
    not_media.write_bytes(b"")
    with pytest.raises(tool.Unreadable, match="ffprobe could not read it"):
        tool.count_frames(not_media)
