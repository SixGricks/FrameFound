"""New footage first (phase 2 of the December brief).

Files in a hot folder or a folder named Interview have their stages queued
ahead of ordinary work. The broker (Redis, through kombu) keeps one list per
queue and priority step and empties the lower steps first; these tests pin
which step each kind of work is sent at, that a file keeps its place from
stage to stage, and that everything that counts a queue counts every list.
"""

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from celery import Task
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound import celery_app as app_module
from framefound.celery_app import (
    PRIORITY_FIRST,
    PRIORITY_NORMAL,
    PRIORITY_STEPS,
    celery_app,
    queue_keys,
)
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Library
from framefound.processing import first
from framefound.processing import tasks as task_module


@pytest.mark.parametrize(
    ("path", "hot", "expected"),
    [
        ("To Sort/MVI_5249.MP4", ["To Sort"], True),
        ("To Sort/Card 2/DJI_0027.MP4", ["To Sort"], True),
        ("Incoming/A/clip.mov", ["To Sort", "/Incoming/A/"], True),
        ("Bent Creek/2026/Interview/MVI_5219.MP4", ["To Sort"], True),
        ("Bent Creek/2026/interviews/b.wav", [], True),
        ("Bent Creek/2026/Drone/DJI_0001.MP4", ["To Sort"], False),
        # Found by the scanner whatever its capitals or accent composition
        # (scan.find_folder), so first in line on the same terms.
        ("To Sort/clip.mov", ["to sort"], True),
        ("Caf\u00e9 Shoot/clip.mov", ["Cafe\u0301 shoot"], True),
        ("To Sort Old/clip.mp4", ["To Sort"], False),  # a longer name, not that folder
        ("Interview.mp4", ["To Sort"], False),  # a file, not a folder
        ("Bent Creek/Interview notes/clip.mp4", [], False),
        ("To Sort/clip.mp4", None, False),  # an old row with nothing set
        ("To Sort/clip.mp4", [], False),  # hot folders switched off
    ],
)
def test_which_files_go_first(path: str, hot: object, expected: bool) -> None:
    assert first.is_first(path, hot) is expected


def test_ordinary_work_is_sent_behind_new_footage_and_nothing_at_the_front() -> None:
    """Lower is sooner. A message with no priority would count as 0, ahead
    of everything, so ordinary work has a step of its own."""
    assert celery_app.conf.task_default_priority == PRIORITY_NORMAL
    assert celery_app.conf.broker_transport_options["priority_steps"] == list(PRIORITY_STEPS)
    assert 0 < PRIORITY_FIRST < PRIORITY_NORMAL
    assert {PRIORITY_FIRST, PRIORITY_NORMAL} <= set(PRIORITY_STEPS)
    # The 12 h redelivery guard rides in the same setting and must survive.
    assert celery_app.conf.broker_transport_options["visibility_timeout"] == 12 * 3600


def test_a_queue_is_counted_across_every_priority_list() -> None:
    """Named as kombu names them, or the count and the worker disagree."""
    from kombu.transport import redis as kombu_redis

    channel = kombu_redis.Channel.__new__(kombu_redis.Channel)
    channel.priority_steps = list(PRIORITY_STEPS)
    assert queue_keys("transcribe") == [
        channel._q_for_pri("transcribe", step) for step in PRIORITY_STEPS
    ]
    assert queue_keys("media")[0] == "media"
    assert len(set(queue_keys("media"))) == len(PRIORITY_STEPS)


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    """What reaches Celery's own apply_async, under FrameFound's."""
    options: list[dict[str, Any]] = []

    def record(self: Task, args: Any = None, kwargs: Any = None, **more: Any) -> None:
        options.append({"task": self.name, **more})

    monkeypatch.setattr(Task, "apply_async", record)
    token = app_module._first_in_line.set(False)
    yield options
    app_module._first_in_line.reset(token)


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'first.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "first-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    get_settings.cache_clear()
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: {})
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        library = Library(name="GELCO", root_path=str(tmp_path / "lib"))
        db.add(library)
        await db.commit()
        yield {"db": db, "library": library}
    await engine.dispose()
    get_settings.cache_clear()


async def _extract(env: dict[str, Any], path: str) -> Asset:
    asset = Asset(
        library_id=env["library"].id,
        relative_path=path,
        filename=path.rsplit("/", 1)[-1],
        extension=path.rsplit(".", 1)[-1].lower(),
        media_type="video",
        size_bytes=10,
        mtime=datetime.now(UTC),
        audio_codec="aac",
    )
    env["db"].add(asset)
    await env["db"].commit()
    await task_module._extract(env["db"], asset, env["library"], Path("unused"))
    return asset


