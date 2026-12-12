"""System health and the alerts banner.

The NAS was unmounted for 39 days (Aug-Sep 2026) and nothing said so: the
health check measured the VM's own disk under the library's name, the
database volume was listed "unreachable" on every load (so the page read as
noise), and nothing that did know was shown anywhere the operator looked.
These tests pin the three things that would have caught it.
"""

import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Asset, Derivative, Job, Library

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'sys.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "sys-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    get_settings.cache_clear()

    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    from framefound.main import create_app

    app = create_app()
    app.dependency_overrides[get_session] = override

    healthy_root = tmp_path / "healthy"
    healthy_root.mkdir()
    (healthy_root / "a.jpg").write_bytes(b"x")
    unmounted_root = tmp_path / "gelco"
    unmounted_root.mkdir()  # the mountpoint, with nothing mounted on it
    async with factory() as db:
        for name, root in (("Intel 2026", healthy_root), ("GELCO", unmounted_root)):
            library = Library(name=name, root_path=str(root))
            db.add(library)
            await db.flush()
            db.add(
                Asset(
                    library_id=library.id,
                    relative_path=f"{uuid.uuid4().hex}.jpg",
                    filename="a.jpg",
                    extension="jpg",
                    media_type="image",
                    size_bytes=1,
                    mtime=datetime.now(UTC),
                )
            )
        await db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (
            await client.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        ).status_code == 201
        yield {"client": client, "data": tmp_path / "data", "app": app, "factory": factory}
    await engine.dispose()
    get_settings.cache_clear()


async def test_an_empty_mountpoint_is_reported_unreachable(env: dict) -> None:
    health = (await env["client"].get("/api/v1/system/health")).json()
    unreachable = {v["label"]: v for v in health["volumes"] if v["status"] == "unreachable"}
    # Healthy volumes on one disk are merged into one entry (by design), so
    # the property is about what is flagged: GELCO, and nothing else.
    assert list(unreachable) == ["GELCO"]
    assert "not mounted" in unreachable["GELCO"]["detail"]


async def test_no_permanent_false_alarm_for_the_database(env: dict) -> None:
    health = (await env["client"].get("/api/v1/system/health")).json()
    labels = [v["label"] for v in health["volumes"]]
    assert "Database" not in labels, "its volume is not mounted here; that is not an outage"
    assert all(v["status"] != "unreachable" for v in health["volumes"] if v["label"] != "GELCO")


async def test_the_banner_names_the_unreachable_library(env: dict) -> None:
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    errors = [a for a in alerts if a["level"] == "error"]
    assert len(errors) == 1
    assert errors[0]["title"] == "GELCO is unreachable"
    assert errors[0]["href"] == "/health"


async def test_a_missing_backup_is_raised_and_a_fresh_one_clears_it(env: dict) -> None:
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    assert any(a["title"] == "No backup yet" for a in alerts)
    health = (await env["client"].get("/api/v1/system/health")).json()
    assert health["backup"]["status"] == "missing"

    backups = env["data"] / "backups"
    backups.mkdir()
    archive = backups / "framefound-20260924T070000Z.tar.gz"
    archive.write_bytes(b"archive")
    health = (await env["client"].get("/api/v1/system/health")).json()
    assert health["backup"]["status"] == "ok"
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    assert not any("backup" in a["title"].lower() for a in alerts)

    two_days_ago = time.time() - 48 * 3600
    os.utime(archive, (two_days_ago, two_days_ago))
    health = (await env["client"].get("/api/v1/system/health")).json()
    assert health["backup"]["status"] == "stale"


async def test_alerts_need_a_session(env: dict) -> None:
    async with AsyncClient(transport=ASGITransport(app=env["app"]), base_url="http://t") as anon:
        assert (await anon.get("/api/v1/system/alerts")).status_code == 401


# --- a stage that fails on everything (processing/health.py) -------------------

AV_ERROR = "open() got an unexpected keyword argument 'metadata_errors'"


async def _transcriptions(env: dict, outcome: str, files: int, minutes_ago: int) -> None:
    """`files` new clips whose transcription ended `outcome`, the newest
    `minutes_ago` minutes ago, a minute apart."""
    async with env["factory"]() as db:
        library = (await db.execute(Library.__table__.select())).first()
        for index in range(files):
            name = f"{uuid.uuid4().hex}.mp4"
            asset = Asset(
                library_id=library.id,
                relative_path=f"Interview/{name}",
                filename=name,
                extension="mp4",
                media_type="video",
                size_bytes=1,
                mtime=datetime.now(UTC),
            )
            db.add(asset)
            await db.flush()
            db.add(
                Job(
                    task_name="transcribe_asset",
                    asset_id=asset.id,
                    status=outcome,
                    error=AV_ERROR if outcome == "failed" else None,
                    started_at=datetime.now(UTC) - timedelta(minutes=minutes_ago + index),
                    finished_at=datetime.now(UTC),
                )
            )
        await db.commit()


