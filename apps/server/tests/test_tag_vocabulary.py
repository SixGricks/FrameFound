"""A tag list for each library.

- **A library with no list uses every tag.** Nothing changes until one is
  chosen.
- **A tag off a library's list is not suggested there** by the learner (on
  arrival, or in its sweep of the catalogue) or by a reviewer.
- **The list never limits the operator.** Tagging by hand, or saying yes,
  puts the tag on the library's list.
- **Nothing already on a picture is touched** by changing the list.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.ai import tag_review, tagging
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Asset, AssetTag, Frame, Library, LibraryTag, Tag
from framefound.media import tag_vocabulary
from framefound.processing import tag_tasks

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}
BASE = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
WIDTH = 8


def unit(*components: float) -> list[float]:
    return tagging.normalise(list(components) + [0.0] * (WIDTH - len(components)))


GREEN, KITCHEN = unit(1), unit(0, 1)


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'vocabulary.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "vocabulary-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    # The learner runs on a worker; note what would be queued instead.
    monkeypatch.setattr("framefound.api.v1.tags._relearn", lambda tag_id: None)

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

    async with factory() as db:
        golf = Library(name="Golf", root_path=str(tmp_path / "golf"))
        houses = Library(name="Houses", root_path=str(tmp_path / "houses"))
        green = Tag(name="Green", slug="green", prototype=GREEN, threshold=0.8)
        kitchen = Tag(name="Kitchen", slug="kitchen", prototype=KITCHEN, threshold=0.8)
        db.add_all([golf, houses, green, kitchen])
        await db.commit()
        ids = {"golf": golf.id, "houses": houses.id, "green": green.id, "kitchen": kitchen.id}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (
            await client.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        ).status_code == 201
        yield {"client": client, "factory": factory, "counter": [0], **ids}
    await engine.dispose()
    get_settings.cache_clear()


async def _picture(env: dict, library: str, vector: list[float]) -> uuid.UUID:
    """One still in a library that looks like `vector`."""
    env["counter"][0] += 1
    name = f"p{env['counter'][0]}.jpg"
    async with env["factory"]() as db:
        asset = Asset(
            library_id=env[library],
            relative_path=name,
            filename=name,
            extension="jpg",
            media_type="image",
            size_bytes=1,
            mtime=BASE,
            availability="online",
        )
        db.add(asset)
        await db.flush()
        db.add(Frame(asset_id=asset.id, ts_ms=0, relative_path=name, embedding=vector))
        await db.commit()
        return asset.id


async def _tags_on(env: dict, asset_id: uuid.UUID) -> dict[uuid.UUID, str]:
    async with env["factory"]() as db:
        rows = await db.execute(
            select(AssetTag.tag_id, AssetTag.source).where(AssetTag.asset_id == asset_id)
        )
        return {tag_id: source for tag_id, source in rows}


async def _arrive(env: dict, asset_id: uuid.UUID) -> None:
    async with env["factory"]() as db:
        await tag_tasks.suggest_tags_for_asset(db, asset_id)
        await db.commit()


async def _choose(env: dict, library: str, tags: list[str] | None) -> dict:
    body = {"tag_ids": None if tags is None else [str(env[tag]) for tag in tags]}
    resp = await env["client"].put(f"/api/v1/libraries/{env[library]}/tags", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _list(env: dict, library: str) -> set[uuid.UUID] | None:
    async with env["factory"]() as db:
        return await tag_vocabulary.listed(db, env[library])


# ---------------------------------------------------------------- the list


async def test_a_library_with_no_list_is_offered_every_tag(env: dict) -> None:
    picture = await _picture(env, "golf", KITCHEN)
    await _arrive(env, picture)
    assert await _tags_on(env, picture) == {env["kitchen"]: "suggested"}

    shown = (await env["client"].get(f"/api/v1/libraries/{env['golf']}/tags")).json()
    assert shown["has_list"] is False
    assert [(tag["name"], tag["listed"]) for tag in shown["tags"]] == [
        ("Green", True),
        ("Kitchen", True),
    ]
    assert shown["tags"][1]["waiting_here"] == 1


async def test_new_footage_is_offered_only_its_librarys_tags(env: dict) -> None:
    shown = await _choose(env, "golf", ["green"])
    assert shown["has_list"] is True
    assert [(tag["name"], tag["listed"]) for tag in shown["tags"]] == [
        ("Green", True),
        ("Kitchen", False),
    ]
    looks_like_a_kitchen = await _picture(env, "golf", KITCHEN)
    a_green = await _picture(env, "golf", GREEN)
    a_kitchen = await _picture(env, "houses", KITCHEN)
    for picture in (looks_like_a_kitchen, a_green, a_kitchen):
        await _arrive(env, picture)

    assert await _tags_on(env, looks_like_a_kitchen) == {}
    assert await _tags_on(env, a_green) == {env["green"]: "suggested"}
    # The other library has no list and is as before.
    assert await _tags_on(env, a_kitchen) == {env["kitchen"]: "suggested"}


async def test_the_sweep_of_the_catalogue_skips_a_library_that_left_the_tag_off(
    env: dict,
) -> None:
    await _choose(env, "golf", ["green"])
    for library in ("golf", "houses"):
        for _ in range(3):
            await _picture(env, library, GREEN)
    in_golf = await _picture(env, "golf", KITCHEN)
    in_houses = await _picture(env, "houses", KITCHEN)
    async with env["factory"]() as db:
        tag = await db.get(Tag, env["kitchen"])
        assert tag is not None
        # Two examples, so the tag has a bar of its own to set.
        for _ in range(2):
            example = await _picture(env, "houses", KITCHEN)
            db.add(AssetTag(asset_id=example, tag_id=tag.id, source="manual"))
        await db.commit()
        await tag_tasks._score_library(db, tag)
        await db.commit()

    assert await _tags_on(env, in_houses) == {env["kitchen"]: "suggested"}
    assert await _tags_on(env, in_golf) == {}


async def test_a_reviewer_cannot_suggest_a_tag_that_is_off_the_list(env: dict) -> None:
    await _choose(env, "golf", ["green"])
    picture = await _picture(env, "golf", GREEN)
    proposals = [
        tag_review.TagProposal(name="Kitchen", confidence=0.9, existing=True),
        tag_review.TagProposal(name="Green", confidence=0.9, existing=True),
        tag_review.TagProposal(name="Bunker", confidence=0.9, existing=False),
    ]
    async with env["factory"]() as db:
        outcomes = await tag_review.write_proposals(db, picture, proposals, origin="claude")
        await db.commit()
        bunker = (await db.execute(select(Tag.id).where(Tag.slug == "bunker"))).scalar_one()
        # What a reviewer is shown for this library is its own list.
        assert [name for name, _ in await tag_review.vocabulary(db, env["golf"])] == [
            "Bunker",
            "Green",
        ]
        assert len(await tag_review.vocabulary(db, env["houses"])) == 3
        assert len(await tag_review.vocabulary(db)) == 3

    assert outcomes["Kitchen"] == tag_review.OUTCOME_NOT_LISTED
    assert await _tags_on(env, picture) == {env["green"]: "suggested", bunker: "suggested"}
    # The new word was proposed for a golf picture: it is a golf tag.
    assert await _list(env, "golf") == {env["green"], bunker}


# ------------------------------------------------------------ the operator


async def test_tagging_by_hand_puts_the_tag_on_the_list(env: dict) -> None:
    client: AsyncClient = env["client"]
    await _choose(env, "golf", ["green"])
    picture = await _picture(env, "golf", KITCHEN)

    added = await client.post(f"/api/v1/tags/assets/{picture}", json={"name": "Kitchen"})
    assert added.status_code == 201, added.text
    assert await _tags_on(env, picture) == {env["kitchen"]: "manual"}
    assert await _list(env, "golf") == {env["green"], env["kitchen"]}
    # A library with no list does not get one from a tag being used.
    other = await _picture(env, "houses", GREEN)
    await client.post(f"/api/v1/tags/assets/{other}", json={"name": "Green"})
    assert await _list(env, "houses") is None


async def test_saying_yes_puts_the_tag_on_the_list_and_no_does_not(env: dict) -> None:
    client: AsyncClient = env["client"]
    one, two, three = [await _picture(env, "golf", KITCHEN) for _ in range(3)]
    for picture in (one, two, three):
        await _arrive(env, picture)
    # Chosen after the suggestions were made: they are left waiting.
    shown = await _choose(env, "golf", ["green"])
    assert shown["tags"][1]["waiting_here"] == 3

    no = await client.post(
        f"/api/v1/tags/assets/{one}/{env['kitchen']}/decide", json={"accept": False}
    )
    assert no.status_code == 200, no.text
    assert await _list(env, "golf") == {env["green"]}

    yes = await client.post(
        f"/api/v1/tags/{env['kitchen']}/decide", json={"accept": [str(two)], "reject": []}
    )
    assert yes.status_code == 200, yes.text
    assert await _list(env, "golf") == {env["green"], env["kitchen"]}


async def test_going_back_to_every_tag_and_an_empty_list_is_refused(env: dict) -> None:
    client: AsyncClient = env["client"]
    await _choose(env, "golf", ["green"])
    empty = await client.put(f"/api/v1/libraries/{env['golf']}/tags", json={"tag_ids": []})
    assert empty.status_code == 400
    assert await _list(env, "golf") == {env["green"]}

    shown = await _choose(env, "golf", None)
    assert shown["has_list"] is False
    async with env["factory"]() as db:
        assert (await db.execute(select(LibraryTag))).scalars().all() == []
