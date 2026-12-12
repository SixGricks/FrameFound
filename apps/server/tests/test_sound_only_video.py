"""A sound-only file with a video extension (processing/derivatives.py).

A voice memo saved as .mp4, or a sound-only .mov, is catalogued as a video
by its name. There is no picture in it, so the poster ffmpeg was asked for
failed, the failure was written on the derivative, and the thumbnail stage
counted a healthy file as one it could not serve. Five of them after ten
good files put "Making thumbnails is failing: 5 of the last 5 files failed"
on every page, and nothing but five other files going through took it down:
reprocessing the same files failed the same way. Such a file is sound; it
gets a waveform, and no poster is tried.
"""

import shutil
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Derivative, Job, Library
from framefound.processing import derivatives, ffmpeg, health
from framefound.processing.probe import probe_media

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
NO_PICTURE = "The file could not be processed"


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'sound.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "sound-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_MIN_FREE_GB", "0")
    (tmp_path / "data").mkdir()
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        library = Library(name="GELCO", root_path=str(tmp_path))
        session.add(library)
        await session.flush()
        session.info["library_id"] = library.id
        session.info["data_dir"] = tmp_path / "data"
        yield session
    await engine.dispose()
    get_settings.cache_clear()


@pytest.fixture()
def no_media_tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """ffmpeg as it behaves on these files, without ffmpeg (CI has none):
    a poster cannot be made from a file with no picture, a waveform can be
    drawn from any sound, and nothing can be made when it is not installed
    (`calls["installed"]` emptied)."""
    calls: dict[str, list[str]] = {"poster": [], "waveform": [], "installed": ["yes"]}

    def extract_poster(src: Path, dst: Path, at_seconds: float, max_width: int = 1920) -> None:
        calls["poster"].append(src.name)
        raise ffmpeg.FfmpegError(
            "ffmpeg is not installed" if not calls["installed"] else NO_PICTURE
        )

    def render_waveform(src: Path, dst: Path, width: int = 1200, height: int = 160) -> None:
        calls["waveform"].append(src.name)
        if not calls["installed"]:
            raise ffmpeg.FfmpegError("ffmpeg is not installed")
        dst.write_bytes(b"png")

    monkeypatch.setattr(ffmpeg, "extract_poster", extract_poster)
    monkeypatch.setattr(ffmpeg, "render_waveform", render_waveform)
    return calls


async def _asset(db: AsyncSession, name: str, **fields: object) -> Asset:
    values: dict[str, object] = {
        "media_type": "video",
        "video_codec": None,
        "audio_codec": "aac",
        "duration_s": 6.0,
        **fields,
    }
    asset = Asset(
        library_id=db.info["library_id"],
        relative_path=f"To Sort/{name}",
        filename=name,
        extension=name.rsplit(".", 1)[-1].lower(),
        size_bytes=1000,
        mtime=NOW,
        availability="online",
        processing_status="ready",
        **values,
    )
    db.add(asset)
    await db.flush()
    return asset


async def _thumbnail_stage(db: AsyncSession, asset: Asset, minutes_ago: float) -> None:
    """The thumbnail stage's turn on `asset`, as the worker's task shell
    leaves it: the derivatives, and a job row that ended `succeeded`."""
    await derivatives.generate_visuals(
        db, db.info["data_dir"], asset, Path("/nowhere") / asset.filename
    )
    db.add(
        Job(
            task_name="generate_derivatives",
            asset_id=asset.id,
            status="succeeded",
            started_at=NOW - timedelta(minutes=minutes_ago),
            finished_at=NOW - timedelta(minutes=minutes_ago),
        )
    )
    await db.flush()


async def _made(db: AsyncSession, asset: Asset) -> dict[str, str]:
    rows = await db.execute(
        select(Derivative.kind, Derivative.status).where(Derivative.asset_id == asset.id)
    )
    return {str(kind): str(status) for kind, status in rows}


async def test_a_sound_only_mp4_gets_a_waveform_and_no_poster(
    db: AsyncSession, no_media_tools: dict[str, list[str]]
) -> None:
    memo = await _asset(db, "voice_memo.mp4")
    await _thumbnail_stage(db, memo, 5)
    assert await _made(db, memo) == {"waveform": "ready"}
    assert no_media_tools == {"poster": [], "waveform": ["voice_memo.mp4"], "installed": ["yes"]}


