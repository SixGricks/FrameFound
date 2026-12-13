"""A second search index, filled beside the one search reads (ADR-0028).

An installed search model makes a vector for every frame search covers, in
a table of its own. These tests hold what must stay true while it does:
search's own vectors are never touched, a stopped fill loses nothing and
goes on from where it was, a picture that cannot be read is tried once, and
new frames are taken as they arrive.

No real model is loaded: the stand-in sees a picture as its colour.
"""

import asyncio
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
import test_search_benchmark as search_tests
from PIL import Image
from sqlalchemy import func, select
from test_local_models_api import URL, Site
from test_search_benchmark import ByColour, a_catalogue, with_siglip

from framefound.ai import embeddings, search_benchmark, search_index
from framefound.config import get_settings
from framefound.db.models import Asset, Frame, FrameVector, LocalAiJob, LocalModel, SearchIndex
from framefound.local_models import jobs
from framefound.processing import local_ai_tasks

site = page_tests.site

INDEX = f"{URL}/search/index"
NAME = f"{search_tests.SIGLIP}@{search_tests.BUILD[:7]}"


def stand_in(monkeypatch: pytest.MonkeyPatch, made: type[ByColour] = ByColour) -> None:
    monkeypatch.setattr(
        search_benchmark.Entrant, "provider", lambda self, _settings: made(self.name)
    )


async def started(place: Site, model_id: str, when: str = "now") -> dict[str, Any]:
    answer = await place.client.post(INDEX, json={"model_id": model_id, "when": when})
    assert answer.status_code == 202, answer.text
    (index,) = answer.json()["indexes"]
    return dict(index)


async def shown(place: Site) -> dict[str, Any]:
    (index,) = (await place.client.get(INDEX)).json()["indexes"]
    return dict(index)


