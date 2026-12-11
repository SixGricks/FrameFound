"""The hand-run frame count fill (framefound/ops/frame_counts.py).

Written for 2026-12: the Premiere files said DJI_0027 held 5745 frames when
ffprobe counts 5746, and cuts made to the end of a Quick 30 export ran past
its last picture. The probe now keeps the container's count for a file as
it is catalogued; this fills it for the files catalogued before. The cases
that matter are what it must not do: write anything before `--apply`, stop
at a file it cannot reach, or store a count for a file that already has
one.
"""

import shutil
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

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


async def test_a_count_far_from_the_duration_is_stored_and_pointed_out(
    db: AsyncSession, ffprobe: FakeProbe, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The writer does not cut by a count more than a second away from the
    duration (a variable-rate phone clip); the report says which those are
    rather than leaving the difference to be found in Premiere."""
    gelco = await _library(db, tmp_path)
    phone = await _video(db, gelco, "Ground/IMG_0412.MOV", fps=29.97, duration_s=600.0)
    await db.commit()
    ffprobe.says["IMG_0412.MOV"] = 17500

    assert await tool.main(["--apply"]) == 0

    said = capsys.readouterr().out
    assert "1 count(s) are more than a second away from the file's duration." in said
    assert "  GELCO/Ground/IMG_0412.MOV: 17500 counted, 17982 from its duration" in said
    assert await _count_of(db, phone) == 17500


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

    assert await tool.store(db, report, None) == 0
    assert await _count_of(db, drone) == 5746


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

    assert tool.count_frames(make("seven frames.mp4")) == 7
    assert tool.count_frames(make("seven frames.mkv")) is None
    not_media = tmp_path / "MVI_5243.MP4"  # came over as 0 bytes
    not_media.write_bytes(b"")
    with pytest.raises(tool.Unreadable, match="ffprobe could not read it"):
        tool.count_frames(not_media)
