"""The hand-run transcript requeue (framefound/ops/requeue_transcripts.py).

Written for 2026-12: PyAV 19 removed the `metadata_errors` argument
faster-whisper passes to av.open(), every transcription failed, and the
scanner's sweep had given up on the whole backlog by the time the
environment was fixed. The cases that matter are the ones it must leave
alone: a clip heard with no speech in it, one being transcribed right now,
a paired proxy.
"""

import sys
import types
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, AuditLog, Job, Library, Transcript
from framefound.ops import requeue_transcripts as tool

BASE = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
AV_ERROR = "open() got an unexpected keyword argument 'metadata_errors'"
INTERVIEW = "/Volumes/GELCO/*/2026/Interview/"


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'rq.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "rq-test-secret")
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


async def _library(db: AsyncSession, name: str = "GELCO", **kwargs: object) -> Library:
    library = Library(name=name, root_path=f"/Volumes/{name}", **kwargs)  # type: ignore[arg-type]
    db.add(library)
    await db.flush()
    return library


async def _asset(db: AsyncSession, library: Library, rel: str, **kwargs: object) -> Asset:
    fields: dict = {
        "media_type": "video",
        "audio_codec": "aac",
        "availability": "online",
        "processing_status": "ready",
        **kwargs,
    }
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=PurePosixPath(rel).name,
        extension="mp4",
        size_bytes=1000,
        mtime=BASE,
        **fields,
    )
    db.add(asset)
    await db.flush()
    return asset


async def _failed(db: AsyncSession, asset: Asset, n: int = 9, error: str = AV_ERROR) -> None:
    for i in range(n):
        db.add(
            Job(
                task_name="transcribe_asset",
                asset_id=asset.id,
                status="failed",
                error=error,
                started_at=BASE + timedelta(minutes=i),
            )
        )
    await db.flush()


def test_a_star_is_one_folder_and_case_does_not_matter() -> None:
    def under(path: str) -> bool:
        return tool.inside(PurePosixPath(path), INTERVIEW)

    assert under("/Volumes/GELCO/Client A/2026/Interview/a.mp4")
    assert under("/Volumes/GELCO/Client A/2026/Interview/day 2/a.mp4")
    assert under("/Volumes/GELCO/Client A/2026/interview/a.mp4")
    assert not under("/Volumes/GELCO/Client A/Shoot/2026/Interview/a.mp4")
    assert not under("/Volumes/GELCO/Client A/2025/Interview/a.mp4")
    assert not under("/Volumes/GELCO/Client A/2026/B-roll/a.mp4")


async def test_the_failed_backlog_is_queued_with_the_interview_folder_first(
    db: AsyncSession,
) -> None:
    gelco = await _library(db)
    broll = await _asset(db, gelco, "Acme/2026/B-roll/a.mp4")
    talk = await _asset(db, gelco, "Zed/2026/Interview/talk.mp4")
    await _failed(db, broll)
    await _failed(db, talk)  # past the sweep's limit: it never comes back by itself
    never = await _asset(db, gelco, "Acme/2026/B-roll/b.mp4")

    p = await tool.plan(db, library_name="GELCO", first=[INTERVIEW])

    assert [c.asset_id for c in p.queue] == [talk.id, broll.id, never.id]
    assert p.groups == [(INTERVIEW, 1), ("everything else", 2)]
    assert p.last_errors == {AV_ERROR: 2, "never tried": 1}


async def test_what_was_heard_or_is_being_heard_is_left_alone(db: AsyncSession) -> None:
    gelco = await _library(db)
    music = await _asset(db, gelco, "A/2026/Interview/music-bed.mp4")
    db.add(Transcript(asset_id=music.id, language="", model_name="faster-whisper/small"))
    running = await _asset(db, gelco, "A/2026/Interview/long.mp4")
    db.add(Job(task_name="transcribe_asset", asset_id=running.id, status="running"))
    original = await _asset(db, gelco, "A/2026/Interview/x.mov")
    await _asset(db, gelco, "A/2026/Interview/Proxies/x_Proxy.mp4", proxy_of_id=original.id)
    await _asset(db, gelco, "A/2026/Interview/gone.mp4", availability="missing")
    await _asset(db, gelco, "A/2026/Interview/new.mp4", processing_status="pending")
    await _asset(db, gelco, "A/2026/Interview/silent.mp4", audio_codec=None)
    other = await _library(db, "Weddings")
    await _asset(db, other, "2026/Interview/vows.mp4")
    await db.flush()

    p = await tool.plan(db, library_name="GELCO")

    assert [c.asset_id for c in p.queue] == [original.id]
    assert (p.offline, p.not_ready, p.in_flight) == (1, 1, 1)


async def test_only_and_limit_and_media_narrow_it(db: AsyncSession) -> None:
    gelco = await _library(db)
    a = await _asset(db, gelco, "A/2026/Interview/a.mp4")
    b = await _asset(db, gelco, "B/2026/Interview/b.mp4")
    await _asset(db, gelco, "B/2026/Interview/b.wav", media_type="audio")
    await _asset(db, gelco, "B/2026/Drone/c.mp4")

    p = await tool.plan(db, only=[INTERVIEW], media="video", limit=1)
    assert [c.asset_id for c in p.queue] == [a.id]
    assert p.over_limit == 1
    p = await tool.plan(db, only=["b/2026/interview"], media="video")  # relative to the library
    assert [c.asset_id for c in p.queue] == [b.id]


async def test_a_library_with_transcription_off_is_reported_not_queued(db: AsyncSession) -> None:
    gelco = await _library(db, transcribe_enabled=False)
    await _asset(db, gelco, "A/2026/Interview/a.mp4")

    p = await tool.plan(db, library_name="GELCO")

    assert p.queue == []
    assert p.transcription_off == {"GELCO": 1}


async def test_an_unknown_library_is_an_error(db: AsyncSession) -> None:
    with pytest.raises(SystemExit, match="GELKO"):
        await tool.plan(db, library_name="GELKO")


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    queued: list[str] = []

    class FakeTask:
        @staticmethod
        def delay(asset_id: str) -> None:
            queued.append(asset_id)

    module = types.ModuleType("framefound.processing.tasks")
    module.transcribe_asset = FakeTask  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "framefound.processing.tasks", module)
    return queued


async def test_apply_queues_in_order_and_records_it(
    db: AsyncSession, sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gelco = await _library(db)
    broll = await _asset(db, gelco, "A/2026/B-roll/a.mp4")
    talk = await _asset(db, gelco, "B/2026/Interview/b.mp4")
    await db.commit()

    async def idle(_name: str) -> bool:
        return False

    monkeypatch.setattr(tool, "_queue_busy", idle)
    assert await tool.main(["--library", "GELCO", "--first", INTERVIEW]) == 0
    assert sent == []  # a report until --apply
    assert await tool.main(["--library", "GELCO", "--first", INTERVIEW, "--apply"]) == 0
    assert sent == [str(talk.id), str(broll.id)]
    audit = (await db.execute(select(AuditLog))).scalars().one()
    assert audit.event == "transcripts.requeued"
    assert audit.detail["queued"] == 2


async def test_apply_waits_for_a_queue_that_still_holds_work(
    db: AsyncSession, sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gelco = await _library(db)
    await _asset(db, gelco, "A/2026/Interview/a.mp4")
    await db.commit()

    async def busy(_name: str) -> bool:
        return True

    monkeypatch.setattr(tool, "_queue_busy", busy)
    assert await tool.main(["--library", "GELCO", "--apply"]) == 1
    assert sent == []
