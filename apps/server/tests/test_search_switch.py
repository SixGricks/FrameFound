"""Search reading a second index, and the way back (ADR-0028, the switch).

What must stay true: search never compares a query from one model with
vectors from another; it is only ever switched to an index that has every
frame and is taking new ones; when the chosen index cannot answer, search
reads the built-in vectors and says why rather than finding nothing; and
going back is at once, because the built-in vectors are always kept.

No real model is loaded: the stand-in sees a picture as its colour and a
word as the colour it names. The catalogue's built-in vectors are all
zeros, so a search that finds the barns has read the second index.
"""

import uuid
from typing import Any

import pytest
import test_local_models_api as page_tests
import test_search_benchmark as search_tests
from sqlalchemy import delete, select
from test_local_models_api import Site
from test_search_benchmark import ByColour, a_catalogue, with_siglip
from test_search_index import INDEX, NAME, shown, stand_in, started

from framefound.ai import embeddings, search_space
from framefound.api.v1 import search as search_api
from framefound.db.models import AuditLog, FrameVector, LocalModel, SearchIndex
from framefound.local_models.settings_store import load_config

site = page_tests.site

SEARCH = "/api/v1/search"
BUILT_IN = embeddings.ClipOnnxProvider().model_name


class Zeros:
    """The built-in model, standing in: every query is the same."""

    model_name = BUILT_IN

    def embed_text(self, text: str) -> embeddings.EmbeddingResult:
        return embeddings.EmbeddingResult([0.0] * 512, self.model_name)