async def test_a_second_index_is_filled_and_search_is_left_as_it_was(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    before = (await site.client.get(INDEX)).json()
    assert before["frames"] == 12 and before["indexes"] == [] and before["problem"] is None
    assert [(one["name"], one["has_index"]) for one in before["models"]] == [(NAME, False)]

    index = await started(site, model_id)
    assert (index["name"], index["state"], index["complete"]) == (NAME, "filling", False)
    assert (index["frames"], index["made"], index["behind"]) == (12, 0, 12)
    assert index["job"]["state"] == "queued"
    again = await site.client.post(INDEX, json={"model_id": model_id, "when": "now"})
    assert again.status_code == 409 and "already there" in again.text

    await site.drain()
    index = await shown(site)
    assert index["complete"] and index["complete_at"]
    assert (index["made"], index["unreadable"], index["behind"]) == (12, 0, 0)
    assert (index["dimensions"], index["bytes_now"]) == (3, 12 * 3 * 4)
    assert index["remaining_seconds"] == 0 and index["job"] is None
    async with site.factory() as db:
        # Search's own vectors are exactly as they were.
        old = (await db.scalars(select(Frame.embedding))).all()
        assert all(vector == [0.0] * 512 for vector in old)
        new = (await db.scalars(select(FrameVector.vector))).all()
        assert len(new) == 12 and all(vector is not None and len(vector) == 3 for vector in new)
        job = (
            await db.execute(select(LocalAiJob).where(LocalAiJob.kind == search_index.KIND))
        ).scalar_one()
        assert job.state == "done" and job.result["complete"] and job.result["made_now"] == 12
        # Behind everything a person asked for.
        assert job.priority > jobs.PRIORITY_ASKED


async def test_the_estimate_comes_from_the_comparison_that_measured_the_model(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    async with site.factory() as db:
        db.add(
            LocalAiJob(
                kind="search_compare",
                subject="search",
                state="done",
                result={
                    "models": [
                        {"name": "another", "per_thousand_seconds": 1.0, "dimensions": 9},
                        {"name": NAME, "per_thousand_seconds": 500.0, "dimensions": 768},
                    ]
                },
            )
        )
        await db.commit()
    index = await started(site, model_id)
    assert index["estimate_seconds"] == pytest.approx(6.0)
    assert index["estimate_bytes"] == 12 * 768 * 4
    # Nothing made yet: what is left is the estimate.
    assert index["remaining_seconds"] == pytest.approx(6.0)


async def test_with_no_comparison_there_is_no_estimate_and_it_says_none(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    stand_in(monkeypatch)
    index = await started(site, await with_siglip(site))
    assert index["estimate_seconds"] is None and index["remaining_seconds"] is None


async def test_tonight_waits_for_the_overnight_window(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    assert (await site.client.get(INDEX)).json()["tonight"] is not None
    index = await started(site, model_id, when="tonight")
    assert index["job"]["state"] == "waiting" and index["job"]["not_before"]
    await site.drain()
    assert (await shown(site))["made"] == 0


async def test_a_picture_that_cannot_be_read_is_tried_once_and_the_index_still_completes(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await a_catalogue(site)
    model_id = await with_siglip(site)
    data = get_settings().data_dir
    async with site.factory() as db:
        gone, damaged = (
            await db.scalars(
                select(Frame).where(Frame.asset_id.in_(made["barn"][:2])).order_by(Frame.id)
            )
        ).all()
        (data / gone.relative_path).unlink()
        damaged_path = data / damaged.relative_path
    asked: list[Path] = []

    class Careful(ByColour):
        def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
            asked.append(path)
            if path == damaged_path:
                raise embeddings.PictureUnreadable("The image could not be read")
            return super().embed_image(path)

    stand_in(monkeypatch, Careful)
    await started(site, model_id)
    await site.drain()
    index = await shown(site)
    assert (index["made"], index["unreadable"], index["behind"]) == (10, 2, 0)
    assert index["complete"]
    # Going on asks for neither again.
    asked.clear()
    answer = await site.client.post(f"{INDEX}/{index['id']}/resume", json={"when": "now"})
    assert answer.status_code == 202, answer.text
    await site.drain()
    assert asked == []


async def test_a_model_that_refuses_what_it_is_fed_fails_the_fill_and_marks_nothing(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)

    class Refusing(ByColour):
        def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
            raise embeddings.EmbeddingUnavailable(
                "The model would not take the picture as FrameFound prepared it: bad size"
            )

    stand_in(monkeypatch, Refusing)
    await started(site, model_id)
    await site.drain()
    index = await shown(site)
    assert index["job"]["state"] == "failed"
    assert "would not take the picture" in index["job"]["message"]
    # No frame was written off as unreadable for the model's fault.
    assert (index["made"], index["unreadable"], index["behind"]) == (0, 0, 12)


async def test_stopping_keeps_what_was_made_and_going_on_makes_only_the_rest(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    monkeypatch.setattr(search_index, "BATCH", 5)
    asked: list[Path] = []
    index_id: list[str] = []

    class Stopping(ByColour):
        """Stop is pressed while the first batch is being prepared."""

        def embed_image(self, path: Path) -> embeddings.EmbeddingResult:
            asked.append(path)
            return super().embed_image(path)

    stand_in(monkeypatch, Stopping)
    index = await started(site, model_id)
    index_id.append(index["id"])

    real = search_index._keep

    async def keep_then_stop(*args: Any, **more: Any) -> None:
        await real(*args, **more)
        if len(asked) == 5:
            answer = await site.client.post(f"{INDEX}/{index_id[0]}/stop")
            assert answer.status_code == 200, answer.text

    monkeypatch.setattr(search_index, "_keep", keep_then_stop)
    await site.drain()
    index = await shown(site)
    assert (index["state"], index["made"], index["behind"]) == ("stopped", 5, 7)
    assert not index["complete"] and len(asked) == 5

    monkeypatch.setattr(search_index, "_keep", real)
    answer = await site.client.post(f"{INDEX}/{index['id']}/resume", json={"when": "now"})
    assert answer.status_code == 202, answer.text
    await site.drain()
    index = await shown(site)
    assert (index["state"], index["made"], index["complete"]) == ("filling", 12, True)
    # Twelve pictures were prepared in all: none twice.
    assert len(asked) == 12 and len(set(asked)) == 12


async def test_a_model_too_big_for_the_daytime_budget_waits_and_makes_nothing(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    await started(site, model_id)
    await site.needs(model_id, 18.0)  # over the daytime budget, inside the overnight one
    await site.drain()
    index = await shown(site)
    assert index["job"]["state"] == "waiting" and "overnight" in index["job"]["message"]
    assert index["made"] == 0


async def test_new_frames_are_taken_by_an_index_that_is_filling_and_not_by_a_stopped_one(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    woken: list[bool] = []
    monkeypatch.setattr(local_ai_tasks, "wake", lambda _settings=None: woken.append(True) or True)
    index = await started(site, model_id)
    await site.drain()
    assert (await shown(site))["complete"]

    data = get_settings().data_dir
    async with site.factory() as db:
        library_id = await db.scalar(select(Asset.library_id).limit(1))
        asset = Asset(
            library_id=library_id,
            relative_path="new.jpg",
            filename="new.jpg",
            extension="jpg",
            media_type="image",
            size_bytes=1,
            mtime=datetime(2026, 12, 13),  # noqa: DTZ001 - as the scanner stores it
            processing_status="ready",
            availability="online",
        )
        db.add(asset)
        await db.flush()
        relative = f"frames/{asset.id}.png"
        Image.new("RGB", (8, 8), (30, 200, 30)).save(data / relative)
        db.add(
            Frame(
                asset_id=asset.id,
                ts_ms=0,
                relative_path=relative,
                embedding=[0.0] * 512,
                created_at=datetime(2026, 12, 13, tzinfo=UTC),
            )
        )
        await db.commit()
        # The index is behind by the new frame until the pipeline's top-up.
        assert (await search_index.counts(db, uuid.UUID(index["id"]))).behind == 1
        woken.clear()
        assert await search_index.top_up(db, get_settings()) == 1
        # Asking twice makes one job, not two.
        assert await search_index.top_up(db, get_settings()) == 0
    assert woken == [True]
    assert not (await shown(site))["complete"]
    await site.drain()
    index = await shown(site)
    assert index["complete"] and index["made"] == 13

    assert (await site.client.post(f"{INDEX}/{index['id']}/stop")).status_code == 200
    async with site.factory() as db:
        assert await search_index.top_up(db, get_settings()) == 0


async def test_removing_the_model_keeps_the_vectors_and_says_how_to_go_on(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    index = await started(site, model_id)
    await site.drain()
    async with site.factory() as db:
        model = await db.get(LocalModel, uuid.UUID(model_id))
        assert model is not None
        kept = {
            column.name: getattr(model, column.name)
            for column in LocalModel.__table__.columns
            if column.name != "id"
        }
        await db.delete(model)
        row = await db.get(SearchIndex, uuid.UUID(index["id"]))
        assert row is not None
        row.model_id = None  # as the foreign key leaves it when the model is removed
        await db.commit()
    index = await shown(site)
    assert not index["model_installed"] and index["made"] == 12
    answer = await site.client.post(f"{INDEX}/{index['id']}/resume", json={"when": "now"})
    assert answer.status_code == 409 and "has been removed" in answer.text
    async with site.factory() as db:
        assert await db.scalar(select(func.count()).select_from(FrameVector)) == 12
        # The same build added again is a new row with a new id. The index
        # is joined to it, or "add the same build again" could never work:
        # a second index for that build is refused as already there.
        again = LocalModel(**kept)
        db.add(again)
        await db.commit()
        again_id = again.id
    assert again_id != uuid.UUID(model_id)
    assert (await shown(site))["model_installed"]
    answer = await site.client.post(f"{INDEX}/{index['id']}/resume", json={"when": "now"})
    assert answer.status_code == 202, answer.text
    async with site.factory() as db:
        row = await db.get(SearchIndex, uuid.UUID(index["id"]))
        assert row is not None and row.model_id == again_id


async def test_a_file_that_arrives_while_a_fill_is_finishing_is_not_lost(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A running fill may have looked for frames for the last time. A
    top-up that trusted it to find the new ones left them out until the
    next file arrived."""
    await a_catalogue(site)
    model_id = await with_siglip(site)
    stand_in(monkeypatch)
    monkeypatch.setattr(local_ai_tasks, "wake", lambda _settings=None: True)
    index = await started(site, model_id)
    subject = search_index.subject(uuid.UUID(index["id"]))

    async def states() -> list[str]:
        async with site.factory() as db:
            found = await db.scalars(
                select(LocalAiJob.state)
                .where(LocalAiJob.kind == search_index.KIND, LocalAiJob.subject == subject)
                .order_by(LocalAiJob.created_at)
            )
            return list(found.all())

    async with site.factory() as db:
        # Queued, not started: it will look when it runs. Nothing is added.
        assert await search_index.top_up(db, get_settings()) == 0
        job = await db.scalar(select(LocalAiJob).where(LocalAiJob.subject == subject))
        assert job is not None
        job.state = "running"
        await db.commit()
        # Running: one more is queued behind it, and only one.
        assert await search_index.top_up(db, get_settings()) == 1
        assert await search_index.top_up(db, get_settings()) == 0
    assert await states() == ["running", "queued"]


async def test_only_an_administrator_starts_or_stops_and_only_with_a_search_model(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    stand_in(monkeypatch)
    wrong = await site.client.post(INDEX, json={"model_id": str(uuid.uuid4()), "when": "now"})
    assert wrong.status_code == 404 and "not an installed search model" in wrong.text
    missing = await site.client.post(f"{INDEX}/{uuid.uuid4()}/stop")
    assert missing.status_code == 404
    state = (await site.client.get(INDEX)).json()
    assert "No search model is installed" in state["problem"]


async def test_a_fill_that_is_cancelled_from_outside_waits_for_its_batch() -> None:
    """The model must not be released while a thread is still using it."""
    events: list[str] = []

    def slow() -> str:
        events.append("began")
        time.sleep(0.2)
        events.append("ended")
        return "done"

    halt = threading.Event()
    task = asyncio.ensure_future(search_index._in_thread(slow, halt))
    while not events:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["began", "ended"] and halt.is_set()
