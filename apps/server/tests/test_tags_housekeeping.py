"""Rename, merge and delete a tag.

There was no endpoint for any of the three: a misspelling, or "horse barn"
beside "Horse Barn stalls", stayed for good.
"""

import uuid

from sqlalchemy import func, select
from test_tags_api import env  # noqa: F401 - pytest fixture
from test_tags_bulk import _queue, _sources

from framefound.db.models import AssetTag, Tag

API = "/api/v1/tags"


async def _tag(env: dict, asset: object, name: str) -> str:  # noqa: F811
    made = (await env["client"].post(f"{API}/assets/{asset}", json={"name": name})).json()
    return next(row["tag_id"] for row in made if row["name"] == name)


async def test_rename_keeps_the_pictures_and_relearns(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=2)
    resp = await env["client"].patch(f"{API}/{tag_id}", json={"name": " Leaf Blower "})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["id"], body["name"], body["slug"]) == (tag_id, "Leaf Blower", "leaf-blower")
    assert (body["asset_count"], body["pending_count"]) == (1, 2)
    assert env["learned"] == [tag_id]
    assert len(await _sources(env, tag_id)) == 3


async def test_a_change_of_capitals_alone_is_a_rename(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    resp = await env["client"].patch(f"{API}/{tag_id}", json={"name": "power broom"})
    assert resp.status_code == 200 and resp.json()["name"] == "power broom"


async def test_a_name_another_tag_has_is_refused_as_a_merge(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    await _tag(env, env["assets"][1], "Barn")
    resp = await env["client"].patch(f"{API}/{tag_id}", json={"name": "barn"})
    assert resp.status_code == 409
    assert "Merge into it" in resp.json()["error"]["message"]
    resp = await env["client"].patch(f"{API}/{tag_id}", json={"name": "!!!"})
    assert resp.status_code == 400
    resp = await env["client"].patch(f"{API}/{uuid.uuid4()}", json={"name": "x"})
    assert resp.status_code == 404


async def test_merge_moves_everything_and_deletes_the_folded_tag(env: dict) -> None:  # noqa: F811
    gone, ids = await _queue(env, n=3)
    await env["client"].post(
        f"{API}/{gone}/decide", json={"accept": [str(ids[0])], "reject": [str(ids[1])]}
    )
    kept = await _tag(env, env["assets"][1], "Leaf Blower")
    env["learned"].clear()
    resp = await env["client"].post(f"{API}/{gone}/merge", json={"into": kept})
    assert resp.status_code == 200, resp.text
    # The taught asset, a yes, a no and one still waiting.
    assert resp.json() == {"into": kept, "name": "Leaf Blower", "moved": 4, "already": 0}
    sources = await _sources(env, kept)
    assert [sources[i] for i in ids] == ["confirmed", "rejected", "suggested"]
    assert len(sources) == 5
    assert env["learned"] == [kept]
    async with env["factory"]() as db:
        assert await db.get(Tag, uuid.UUID(gone)) is None
        left = (
            await db.execute(
                select(func.count()).select_from(AssetTag).where(AssetTag.tag_id == uuid.UUID(gone))
            )
        ).scalar_one()
    assert left == 0


async def test_where_both_tags_are_on_a_picture_the_kept_answer_stays(env: dict) -> None:  # noqa: F811
    gone, ids = await _queue(env, n=3)
    await env["client"].post(f"{API}/{gone}/decide", json={"accept": [str(ids[0]), str(ids[1])]})
    # Kept: a no on ids[0], a guess on ids[1], by hand on ids[2].
    kept = await _tag(env, ids[0], "Leaf Blower")
    await env["client"].delete(f"{API}/assets/{ids[0]}/{kept}")
    async with env["factory"]() as db:
        db.add(
            AssetTag(asset_id=ids[1], tag_id=uuid.UUID(kept), source="suggested", confidence=0.3)
        )
        await db.commit()
    await env["client"].post(f"{API}/assets/{ids[2]}", json={"name": "Leaf Blower"})

    resp = await env["client"].post(f"{API}/{gone}/merge", json={"into": kept})
    body = resp.json()
    sources = await _sources(env, kept)
    # The kept No stays a No; the guess takes the folded Yes; by hand stays,
    # and the folded tag's waiting guess about it is dropped.
    assert [sources[i] for i in ids] == ["rejected", "confirmed", "manual"]
    assert (body["moved"], body["already"]) == (2, 2)


async def test_merge_refuses_itself_and_unknown_tags(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    assert (
        await env["client"].post(f"{API}/{tag_id}/merge", json={"into": tag_id})
    ).status_code == 400
    assert (
        await env["client"].post(f"{API}/{tag_id}/merge", json={"into": str(uuid.uuid4())})
    ).status_code == 404


async def test_delete_takes_the_tag_and_its_answers_and_no_picture(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=2)
    resp = await env["client"].delete(f"{API}/{tag_id}")
    assert resp.status_code == 204
    assert await _sources(env, tag_id) == {}
    listed = (await env["client"].get(API)).json()
    assert all(tag["id"] != tag_id for tag in listed)
    # The pictures are still there.
    assert (await env["client"].get(f"/api/v1/assets/{ids[0]}")).status_code == 200
    assert (await env["client"].delete(f"{API}/{tag_id}")).status_code == 404
