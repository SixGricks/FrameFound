"""Tagging many assets at once: one tag put on, or taken off, a selection.

Browse and Search could only tag by opening each asset's own page, and every
one of those queued a pass over the library. This is one request and one
pass, by the rule bulk review already follows.
"""

import uuid

from sqlalchemy import func, select
from test_tags_api import env  # noqa: F401 - pytest fixture
from test_tags_bulk import _queue, _sources

from framefound.db.models import AssetTag, Tag

URL = "/api/v1/tags/bulk"


def _ids(assets: list) -> list[str]:
    return [str(a) for a in assets]


async def test_a_new_tag_goes_on_every_asset_and_is_learned_once(env: dict) -> None:  # noqa: F811
    assets = env["assets"][:3]
    resp = await env["client"].post(URL, json={"asset_ids": _ids(assets), "name": " Power Broom "})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["name"], body["slug"]) == ("Power Broom", "power-broom")
    assert (body["changed"], body["already"], body["missing"]) == (3, 0, 0)
    sources = await _sources(env, body["tag_id"])
    assert [sources[uuid.UUID(str(a))] for a in assets] == ["manual"] * 3
    assert env["learned"] == [body["tag_id"]]


async def test_an_existing_tag_is_used_whatever_the_spelling(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    resp = await env["client"].post(
        URL, json={"asset_ids": _ids(env["assets"][1:2]), "name": "power broom"}
    )
    assert resp.json()["tag_id"] == tag_id
    async with env["factory"]() as db:
        assert (await db.execute(select(func.count()).select_from(Tag))).scalar_one() == 1


async def test_tagging_by_hand_settles_a_suggestion_and_overrides_a_no(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=3)
    await env["client"].post(f"/api/v1/tags/{tag_id}/decide", json={"reject": [str(ids[2])]})
    env["learned"].clear()
    resp = await env["client"].post(URL, json={"asset_ids": _ids(ids), "name": "Power Broom"})
    assert resp.json()["changed"] == 3
    sources = await _sources(env, tag_id)
    assert [sources[i] for i in ids] == ["manual"] * 3
    async with env["factory"]() as db:
        links = (
            (await db.execute(select(AssetTag).where(AssetTag.asset_id.in_(ids)))).scalars().all()
        )
    assert all(link.confidence is None for link in links)
    assert env["learned"] == [tag_id]


async def test_assets_already_tagged_are_counted_and_left_alone(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=1)
    first = env["assets"][0]
    resp = await env["client"].post(
        URL, json={"asset_ids": _ids([first, ids[0]]), "name": "Power Broom"}
    )
    body = resp.json()
    assert (body["changed"], body["already"]) == (1, 1)


async def test_nothing_changed_is_no_pass_over_the_library(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    resp = await env["client"].post(
        URL, json={"asset_ids": _ids(env["assets"][:1]), "name": "Power Broom"}
    )
    assert resp.json()["changed"] == 0
    assert env["learned"] == []


async def test_taking_a_tag_off_is_kept_as_a_no(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=2)
    first = env["assets"][0]
    resp = await env["client"].post(
        URL,
        json={"asset_ids": _ids([first, *ids]), "name": "Power Broom", "remove": True},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] == 3
    sources = await _sources(env, tag_id)
    assert sources[uuid.UUID(str(first))] == "rejected"
    assert [sources[i] for i in ids] == ["rejected", "rejected"]
    assert env["learned"] == [tag_id]


async def test_taking_a_tag_off_invents_no_rejections(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    other = env["assets"][1]
    resp = await env["client"].post(
        URL, json={"asset_ids": _ids([other]), "name": "Power Broom", "remove": True}
    )
    body = resp.json()
    assert (body["changed"], body["already"]) == (0, 1)
    assert uuid.UUID(str(other)) not in await _sources(env, tag_id)
    assert env["learned"] == []


async def test_taking_off_a_tag_that_does_not_exist_creates_nothing(env: dict) -> None:  # noqa: F811
    resp = await env["client"].post(
        URL, json={"asset_ids": _ids(env["assets"][:1]), "name": "Nope", "remove": True}
    )
    assert resp.status_code == 404
    async with env["factory"]() as db:
        assert (await db.execute(select(func.count()).select_from(Tag))).scalar_one() == 0


async def test_assets_that_have_gone_are_counted_not_fatal(env: dict) -> None:  # noqa: F811
    gone = str(uuid.uuid4())
    resp = await env["client"].post(
        URL, json={"asset_ids": [*_ids(env["assets"][:1]), gone], "name": "Barn"}
    )
    body = resp.json()
    assert (body["changed"], body["missing"]) == (1, 1)


async def test_a_new_tag_is_not_made_for_assets_that_have_all_gone(env: dict) -> None:  # noqa: F811
    resp = await env["client"].post(URL, json={"asset_ids": [str(uuid.uuid4())], "name": "Barn"})
    assert resp.status_code == 404
    async with env["factory"]() as db:
        assert (await db.execute(select(func.count()).select_from(Tag))).scalar_one() == 0


async def test_the_same_asset_named_twice_is_tagged_once(env: dict) -> None:  # noqa: F811
    one = str(env["assets"][0])
    resp = await env["client"].post(URL, json={"asset_ids": [one, one], "name": "Barn"})
    assert resp.json()["changed"] == 1


async def test_a_name_with_nothing_usable_and_an_empty_selection_are_refused(env: dict) -> None:  # noqa: F811
    one = _ids(env["assets"][:1])
    assert (
        await env["client"].post(URL, json={"asset_ids": one, "name": "!!!"})
    ).status_code == 400
    assert (
        await env["client"].post(URL, json={"asset_ids": [], "name": "Barn"})
    ).status_code == 422
