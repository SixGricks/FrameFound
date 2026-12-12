"""The System page's two buttons (api/v1/maintenance.py, native/updater.py):
update FrameFound, and say how long ingest took on a batch.

Both existed as commands only. The goal is that the person running the Mac
seldom needs a Terminal, so each has a place on the page. What these tests
cannot show is launchd leaving the update running while it stops the API
that started it: that is a check on the Mac itself.
"""

import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.api.v1 import maintenance
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Asset, AuditLog, Job, Library
from framefound.native import updater
from framefound.native.layout import Layout

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}
BASE = datetime(2026, 12, 10, 22, 0, tzinfo=UTC)
GIT = shutil.which("git") or "git"


def git(folder: Path, *words: str) -> str:
    done = subprocess.run(  # noqa: S603
        [GIT, "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *words],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def commit(folder: Path, name: str, text: str, subject: str) -> None:
    (folder / name).write_text(text)
    git(folder, "add", name)
    git(folder, "commit", "-q", "-m", subject)


@pytest.fixture()
def install(tmp_path: Path) -> SimpleNamespace:
    """An install whose checkout follows a release repository one commit
    ahead of it, as a Mac that has not been updated since."""
    release = tmp_path / "release"
    release.mkdir()
    git(release, "init", "-q", "-b", "main")
    commit(release, "notes.txt", "one\n", "first release")
    source = tmp_path / "checkout"
    subprocess.run([GIT, "clone", "-q", str(release), str(source)], check=True)  # noqa: S603
    commit(release, "notes.txt", "one\ntwo\n", "feat: faster ingest")
    layout = Layout(home=tmp_path / "FrameFound", source=source)
    layout.home.mkdir()
    layout.env_file.write_text("FRAMEFOUND_HTTP_PORT=8080\n")
    return SimpleNamespace(layout=layout, release=release, source=source)


# --- where the install stands -------------------------------------------------------


def test_an_install_that_was_not_made_by_the_installer_says_how_it_is_updated(
    tmp_path: Path,
) -> None:
    standing = updater.standing(Layout(home=tmp_path / "none", source=tmp_path))
    assert standing.can_update is False
    assert "updated the way it was installed" in standing.why_not
    with pytest.raises(updater.CannotUpdate):
        updater.start(Layout(home=tmp_path / "none", source=tmp_path))


def test_nothing_is_asked_of_the_release_server_until_a_check(install: SimpleNamespace) -> None:
    before = updater.standing(install.layout)
    assert (before.can_update, before.behind, before.checked_at) == (True, 0, None)

    after = updater.standing(install.layout, fetch=True)
    assert after.behind == 1
    assert after.changes == ["feat: faster ingest"]
    assert after.checked_at is not None and after.check_failed == ""
    assert after.commit == git(install.source, "rev-parse", "--short", "HEAD")
    # And the answer is kept: the page's next look does not fetch again.
    assert updater.standing(install.layout).behind == 1


def test_a_release_server_that_does_not_answer_is_said(install: SimpleNamespace) -> None:
    git(install.source, "remote", "set-url", "origin", str(install.release) + "-gone")
    standing = updater.standing(install.layout, fetch=True)
    assert "did not answer" in standing.check_failed
    assert standing.can_update is True


def test_a_file_edited_here_that_the_release_changes_is_named(install: SimpleNamespace) -> None:
    (install.source / "notes.txt").write_text("one\nmine\n")
    standing = updater.standing(install.layout, fetch=True)
    assert standing.in_the_way == ["notes.txt"]


# --- starting it, and following it ----------------------------------------------------


def test_the_update_is_started_as_its_own_program_in_its_own_session(
    install: SimpleNamespace,
) -> None:
    asked: list[tuple[list[str], dict[str, Any]]] = []

    def spawn(argv: list[str], **how: Any) -> SimpleNamespace:
        asked.append((argv, how))
        # The record is whole before the program exists: it reads this.
        seen.append(updater._read(updater.state_file(install.layout)))
        return SimpleNamespace(pid=os.getpid())

    seen: list[dict[str, Any]] = []
    run = updater.start(install.layout, spawn=spawn)
    [(argv, how)] = asked
    assert argv == [str(install.layout.python), "-m", "framefound.native.updater"]
    # launchd ends the API's process group when it stops the API. The update
    # stops the API. In the API's group it would end itself half way.
    assert how["start_new_session"] is True
    assert how["stdin"] == subprocess.DEVNULL
    assert run.state == "running"
    assert run.from_commit == git(install.source, "rev-parse", "--short", "HEAD")
    assert seen[0]["from_commit"] == run.from_commit and seen[0]["pid"] is None

    with pytest.raises(updater.CannotUpdate, match="already running"):
        updater.start(install.layout, spawn=spawn)
    assert len(asked) == 1


def test_the_program_runs_the_update_command_and_writes_down_how_it_ended(
    install: SimpleNamespace,
) -> None:
    ran: list[list[str]] = []

    def call(argv: list[str], **_how: Any) -> SimpleNamespace:
        ran.append(argv)
        git(install.source, "pull", "-q", "--ff-only")
        return SimpleNamespace(returncode=0)

    was = git(install.source, "rev-parse", "--short", "HEAD")
    updater._write(updater.state_file(install.layout), {"from_commit": was})
    assert updater.run(install.layout, call=call) == 0
    assert ran == [[str(install.layout.python), "-m", "framefound.native", "update"]]
    run = updater.last_run(install.layout)
    assert run.state == "succeeded"
    assert (run.from_commit, run.to_commit) == (
        was,
        git(install.source, "rev-parse", "--short", "HEAD"),
    )
    assert run.from_commit != run.to_commit


def test_an_update_that_fails_shows_the_end_of_what_it_said(install: SimpleNamespace) -> None:
    log = updater.log_file(install.layout)
    log.parent.mkdir(parents=True)
    log.write_text("an older run's lines\n")
    started = log.stat().st_size
    with log.open("a") as out:
        out.write("The update stopped before anything was changed.\n")
    updater._write(
        updater.state_file(install.layout),
        {"pid": None, "started_at": "2026-12-12T18:00:00+00:00", "log_from": started},
    )

    def call(_argv: list[str], **_how: Any) -> SimpleNamespace:
        return SimpleNamespace(returncode=1)

    assert updater.run(install.layout, call=call) == 1
    run = updater.last_run(install.layout)
    assert run.state == "failed"
    assert run.log == "The update stopped before anything was changed.\n"


def test_an_update_that_vanished_part_way_is_not_shown_as_running(
    install: SimpleNamespace,
) -> None:
    gone = subprocess.Popen(["true"])  # noqa: S603, S607
    gone.wait()
    updater._write(
        updater.state_file(install.layout),
        {"pid": gone.pid, "started_at": "2026-12-12T18:00:00+00:00"},
    )
    assert updater.last_run(install.layout).state == "stopped"
    # And it does not block the next one.
    updater.start(install.layout, spawn=lambda *_a, **_k: SimpleNamespace(pid=os.getpid()))


def test_a_new_run_carries_nothing_over_from_the_one_before(install: SimpleNamespace) -> None:
    """The last run finished and failed. The next one's program must start
    from the record written for it, not inherit that ending, and a start
    that the system refuses is an ending of its own."""
    updater._write(
        updater.state_file(install.layout),
        {"pid": 1, "started_at": "2026-12-01T10:00:00+00:00", "finished_at": "x", "exit_code": 1},
    )

    def spawn(_argv: list[str], **_how: Any) -> SimpleNamespace:
        # The program, run to its end before the starter gets a word in.
        code = updater.run(install.layout, call=lambda *_a, **_k: SimpleNamespace(returncode=0))
        assert code == 0
        return SimpleNamespace(pid=os.getpid())

    run = updater.start(install.layout, spawn=spawn)
    assert run.state == "succeeded"  # not overwritten by the start
    assert run.started_at != "2026-12-01T10:00:00+00:00"

    def refused(_argv: list[str], **_how: Any) -> SimpleNamespace:
        raise OSError(8, "Exec format error")

    with pytest.raises(updater.CannotUpdate, match="could not be started"):
        updater.start(install.layout, spawn=refused)
    assert updater.last_run(install.layout).state == "failed"


def test_a_start_whose_program_never_spoke_stops_counting_as_running(
    install: SimpleNamespace,
) -> None:
    long_ago = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="seconds")
    updater._write(updater.state_file(install.layout), {"pid": None, "started_at": long_ago})
    assert updater.last_run(install.layout).state == "stopped"


# --- the page's side -------------------------------------------------------------------


@pytest.fixture()
async def site(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, install: SimpleNamespace
) -> AsyncIterator[dict[str, Any]]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'catalogue.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "system-page-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    monkeypatch.setattr(maintenance, "_layout", lambda: install.layout)
    started: list[Layout] = []

    def start(layout: Layout) -> updater.Run:
        started.append(layout)
        updater._write(
            updater.state_file(layout), {"pid": os.getpid(), "started_at": "2026-12-12T18:00:00"}
        )
        return updater.last_run(layout)

    monkeypatch.setattr(updater, "start", start)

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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        setup = await client.post(
            "/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN}
        )
        assert setup.status_code == 201
        yield {"client": client, "app": app, "factory": factory, "started": started}
    await engine.dispose()
    get_settings.cache_clear()


async def test_the_page_checks_for_a_release_then_starts_the_update(site: dict[str, Any]) -> None:
    client = site["client"]
    first = (await client.get("/api/v1/system/update")).json()
    assert first["may_update"] is True
    assert (first["standing"]["behind"], first["run"]["state"]) == (0, "none")

    checked = (await client.post("/api/v1/system/update/check")).json()
    assert checked["standing"]["changes"] == ["feat: faster ingest"]

    begun = await client.post("/api/v1/system/update")
    assert begun.status_code == 200, begun.text
    assert begun.json()["run"]["state"] == "running"
    assert len(site["started"]) == 1
    async with site["factory"]() as db:
        events = (await db.execute(select(AuditLog.event))).scalars().all()
    assert "system.update_started" in events


async def test_a_refused_update_says_why_and_is_not_recorded(
    site: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_layout: Layout) -> updater.Run:
        raise updater.CannotUpdate("An update is already running.")

    monkeypatch.setattr(updater, "start", refuse)
    refused = await site["client"].post("/api/v1/system/update")
    assert refused.status_code == 409
    assert "already running" in json.dumps(refused.json())
    async with site["factory"]() as db:
        events = (await db.execute(select(AuditLog.event))).scalars().all()
    assert "system.update_started" not in events


async def test_only_an_administrator_may_check_or_update(site: dict[str, Any]) -> None:
    from framefound.auth import service

    async with site["factory"]() as db:
        await service.create_user(db, "editor@example.com", "another-strong-password", "user")
        await db.commit()
    async with AsyncClient(transport=ASGITransport(app=site["app"]), base_url="http://t") as editor:
        signed_in = await editor.post(
            "/api/v1/auth/login",
            json={"email": "editor@example.com", "password": "another-strong-password"},
        )
        assert signed_in.status_code == 200, signed_in.text
        looked = await editor.get("/api/v1/system/update")
        assert looked.status_code == 200 and looked.json()["may_update"] is False
        assert (await editor.post("/api/v1/system/update/check")).status_code == 403
        assert (await editor.post("/api/v1/system/update")).status_code == 403
    assert site["started"] == []


async def test_the_page_is_given_the_ingest_times_the_command_prints(
    site: dict[str, Any],
) -> None:
    async with site["factory"]() as db:
        gelco = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone="America/New_York")
        db.add(gelco)
        await db.flush()
        for index, seconds in enumerate((60, 120, 300)):
            name = f"MVI_52{index}.MP4"
            clip = Asset(
                library_id=gelco.id,
                relative_path=f"Coatesville/2026/Interview/{name}",
                filename=name,
                extension="mp4",
                mtime=BASE,
                media_type="video",
                availability="online",
                processing_status="ready",
                duration_s=120.0,
                size_bytes=2_000_000_000,
                first_indexed_at=BASE,
                captured_at=datetime(2026, 12, 10, 19, 20, tzinfo=UTC),
            )
            db.add(clip)
            await db.flush()
            begun = BASE + timedelta(seconds=60)
            db.add(
                Job(
                    task_name="transcribe_asset",
                    asset_id=clip.id,
                    status="succeeded",
                    started_at=begun,
                    finished_at=begun + timedelta(seconds=seconds),
                )
            )
        await db.commit()

    answer = await site["client"].get(
        "/api/v1/system/ingest-times",
        params={"library": "gelco", "captured_on": "2026-12-10", "slowest": 1},
    )
    assert answer.status_code == 200, answer.text
    report = answer.json()
    assert (report["library"], report["files"]) == ("GELCO", 3)
    [videos] = report["kinds"]
    [speech] = videos["stages"]
    assert (speech["stage"], speech["median_s"], speech["max_s"]) == ("transcribe_asset", 120, 300)
    # Six minutes of footage, eight minutes transcribing it.
    assert speech["times_real_time"] == 0.75
    assert speech["slowest"] == [["Coatesville/2026/Interview/MVI_522.MP4", 300]]

    nothing = await site["client"].get(
        "/api/v1/system/ingest-times", params={"library": "GELCO", "captured_on": "2026-11-01"}
    )
    assert nothing.status_code == 200 and nothing.json()["files"] == 0


async def test_a_request_the_report_cannot_answer_says_why_in_the_page_s_words(
    site: dict[str, Any],
) -> None:
    async with site["factory"]() as db:
        db.add(Library(name="GELCO", root_path="/Volumes/GELCO"))
        await db.commit()
    client = site["client"]
    unknown = await client.get("/api/v1/system/ingest-times", params={"library": "Intel"})
    assert unknown.status_code == 422
    assert "No library named 'Intel'" in json.dumps(unknown.json())

    bad_day = await client.get(
        "/api/v1/system/ingest-times", params={"library": "GELCO", "captured_on": "Dec 10"}
    )
    assert bad_day.status_code == 422
    said = json.dumps(bad_day.json())
    assert "The day 'Dec 10' is not a date" in said and "--captured-on" not in said