async def test_a_failing_stage_is_on_the_banner_until_it_works_again(env: dict) -> None:
    """Every transcription failed for a month (PyAV 19, 2026-11) and the
    banner, which is on every page, said nothing: failures were only on the
    Processing page. The alert carries the error and the fix, links there,
    and goes by itself once files get through."""
    await _transcriptions(env, "failed", files=6, minutes_ago=30)
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [failing] = [a for a in alerts if a["href"] == "/processing"]
    assert failing["level"] == "error"
    assert failing["title"] == "Transcribing speech is failing"
    assert failing["detail"].startswith("6 of 6 files failed in the last 24 hours, 6 in a row")
    assert AV_ERROR in failing["detail"]
    assert "`framefound update`" in failing["fix"]
    # One title a problem: the banner uses it to tell its lines apart.
    assert len({a["title"] for a in alerts}) == len(alerts)

    await _transcriptions(env, "succeeded", files=5, minutes_ago=1)
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    assert not [a for a in alerts if a["href"] == "/processing"]


async def test_the_processing_report_has_failing_stages_and_damaged_files(env: dict) -> None:
    """MVI_5243 came over as 0 bytes on Dec 10 and sat in To Sort with no
    warning anywhere; the report had no place for either fact."""
    report = (await env["client"].get("/api/v1/system/processing")).json()
    assert report["stage_health"] == []
    assert (report["damaged"], report["damaged_total"]) == ([], 0)

    await _transcriptions(env, "failed", files=5, minutes_ago=10)
    async with env["factory"]() as db:
        library = (await db.execute(Library.__table__.select())).first()
        for name, hours_ago in (("MVI_5243.MP4", 1), ("MVI_5240.MP4", 2)):
            db.add(
                Asset(
                    library_id=library.id,
                    relative_path=f"To Sort/{name}",
                    filename=name,
                    extension="mp4",
                    media_type="video",
                    size_bytes=0,
                    mtime=datetime.now(UTC),
                    first_indexed_at=datetime.now(UTC) - timedelta(hours=hours_ago),
                    processing_status="damaged",
                    damaged="zero length",
                )
            )
        await db.commit()

    report = (await env["client"].get("/api/v1/system/processing")).json()
    [stage] = report["stage_health"]
    assert stage["stage"] == "transcribe_asset"
    assert stage["label"] == "Transcribing speech"
    assert (stage["failed"], stage["of"], stage["in_a_row"]) == (5, 5, 5)
    assert stage["window_hours"] == 24
    assert stage["error"] == AV_ERROR
    assert stage["error_files"] == 5
    assert "framefound ops requeue_transcripts" in stage["fix"]
    assert report["damaged_total"] == 2
    newest, older = report["damaged"]
    assert (newest["filename"], older["filename"]) == ("MVI_5243.MP4", "MVI_5240.MP4")
    assert newest["path"] == "To Sort/MVI_5243.MP4"
    assert newest["reason"] == "zero length"
    assert newest["size_bytes"] == 0
    assert newest["library"] == library.name


async def test_the_banner_promises_no_list_the_processing_page_does_not_have(env: dict) -> None:
    """Six thumbnails fail with an error that has no recorded fix. Such a
    failure is written on the derivative and the job ends `succeeded`,
    while the page lists failed jobs: the banner on every page said "The
    Processing page lists each failure" and the list held none of them."""
    async with env["factory"]() as db:
        library = (await db.execute(Library.__table__.select())).first()
        for index in range(6):
            name = f"{uuid.uuid4().hex}.mp4"
            asset = Asset(
                library_id=library.id,
                relative_path=f"To Sort/{name}",
                filename=name,
                extension="mp4",
                media_type="video",
                size_bytes=1,
                mtime=datetime.now(UTC),
            )
            db.add(asset)
            await db.flush()
            db.add(
                Job(
                    task_name="generate_derivatives",
                    asset_id=asset.id,
                    status="succeeded",
                    started_at=datetime.now(UTC) - timedelta(minutes=10 + index),
                    finished_at=datetime.now(UTC),
                )
            )
            db.add(
                Derivative(
                    asset_id=asset.id,
                    kind="thumbnail",
                    relative_path=f"derivatives/{asset.id}/thumbnail.webp",
                    media_format="webp",
                    status="failed",
                    error="ffmpeg exited 1: moov atom not found",
                )
            )
        await db.commit()

    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [failing] = [a for a in alerts if a["href"] == "/processing"]
    assert failing["title"] == "Making thumbnails is failing"
    report = (await env["client"].get("/api/v1/system/processing")).json()
    assert report["recent_failures"] == []
    assert failing["detail"].endswith('Error: "ffmpeg exited <n>: moov atom not found".')
    assert failing["fix"] == "No fix is recorded for this error."

    # A stage whose failures are failed jobs is on the page's list, and the
    # banner says so in words that stay true past the newest twenty.
    await _transcriptions(env, "failed", files=6, minutes_ago=30)
    async with env["factory"]() as db:
        await db.execute(Job.__table__.update().values(error="No speech model could be loaded"))
        await db.commit()
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [speech] = [a for a in alerts if a["title"] == "Transcribing speech is failing"]
    assert speech["fix"] == (
        "No fix is recorded for this error. The Processing page lists the newest failures."
    )