async def test_a_file_in_a_hot_folder_has_its_stages_sent_first(
    env: dict[str, Any], sent: list[dict[str, Any]]
) -> None:
    await _extract(env, "To Sort/MVI_5249.MP4")
    assert [s["task"] for s in sent] == [
        "framefound.generate_derivatives",
        "framefound.generate_proxy",
    ]
    assert [s.get("priority") for s in sent] == [PRIORITY_FIRST, PRIORITY_FIRST]


async def test_an_ordinary_file_is_sent_with_no_place_of_its_own(
    env: dict[str, Any], sent: list[dict[str, Any]]
) -> None:
    """No priority given: Celery then uses the default step, or the step of
    the task that queued it."""
    await _extract(env, "Bent Creek/2026/Drone/DJI_0001.MP4")
    assert len(sent) == 2
    assert all("priority" not in s for s in sent)


async def test_one_files_place_does_not_leak_into_the_next_task(
    env: dict[str, Any], sent: list[dict[str, Any]]
) -> None:
    """Each task runs in a context of its own (asyncio.run in the worker);
    a hot file before it must not put an ordinary one first."""
    import asyncio
    import contextvars

    hot = contextvars.copy_context()
    await asyncio.get_running_loop().create_task(_extract(env, "To Sort/MVI_5249.MP4"), context=hot)
    del sent[:]
    await _extract(env, "Bent Creek/2026/Drone/DJI_0001.MP4")
    assert all("priority" not in s for s in sent)


def test_an_explicit_priority_is_left_alone(sent: list[dict[str, Any]]) -> None:
    app_module.send_first()
    task_module.sample_frames.apply_async(("id",), priority=9)
    task_module.sample_frames.delay("id")
    assert [s["priority"] for s in sent] == [9, PRIORITY_FIRST]


@pytest.fixture()
def broker(tmp_path: Path) -> Iterator[str]:
    """A real Redis, as the workers use, on a port of its own."""
    import shutil
    import socket
    import subprocess
    import time

    server = shutil.which("redis-server")
    if server is None:
        pytest.skip("needs redis-server")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    running = subprocess.Popen(  # noqa: S603
        [server, "--port", str(port), "--bind", "127.0.0.1", "--save", "", "--dir", str(tmp_path)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        else:
            pytest.skip("redis-server did not start")
        yield f"redis://127.0.0.1:{port}/0"
    finally:
        running.terminate()
        running.wait(timeout=10)


def test_a_worker_is_handed_new_footage_before_ordinary_work(
    broker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through Celery and kombu to a real Redis and back: three ordinary
    files are queued, then a hot one, then a stage started by a task that
    itself ran first. The worker gets the last two before the first three,
    and the queue is counted whole."""
    import redis
    from kombu import Queue

    token = app_module._first_in_line.set(False)
    try:
        with celery_app.connection(broker) as connection:
            for name in ("ordinary-1", "ordinary-2", "ordinary-3"):
                task_module.sample_frames.apply_async((name,), connection=connection)
            app_module.send_first()
            task_module.sample_frames.apply_async(("hot",), connection=connection)
            app_module._first_in_line.set(False)

            class Parent:
                @staticmethod
                def add_trail(_result: Any) -> None:
                    pass

                class request:  # noqa: N801 - Celery's attribute name
                    id = "parent"
                    root_id = "root"
                    delivery_info = {"priority": PRIORITY_FIRST}  # noqa: RUF012
                    children: list[Any] = []  # noqa: RUF012

            with monkeypatch.context() as during:
                during.setattr(type(celery_app), "current_worker_task", property(lambda _s: Parent))
                task_module.sample_frames.apply_async(("inherited",), connection=connection)

                # A job queued before the update runs at step 0. What it
                # starts is ordinary work, not the front of the queue.
                Parent.request.delivery_info = {"priority": 0}
                task_module.sample_frames.apply_async(("from-before",), connection=connection)

            name = task_module.sample_frames.queue
            client = redis.Redis.from_url(broker)
            lengths = {key: int(client.llen(key)) for key in queue_keys(name)}
            assert lengths == dict(zip(queue_keys(name), [0, 2, 4, 0], strict=True))
            client.close()

            received: list[str] = []

            def take(body: Any, message: Any) -> None:
                received.append(body[0][0])
                message.ack()

            with connection.Consumer(Queue(name), callbacks=[take], accept=["json"]):
                while len(received) < 6:
                    connection.drain_events(timeout=5)
        assert received == [
            "hot",
            "inherited",
            "ordinary-1",
            "ordinary-2",
            "ordinary-3",
            "from-before",
        ]
    finally:
        app_module._first_in_line.reset(token)
