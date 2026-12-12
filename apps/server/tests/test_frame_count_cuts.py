"""Which frame counts a rough cut is held to (nle/roughcut.py over nle/fcp7.py).

Review of 2026-12, with the files the review made: each is an Asset row
holding what the probe read from a real file. A count was believed
whenever it sat within a second of duration times the declared rate, and
the cut's out point and its history were held to it. That was wrong three
ways, and each is a test here; tests/test_fcp7_high_frame_rate.py has the
same cases against the writer alone.

The fixture is cut down from tests/test_roughcut.py.
"""

import uuid
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, CutPiece, Library
from framefound.nle import roughcut
from framefound.nle.roughcut import CutIn

BASE = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'cuts.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "frame-count-cuts-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_MEDIA_ROOT", str(tmp_path))
    get_settings.cache_clear()
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        library = Library(name="GELCO", root_path="/media/gelco")
        db.add(library)
        await db.commit()
    yield {"factory": factory, "library_id": library.id}
    await engine.dispose()
    get_settings.cache_clear()


async def _clip(
    db: AsyncSession, env: dict[str, Any], name: str, fps: float, seconds: float, frame_count: int
) -> uuid.UUID:
    asset = Asset(
        library_id=env["library_id"],
        relative_path=f"To Sort/{name}",
        filename=name,
        extension=name.rsplit(".", 1)[1].lower(),
        media_type="video",
        fps=fps,
        duration_s=seconds,
        frame_count=frame_count,
        width=1920,
        height=1080,
        audio_codec="aac",
        size_bytes=10_000,
        mtime=BASE,
        availability="online",
    )
    db.add(asset)
    await db.commit()
    return asset.id


async def _cut(
    db: AsyncSession, clip_id: uuid.UUID, in_s: float, out_s: float | None = None
) -> tuple[tuple[int, int], tuple[int, int], str]:
    """One piece cut from a clip: what history recorded (in, out in ms),
    the clipitem's in and out, and the frames its `<file>` declares."""
    made = await roughcut.build_rough_cut(db, "T", [CutIn(id=str(clip_id), in_s=in_s, out_s=out_s)])
    piece = (
        (await db.execute(select(CutPiece).order_by(CutPiece.id.desc()).limit(50))).scalars().all()
    )
    recorded = next(p for p in piece if str(p.cut_id) == made.cut_id)
    root = ET.fromstring(made.xml.split("\n", 2)[2])  # noqa: S314 - our own output
    [item] = [i for i in root.iter("clipitem") if "-v" in (i.get("id") or "")]
    in_out = (int(item.findtext("in") or -1), int(item.findtext("out") or -1))
    return (recorded.in_ms, recorded.out_ms), in_out, item.findtext("file/duration") or ""


async def test_a_variable_rate_phone_clip_is_cut_by_its_duration(env: dict[str, Any]) -> None:
    """60 s, 1770 frames, 29.516 a second on average, declared at 30. Its
    count read at 30 is 59.0 s: a cut from 55 s to the end was recorded and
    written as 55 to 59 s, and one starting at 59.2 s was refused with
    'the clip is 59s long' although that picture is there."""
    async with env["factory"]() as db:
        phone = await _clip(db, env, "IMG_0412.MOV", 29.516, 60.0, 1770)
        assert await _cut(db, phone, 55.0) == ((55_000, 60_000), (1650, 1800), "1800")
        recorded, _, _ = await _cut(db, phone, 59.2, 59.9)
        assert recorded == (59_200, 59_900)

        # The other way: 1812 frames of a clip that runs at 30.2. A cut to
        # the end was written with out 1812 at 30 a second, 0.4 s past the
        # end of the media.
        fast = await _clip(db, env, "IMG_0413.MOV", 30.2, 60.0, 1812)
        assert await _cut(db, fast, 55.0) == ((55_000, 60_000), (1650, 1800), "1800")


async def test_a_trimmed_copy_is_not_cut_past_the_frames_it_shows(env: dict[str, Any]) -> None:
    """Trimmed without re-encoding: 615 frames in its table, 600 shown, a
    20.03 s file. A count like that is no longer stored; one that is on a
    row all the same is not what the cut is held to. It was: out 615 with a
    file of 615 frames, and 20.521 s in history."""
    async with env["factory"]() as db:
        trimmed = await _clip(db, env, "trimmed.mp4", 29.97, 20.03, 615)
        recorded, (in_frame, out_frame), in_file = await _cut(db, trimmed, 15.0)
    assert recorded == (15_000, 20_030)
    assert in_frame == 449 and out_frame <= 600
    assert in_file == "600"


async def test_a_cut_ends_on_the_last_picture_however_long_the_sound_runs(
    env: dict[str, Any],
) -> None:
    """900 frames (30.03 s) under 31.5 s of music. The count was thrown away
    for being more than a second from the container's length, and the cut
    ran to out 943 with a file of 944 frames."""
    async with env["factory"]() as db:
        export = await _clip(db, env, "Quick 30 with music.mp4", 29.97, 31.5, 900)
        assert await _cut(db, export, 25.0) == ((25_000, 30_030), (749, 900), "900")
        assert await _cut(db, export, 25.0, 31.5) == ((25_000, 30_030), (749, 900), "900")
