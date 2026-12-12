"""A file's frame count on its way from the probe to the catalogue.

Review of 2026-12. Out points are held to `Asset.frame_count`, and nothing
checked that ingest stores it: taking "frame_count" out of the list of
fields the metadata stage copies from the probe left every test passing.
The only test that the probe returns a count at all needed both ExifTool
and FFmpeg, and CI installs neither. These need no media tool.

The second half is the count the catalogue cannot hold. A damaged sample
table said 2,415,919,104 frames; PostgreSQL refuses that in an INTEGER
column, and it refused the clip's whole metadata update with it, so the
clip ended `metadata_failed` with no duration either. SQLite stores any
number, so these look at the value.

The fixture is the one tests/test_pipeline_chain.py drives the stage with,
and like it these hand the stage a path that is not there: the probe is
stood in for, and the stage goes on with a file it could not look at.
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Library
from framefound.processing import probe
from framefound.processing import tasks as task_module


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'ingest.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "ingest-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    get_settings.cache_clear()
    (tmp_path / "data").mkdir()

    # Nothing downstream is queued for real.
    for name in ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"):
        monkeypatch.setattr(getattr(task_module, name), "delay", lambda _asset_id: None)

    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    root = tmp_path / "lib"
    root.mkdir()
    async with factory() as db:
        library = Library(name="GELCO", root_path=str(root), generate_proxies=False)
        db.add(library)
        await db.commit()
        yield {"db": db, "library": library, "factory": factory}
    await engine.dispose()
    get_settings.cache_clear()


async def _video(env: dict, name: str) -> Asset:
    asset = Asset(
        library_id=env["library"].id,
        relative_path=name,
        filename=name,
        extension=name.rsplit(".", 1)[-1],
        media_type="video",
        size_bytes=10,
        mtime=datetime.now(UTC),
    )
    env["db"].add(asset)
    await env["db"].commit()
    return asset


async def _stored(env: dict, asset: Asset) -> Any:
    """The row as another session reads it: what was committed, not what
    this session still holds in memory."""
    async with env["factory"]() as other:
        columns = (Asset.frame_count, Asset.duration_s, Asset.fps, Asset.processing_status)
        return (await other.execute(select(*columns).where(Asset.id == asset.id))).one()


async def test_the_metadata_stage_stores_the_frame_count_the_probe_read(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DJI_0027: the probe reads 5746, and that is what a cut is held to."""
    read = {
        "duration_s": 95.862433,
        "fps": 59.94,
        "video_codec": "hevc",
        "width": 3840,
        "height": 2160,
        "frame_count": 5746,
    }
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: dict(read))
    asset = await _video(env, "DJI_0027.MP4")

    await task_module._extract(env["db"], asset, env["library"], Path("unused"))

    assert tuple(await _stored(env, asset)) == (5746, 95.862433, 59.94, "ready")


def _ffprobe_prints(monkeypatch: pytest.MonkeyPatch, nb_frames: str, seconds: str) -> None:
    """The real probe, over what ffprobe would print for one 30 fps clip."""
    answer = {
        "format": {"duration": seconds, "start_time": "0.000000"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "width": 160,
                "height": 90,
                "avg_frame_rate": "30/1",
                "r_frame_rate": "30/1",
                "start_time": "0.000000",
                "duration": seconds,
                "nb_frames": nb_frames,
            }
        ],
    }
    monkeypatch.setattr(probe.shutil, "which", lambda _name: "/usr/bin/ffprobe")
    monkeypatch.setattr(probe, "_run_json_tool", lambda _argv: answer)
    monkeypatch.setattr(probe, "probe_exiftool", lambda _path: {})


async def test_a_clip_whose_table_says_billions_of_frames_is_still_catalogued(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """15 frames whose sample table says 0x90000000. The clip plays, and it
    was catalogued before counts were read. It ends `ready` with its
    duration and rate, and with no count."""
    _ffprobe_prints(monkeypatch, "2415919104", "0.500000")
    asset = await _video(env, "odd.mp4")

    await task_module._extract(env["db"], asset, env["library"], Path("unused"))

    assert tuple(await _stored(env, asset)) == (None, 0.5, 30.0, "ready")


async def test_the_real_probes_count_reaches_the_row(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same path with a count that is the picture's length: probe,
    stage and column together, with no media tool."""
    _ffprobe_prints(monkeypatch, "15", "0.500000")
    asset = await _video(env, "fifteen.mp4")

    await task_module._extract(env["db"], asset, env["library"], Path("unused"))

    assert tuple(await _stored(env, asset)) == (15, 0.5, 30.0, "ready")