async def test_a_failed_poster_from_before_is_taken_off_a_sound_only_file(
    db: AsyncSession, no_media_tools: dict[str, list[str]]
) -> None:
    """Files read before this rule carry the failed poster. Reprocessing
    one must leave nothing that still counts it as a failure."""
    memo = await _asset(db, "audio_only.mov")
    db.add(
        Derivative(
            asset_id=memo.id,
            kind="poster",
            relative_path=derivatives.derivative_relpath(memo.id, "poster", "jpeg"),
            media_format="jpeg",
            status="failed",
            error=NO_PICTURE,
        )
    )
    await db.flush()
    await _thumbnail_stage(db, memo, 5)
    assert await _made(db, memo) == {"waveform": "ready"}


async def test_a_video_the_probe_could_not_read_is_still_given_a_poster(
    db: AsyncSession, no_media_tools: dict[str, list[str]]
) -> None:
    """No codec of either kind means the probe did not run, not that the
    file is sound: the poster is tried as before, and so is one for a file
    with a picture."""
    unread = await _asset(db, "unread.mp4", audio_codec=None)
    clip = await _asset(db, "MVI_5218.MP4", video_codec="h264")
    for asset in (unread, clip):
        await _thumbnail_stage(db, asset, 5)
        assert await _made(db, asset) == {"poster": "failed"}
    # Blackmagic RAW with no decoder here: ffprobe names its sound and not
    # its picture. It is still a clip, with its own known-limit message.
    raw = await _asset(db, "A001_C002.braw", audio_codec="pcm_s24le")
    await _thumbnail_stage(db, raw, 5)
    assert await _made(db, raw) == {"poster": "failed"}
    assert no_media_tools["waveform"] == []


async def test_five_sound_only_files_do_not_make_thumbnails_a_failing_stage(
    db: AsyncSession, no_media_tools: dict[str, list[str]]
) -> None:
    for index in range(10):
        db.add(
            Job(
                task_name="generate_derivatives",
                asset_id=(await _asset(db, f"MVI_52{index:02}.MP4", video_codec="h264")).id,
                status="succeeded",
                started_at=NOW - timedelta(minutes=60 - index),
            )
        )
    for index in range(5):
        await _thumbnail_stage(db, await _asset(db, f"voice_only_{index}.mp4"), 30 - index)
    assert await health.stage_alerts(db, now=NOW) == []
    assert await health.stage_alerts(db, now=NOW + timedelta(days=30)) == []

    # A stage that really cannot work is still reported: ffmpeg missing
    # fails the poster of five clips that do have a picture.
    no_media_tools["installed"].clear()
    for index in range(5):
        clip = await _asset(db, f"MVI_53{index:02}.MP4", video_codec="h264")
        await _thumbnail_stage(db, clip, 10 - index)
    [alert] = await health.stage_alerts(db, now=NOW)
    assert alert.label == "Making thumbnails"
    assert (alert.in_a_row, alert.error) == (5, "ffmpeg is not installed")


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)
@pytest.mark.parametrize("name", ["voice_only.mp4", "audio_only.mov"])
async def test_a_real_sound_only_file_gets_a_waveform(
    db: AsyncSession, tmp_path: Path, name: str
) -> None:
    """The same with ffmpeg's own files and the real stage: the probe reads
    sound and no picture, and the stage draws the waveform."""
    source = tmp_path / name
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", "aac"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", *tone, str(source)], check=True, timeout=120)  # noqa: S603, S607
    fields = probe_media(source, "video")
    assert fields.get("video_codec") is None and fields.get("audio_codec") == "aac"
    memo = await _asset(db, name, video_codec=None, audio_codec="aac", duration_s=3.0)
    await derivatives.generate_visuals(db, db.info["data_dir"], memo, source)
    assert await _made(db, memo) == {"waveform": "ready"}
    [waveform] = (
        (await db.execute(select(Derivative).where(Derivative.asset_id == memo.id))).scalars().all()
    )
    assert (db.info["data_dir"] / waveform.relative_path).stat().st_size > 0