async def test_the_banner_names_the_library_a_stage_is_failing_in(env: dict) -> None:
    """One library's files all fail while another's go through: the alert
    says which, in its title, and the report carries the same words."""
    async with env["factory"]() as db:
        libraries = (await db.execute(Library.__table__.select())).all()
        for index in range(12):
            for library, outcome in zip(libraries, ("succeeded", "failed"), strict=True):
                name = f"{uuid.uuid4().hex}.mp4"
                asset = Asset(
                    library_id=library.id,
                    relative_path=f"Interview/{name}",
                    filename=name,
                    extension="mp4",
                    media_type="video",
                    size_bytes=1,
                    mtime=datetime.now(UTC),
                )
                db.add(asset)
                await db.flush()
                db.add(
                    Job(
                        task_name="transcribe_asset",
                        asset_id=asset.id,
                        status=outcome,
                        error=AV_ERROR if outcome == "failed" else None,
                        started_at=datetime.now(UTC) - timedelta(minutes=5 + index),
                        finished_at=datetime.now(UTC),
                    )
                )
        await db.commit()
        failing_in = libraries[1].name

    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [failing] = [a for a in alerts if a["href"] == "/processing"]
    assert failing["title"] == f"Transcribing speech is failing in {failing_in}"
    assert failing["detail"].startswith("12 of 12 files failed in the last 24 hours")
    assert len({a["title"] for a in alerts}) == len(alerts)
    [stage] = (await env["client"].get("/api/v1/system/processing")).json()["stage_health"]
    assert (stage["label"], stage["where"]) == ("Transcribing speech", f"in {failing_in}")


async def test_a_damaged_file_that_is_gone_is_no_longer_listed(env: dict) -> None:
    """The empty MVI_5243 was thrown away rather than copied again. A scan
    marks its row missing and leaves the reason on it, and the page kept
    "Damaged files", the count and "copy the file again" for a file that
    was no longer there, with no way to clear it."""
    async with env["factory"]() as db:
        library = (await db.execute(Library.__table__.select())).first()
        rows = {}
        for name, availability in (
            ("MVI_5243.MP4", "missing"),
            ("MVI_5240.MP4", "unmounted"),
            ("MVI_5241.MP4", "online"),
        ):
            rows[name] = Asset(
                library_id=library.id,
                relative_path=f"To Sort/{name}",
                filename=name,
                extension="mp4",
                media_type="video",
                size_bytes=0,
                mtime=datetime.now(UTC),
                availability=availability,
                processing_status="damaged",
                damaged="zero length",
            )
            db.add(rows[name])
        await db.commit()
        gone = rows["MVI_5243.MP4"].id

    report = (await env["client"].get("/api/v1/system/processing")).json()
    # A share that is away still has its damaged files; a deleted file has none.
    assert report["damaged_total"] == 2
    assert sorted(f["filename"] for f in report["damaged"]) == ["MVI_5240.MP4", "MVI_5241.MP4"]

    # The same empty file put back under the same name is listed again.
    async with env["factory"]() as db:
        await db.execute(
            Asset.__table__.update().where(Asset.id == gone).values(availability="online")
        )
        await db.commit()
    report = (await env["client"].get("/api/v1/system/processing")).json()
    assert report["damaged_total"] == 3


async def test_the_fix_is_sent_apart_from_the_error_so_only_the_fix_is_read_for_commands(
    env: dict,
) -> None:
    """The bar looked for commands in backticks over the whole alert, the
    job's error included: `beam_size` in an error was drawn as a command to
    run, and an odd backtick in an error swapped command and text in the
    fix after it. The error stays in `detail`, which the bar draws as plain
    text; what to do is in `fix`."""
    await _transcriptions(env, "failed", files=6, minutes_ago=30)
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [failing] = [a for a in alerts if a["href"] == "/processing"]
    assert failing["detail"].startswith("6 of 6 files failed in the last 24 hours, 6 in a row")
    assert failing["detail"].endswith(f'UTC. Error: "{AV_ERROR}".')
    assert "`" not in failing["detail"] and "framefound" not in failing["detail"]
    assert "`framefound update`" in failing["fix"]
    assert AV_ERROR not in failing["fix"]

    # An error with backticks of its own, and no known fix: the backticks
    # stay in `detail`, and `fix` is the sentence for an unknown error.
    async with env["factory"]() as db:
        await db.execute(
            Job.__table__.update().values(error="ValueError: `beam_size` must be positive, got 0")
        )
        await db.commit()
    alerts = (await env["client"].get("/api/v1/system/alerts")).json()
    [failing] = [a for a in alerts if a["href"] == "/processing"]
    assert failing["detail"].endswith('Error: "ValueError: `beam_size` must be positive, got <n>".')
    assert failing["fix"] == (
        "No fix is recorded for this error. The Processing page lists the newest failures."
    )
    # An alert with nothing to run carries no fix.
    assert [a["fix"] for a in alerts if a["href"] != "/processing"] == [None] * (len(alerts) - 1)
