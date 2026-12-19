"""Undo, and changing an answer: pictures already answered for a tag get a
new answer in one request, and the tag re-learns once.

A bulk Yes with one wrong tile in it, or a No pressed on the wrong picture,
had no way back short of opening that asset's page.
"""

import uuid

from test_tags_api import env  # noqa: F401 - pytest fixture
from test_tags_bulk import _queue, _sources


async def _answered(env: dict, n: int = 4) -> tuple[str, list[uuid.UUID]]:  # noqa: F811
    """A queue of `n`, the first half confirmed and the rest refused."""
    tag_id, ids = await _queue(env, n=n)
    half = n // 2
    resp = await env["client"].post(
        f"/api/v1/tags/{tag_id}/decide",
        json={"accept": [str(i) for i in ids[:half]], "reject": [str(i) for i in ids[half:]]},
    )
    assert resp.status_code == 200, resp.text
    env["learned"].clear()
    return tag_id, ids


def _url(tag_id: str) -> str:
    return f"/api/v1/tags/{tag_id}/answers"


async def test_undo_puts_answers_back_in_the_queue_and_relearns_once(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _answered(env)
    resp = await env["client"].post(
        _url(tag_id), json={"asset_ids": [str(i) for i in ids], "to": "waiting"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"changed": 4, "skipped": 0}
    sources = await _sources(env, tag_id)
    assert [sources[i] for i in ids] == ["suggested"] * 4
    assert env["learned"] == [tag_id]
    waiting = (await env["client"].get(f"/api/v1/tags/{tag_id}/pending")).json()
    assert {row["asset_id"] for row in waiting} == {str(i) for i in ids}


async def test_a_yes_becomes_a_no_and_back(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _answered(env)
    await env["client"].post(_url(tag_id), json={"asset_ids": [str(ids[0])], "to": "no"})
    await env["client"].post(_url(tag_id), json={"asset_ids": [str(ids[3])], "to": "yes"})
    sources = await _sources(env, tag_id)
    assert (sources[ids[0]], sources[ids[3]]) == ("rejected", "confirmed")


async def test_what_is_still_waiting_or_already_so_is_skipped(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _queue(env, n=3)
    await env["client"].post(f"/api/v1/tags/{tag_id}/decide", json={"accept": [str(ids[0])]})
    env["learned"].clear()
    resp = await env["client"].post(
        _url(tag_id),
        json={"asset_ids": [str(ids[0]), str(ids[1]), str(uuid.uuid4())], "to": "yes"},
    )
    # ids[0] is a yes already, ids[1] still waits, the third is nothing.
    assert resp.json() == {"changed": 0, "skipped": 3}
    assert (await _sources(env, tag_id))[ids[1]] == "suggested"
    assert env["learned"] == []


async def test_a_tag_put_on_by_hand_stays_by_hand_on_yes_and_can_be_refused(env: dict) -> None:  # noqa: F811
    tag_id, _ = await _queue(env, n=0)
    first = uuid.UUID(str(env["assets"][0]))
    resp = await env["client"].post(_url(tag_id), json={"asset_ids": [str(first)], "to": "yes"})
    assert resp.json()["changed"] == 0
    assert (await _sources(env, tag_id))[first] == "manual"
    resp = await env["client"].post(_url(tag_id), json={"asset_ids": [str(first)], "to": "no"})
    assert resp.json()["changed"] == 1
    # The asset page's Undo after taking a tag off: it is a yes again.
    resp = await env["client"].post(_url(tag_id), json={"asset_ids": [str(first)], "to": "yes"})
    assert resp.json()["changed"] == 1
    assert (await _sources(env, tag_id))[first] == "confirmed"


async def test_the_answered_list_holds_both_answers_and_filters(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _answered(env)
    rows = (await env["client"].get(f"/api/v1/tags/{tag_id}/answered")).json()
    by_id = {row["asset_id"]: row for row in rows}
    assert [by_id[str(i)]["answer"] for i in ids] == ["yes", "yes", "no", "no"]
    # The asset the tag was taught on by hand is there too, as a yes.
    assert by_id[str(env["assets"][0])] == {
        "asset_id": str(env["assets"][0]),
        "filename": by_id[str(env["assets"][0])]["filename"],
        "media_type": by_id[str(env["assets"][0])]["media_type"],
        "answer": "yes",
        "suggested": False,
        "origin": None,
    }
    # Latest first.
    assert [row["asset_id"] for row in rows][:4] == [str(i) for i in reversed(ids)]
    only_no = (await env["client"].get(f"/api/v1/tags/{tag_id}/answered?answer=no")).json()
    assert {row["asset_id"] for row in only_no} == {str(ids[2]), str(ids[3])}
    still_waiting = (await env["client"].get(f"/api/v1/tags/{tag_id}/pending")).json()
    assert still_waiting == []


async def test_an_unknown_tag_and_an_unknown_answer_are_refused(env: dict) -> None:  # noqa: F811
    one = [str(env["assets"][0])]
    resp = await env["client"].post(_url(str(uuid.uuid4())), json={"asset_ids": one, "to": "no"})
    assert resp.status_code == 404
    tag_id, _ = await _queue(env, n=0)
    resp = await env["client"].post(_url(tag_id), json={"asset_ids": one, "to": "maybe"})
    assert resp.status_code == 422
    resp = await env["client"].post(_url(tag_id), json={"asset_ids": [], "to": "no"})
    assert resp.status_code == 422


async def test_the_answered_list_reads_further_back_a_page_at_a_time(env: dict) -> None:  # noqa: F811
    tag_id, ids = await _answered(env, n=6)
    url = f"/api/v1/tags/{tag_id}/answered"
    everything = [row["asset_id"] for row in (await env["client"].get(url)).json()]
    first = (await env["client"].get(url, params={"limit": 3})).json()
    second = (await env["client"].get(url, params={"limit": 3, "offset": 3})).json()
    assert [row["asset_id"] for row in first + second] == everything[:6]
    assert not {row["asset_id"] for row in first} & {row["asset_id"] for row in second}
    refused = (await env["client"].get(url, params={"answer": "no", "offset": 1})).json()
    assert len(refused) == 2 and {row["answer"] for row in refused} == {"no"}
    assert (await env["client"].get(url, params={"offset": -1})).status_code == 422