@pytest.fixture(autouse=True)
def models(site: Site, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Both query sides are stand-ins; which index's model was loaded into
    the server is recorded."""
    loaded: list[str] = []

    class Loaded(ByColour):
        def __init__(self, folder: Any, name: str, threads: int = 3) -> None:
            super().__init__(name)
            self.folder = folder
            loaded.append(name)

        def release(self) -> None:
            loaded.append(f"released {self.model_name}")

    search_space.forget()
    search_api.clear_embedding_cache()
    monkeypatch.setattr(embeddings, "OnnxSearchProvider", Loaded)
    monkeypatch.setattr(embeddings, "get_embedding_provider", lambda: Zeros())
    # The search request asks which programs are installed for itself; here
    # that is the test's Mac.
    monkeypatch.setattr(search_space, "kinds", lambda _settings: site.kinds)
    yield loaded
    search_space.forget()
    search_api.clear_embedding_cache()


async def complete_index(place: Site, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A catalogue, and a second index that has every frame."""
    model_id = await with_siglip(place)
    stand_in(monkeypatch)
    await started(place, model_id)
    await place.drain()
    index = await shown(place)
    assert index["complete"]
    return index


async def found(place: Site, words: str) -> list[str]:
    answer = await place.client.get(SEARCH, params={"q": words})
    assert answer.status_code == 200, answer.text
    return [hit["filename"] for hit in answer.json()["visual_hits"]]


async def test_out_of_the_box_search_reads_the_built_in_vectors(site: Site) -> None:
    await a_catalogue(site)
    state = (await site.client.get(INDEX)).json()
    assert (state["using"], state["using_built_in"], state["using_problem"]) == (
        BUILT_IN,
        True,
        None,
    )


async def test_search_is_switched_to_a_complete_index_and_reads_only_it(
    site: Site, monkeypatch: pytest.MonkeyPatch, models: list[str]
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    assert (index["in_use"], index["not_ready"]) == (False, None)
    # Before: the built-in vectors, which tell these pictures nothing apart.
    before = await found(site, "barn")
    assert models == []

    answer = await site.client.post(f"{INDEX}/{index['id']}/use")
    assert answer.status_code == 200, answer.text
    state = answer.json()
    assert (state["using"], state["using_built_in"]) == (NAME, False)
    assert state["indexes"][0]["in_use"] is True

    after = await found(site, "barn")
    assert sorted(after[:4]) == [f"barn-{n}.jpg" for n in range(4)]
    assert after != before
    # The query was worded by the index's own model, loaded once.
    assert await found(site, "pond") != after
    assert models == [NAME]
    async with site.factory() as db:
        assert (await load_config(db)).search_index_id == index["id"]
        logged = (
            await db.scalars(
                select(AuditLog).where(AuditLog.event == "local_models.search_switched")
            )
        ).all()
        assert [entry.detail["to"] for entry in logged] == [NAME]


async def test_more_like_this_is_compared_in_the_index_search_reads(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    barn = made["barn"][0]
    await site.client.post(f"{INDEX}/{index['id']}/use")
    answer = await site.client.get(f"{SEARCH}/similar/{barn}", params={"limit": 3})
    assert answer.status_code == 200, answer.text
    assert sorted(hit["filename"] for hit in answer.json()) == [
        "barn-1.jpg",
        "barn-2.jpg",
        "barn-3.jpg",
    ]


async def test_an_index_that_is_not_complete_cannot_be_switched_to(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    stand_in(monkeypatch)
    index = await started(site, await with_siglip(site))
    assert "not complete" in index["not_ready"]
    answer = await site.client.post(f"{INDEX}/{index['id']}/use")
    assert answer.status_code == 409 and "not complete" in answer.text
    async with site.factory() as db:
        assert (await load_config(db)).search_index_id == ""


async def test_a_stopped_index_cannot_be_switched_to_and_one_in_use_cannot_be_stopped(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopped, it takes no new files: search would not find them."""
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    assert (await site.client.post(f"{INDEX}/{index['id']}/stop")).status_code == 200
    refused = await site.client.post(f"{INDEX}/{index['id']}/use")
    assert refused.status_code == 409 and "stopped" in refused.text

    resumed = await site.client.post(f"{INDEX}/{index['id']}/resume", json={"when": "now"})
    assert resumed.status_code == 202, resumed.text
    await site.drain()
    assert (await site.client.post(f"{INDEX}/{index['id']}/use")).status_code == 200
    held = await site.client.post(f"{INDEX}/{index['id']}/stop")
    assert held.status_code == 409 and "Search is reading this index" in held.text
    assert (await shown(site))["state"] == "filling"


async def test_the_way_back_is_at_once_and_keeps_the_index(
    site: Site, monkeypatch: pytest.MonkeyPatch, models: list[str]
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    await site.client.post(f"{INDEX}/{index['id']}/use")
    switched = await found(site, "barn")

    back = await site.client.post(f"{INDEX}/built-in/use")
    assert back.status_code == 200, back.text
    state = back.json()
    assert (state["using"], state["using_built_in"]) == (BUILT_IN, True)
    kept = state["indexes"][0]
    assert (kept["in_use"], kept["complete"], kept["state"], kept["not_ready"]) == (
        False,
        True,
        "filling",
        None,
    )
    # The model that worded queries is let go of, and search no longer
    # reads its vectors.
    assert models[-1] == f"released {NAME}"
    assert await found(site, "barn") != switched
    async with site.factory() as db:
        assert len((await db.scalars(select(FrameVector.frame_id))).all()) == 12


async def test_when_the_chosen_index_cannot_answer_search_reads_the_built_in_and_says_why(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    await site.client.post(f"{INDEX}/{index['id']}/use")
    async with site.factory() as db:
        await db.execute(delete(LocalModel))
        await db.commit()
    search_space.forget()
    answer = await site.client.get(SEARCH, params={"q": "barn"})
    body = answer.json()
    # Still an answer, from the built-in vectors; not "nothing found".
    assert body["visual_status"] == "ready" and len(body["visual_hits"]) > 0
    state = (await site.client.get(INDEX)).json()
    assert state["using_built_in"] is True
    assert "has been removed" in state["using_problem"]

    async with site.factory() as db:
        await db.execute(delete(SearchIndex))
        await db.commit()
    state = (await site.client.get(INDEX)).json()
    assert "not there any more" in state["using_problem"]
    assert (await site.client.get(SEARCH, params={"q": "barn"})).json()["visual_status"] == "ready"


async def test_a_query_of_another_length_than_the_index_is_never_compared(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model's files were replaced by another's, say."""
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    await site.client.post(f"{INDEX}/{index['id']}/use")

    class Longer(ByColour):
        def __init__(self, folder: Any, name: str, threads: int = 3) -> None:
            super().__init__(name)
            self.folder = folder

        def embed_text(self, text: str) -> embeddings.EmbeddingResult:
            return embeddings.EmbeddingResult([0.5] * 4, self.model_name)

    search_space.forget()
    monkeypatch.setattr(embeddings, "OnnxSearchProvider", Longer)
    body = (await site.client.get(SEARCH, params={"q": "barn"})).json()
    assert (body["visual_status"], body["visual_hits"]) == ("unavailable", [])


async def test_try_it_on_a_sample_answers_from_one_index_and_changes_nothing(
    site: Site, monkeypatch: pytest.MonkeyPatch, models: list[str]
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    tried = await site.client.post(f"{INDEX}/try", json={"index_id": index["id"], "words": "barn"})
    assert tried.status_code == 200, tried.text
    body = tried.json()
    assert (body["name"], body["words"], body["made"], body["frames"]) == (NAME, "barn", 12, 12)
    assert sorted(hit["filename"] for hit in body["hits"][:4]) == [
        f"barn-{n}.jpg" for n in range(4)
    ]
    assert body["words_seconds"] >= 0 and body["search_seconds"] >= 0
    # Loaded for the try, and let go of after: search does not read it.
    assert models == [NAME, f"released {NAME}"]
    state = (await site.client.get(INDEX)).json()
    assert state["using_built_in"] is True

    built_in = await site.client.post(f"{INDEX}/try", json={"words": "  barn  "})
    assert built_in.status_code == 200, built_in.text
    assert (built_in.json()["name"], built_in.json()["words"]) == (BUILT_IN, "barn")


async def test_trying_the_index_search_reads_keeps_its_model_loaded(
    site: Site, monkeypatch: pytest.MonkeyPatch, models: list[str]
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    await site.client.post(f"{INDEX}/{index['id']}/use")
    await found(site, "barn")
    tried = await site.client.post(f"{INDEX}/try", json={"index_id": index["id"], "words": "pond"})
    assert tried.status_code == 200, tried.text
    assert models == [NAME]


async def test_an_index_with_no_vectors_yet_says_so_when_tried(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await a_catalogue(site)
    stand_in(monkeypatch)
    index = await started(site, await with_siglip(site))
    tried = await site.client.post(f"{INDEX}/try", json={"index_id": index["id"], "words": "barn"})
    assert tried.status_code == 409 and "no vectors yet" in tried.text
    missing = await site.client.post(
        f"{INDEX}/try", json={"index_id": str(uuid.uuid4()), "words": "barn"}
    )
    assert missing.status_code == 404


async def test_a_reader_cannot_switch_or_try(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    reader = await site.reader()
    try:
        for path, body in (
            (f"{INDEX}/{index['id']}/use", None),
            (f"{INDEX}/built-in/use", None),
            (f"{INDEX}/try", {"words": "barn"}),
        ):
            answer = await reader.post(path, json=body)
            assert answer.status_code == 403, (path, answer.text)
    finally:
        await reader.aclose()


async def test_a_paused_lane_refuses_a_try_that_would_load_another_model(
    site: Site, monkeypatch: pytest.MonkeyPatch, models: list[str]
) -> None:
    await a_catalogue(site)
    index = await complete_index(site, monkeypatch)
    paused = await site.client.put(f"{page_tests.URL}/settings", json={"paused": True})
    assert paused.status_code == 200, paused.text
    tried = await site.client.post(f"{INDEX}/try", json={"index_id": index["id"], "words": "barn"})
    assert tried.status_code == 409 and models == []


_ = search_tests
