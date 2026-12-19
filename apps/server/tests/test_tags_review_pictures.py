"""Review by picture: the same waiting suggestions as the per-tag queue,
grouped the other way round, with filters for who suggested them and where
the pictures are, and one request to answer several tags on one picture.
"""

import uuid

from test_tags_api import BASE, env  # noqa: F401 - pytest fixture

from framefound.db.models import Asset, AssetTag, Tag

URL = "/api/v1/tags/review/pictures"


async def _shoot(env: dict) -> dict:  # noqa: F811
    """Three pictures in two folders, with suggestions from two sources:

    tuesday/a.jpg   Fairway (match 0.9), Bunker (local 0.6)
    tuesday/b.jpg   Fairway (local, no score)
    monday/sub/c.jpg  Bunker (match 0.4, origin unset as on old rows)
    """
    async with env["factory"]() as db:
        library_id = (await db.get(Asset, env["assets"][0])).library_id
        tags = {}
        for name in ("Fairway", "Bunker"):
            tag = Tag(name=name, slug=name.lower())
            db.add(tag)
            tags[name] = tag
        pictures = {}
        for path in ("tuesday/a.jpg", "tuesday/b.jpg", "monday/sub/c.jpg"):
            asset = Asset(
                library_id=library_id,
                relative_path=path,
                filename=path.rpartition("/")[2],
                extension="jpg",
                media_type="image",
                size_bytes=1000,
                mtime=BASE,
                availability="online",
            )
            db.add(asset)
            pictures[asset.filename] = asset
        await db.flush()

        def suggest(picture: str, tag: str, origin: str | None, confidence: float | None) -> None:
            db.add(
                AssetTag(
                    asset_id=pictures[picture].id,
                    tag_id=tags[tag].id,
                    source="suggested",
                    origin=origin,
                    confidence=confidence,
                )
            )

        suggest("a.jpg", "Fairway", "clip", 0.9)
        suggest("a.jpg", "Bunker", "local", 0.6)
        suggest("b.jpg", "Fairway", "local", None)
        suggest("c.jpg", "Bunker", None, 0.4)
        await db.commit()
        return {
            "library": str(library_id),
            "tags": {name: str(tag.id) for name, tag in tags.items()},
            "pictures": {name: str(asset.id) for name, asset in pictures.items()},
        }


def _shape(body: dict) -> list[tuple[str, list[str]]]:
    return [(p["filename"], [s["name"] for s in p["suggestions"]]) for p in body["pictures"]]


async def test_pictures_come_in_folder_order_with_every_tag_suggested(env: dict) -> None:  # noqa: F811
    await _shoot(env)
    body = (await env["client"].get(URL)).json()
    assert _shape(body) == [
        ("c.jpg", ["Bunker"]),
        ("a.jpg", ["Fairway", "Bunker"]),
        ("b.jpg", ["Fairway"]),
    ]
    assert body["total"] == 3 and body["more"] is False
    assert body["folders"] == ["monday/sub", "tuesday"]
    # A row with no origin is the learner's.
    assert body["origins"] == {"clip": 2, "local": 2}
    assert body["pictures"][1]["folder"] == "tuesday"
    assert body["pictures"][0]["suggestions"][0]["origin"] == "clip"


async def test_a_source_keeps_only_its_own_suggestions(env: dict) -> None:  # noqa: F811
    await _shoot(env)
    body = (await env["client"].get(URL, params={"origin": "local"})).json()
    assert _shape(body) == [("a.jpg", ["Bunker"]), ("b.jpg", ["Fairway"])]
    assert body["total"] == 2
    # The counts still say what the other choices hold.
    assert body["origins"] == {"clip": 2, "local": 2}
    body = (await env["client"].get(URL, params={"origin": "clip"})).json()
    assert _shape(body) == [("c.jpg", ["Bunker"]), ("a.jpg", ["Fairway"])]
    assert (await env["client"].get(URL, params={"origin": "nobody"})).status_code == 422


async def test_a_folder_takes_in_the_folders_under_it(env: dict) -> None:  # noqa: F811
    await _shoot(env)
    body = (await env["client"].get(URL, params={"folder": "monday"})).json()
    assert _shape(body) == [("c.jpg", ["Bunker"])]
    assert body["origins"] == {"clip": 1}
    # The whole list of folders stays, to pick another from.
    assert body["folders"] == ["monday/sub", "tuesday"]
    # A name that only starts the same is another folder.
    assert (await env["client"].get(URL, params={"folder": "tues"})).json()["total"] == 0
    assert (await env["client"].get(URL, params={"folder": "/tuesday/"})).json()["total"] == 2
    # Nor is a folder name a pattern: "_" and "%" mean themselves.
    for pattern in ("tu_sday", "%"):
        body = (await env["client"].get(URL, params={"folder": pattern})).json()
        assert body["total"] == 0 and body["pictures"] == []


async def test_a_library_and_a_limit(env: dict) -> None:  # noqa: F811
    made = await _shoot(env)
    here = (await env["client"].get(URL, params={"library_id": made["library"]})).json()
    assert here["total"] == 3
    elsewhere = (await env["client"].get(URL, params={"library_id": str(uuid.uuid4())})).json()
    assert elsewhere == {"pictures": [], "total": 0, "more": False, "origins": {}, "folders": []}
    one = (await env["client"].get(URL, params={"limit": 1})).json()
    assert len(one["pictures"]) == 1 and one["total"] == 3


async def test_answering_a_picture_settles_each_tag_and_relearns_each_once(env: dict) -> None:  # noqa: F811
    made = await _shoot(env)
    a = made["pictures"]["a.jpg"]
    resp = await env["client"].post(
        f"{URL}/{a}",
        json={"accept": [made["tags"]["Fairway"]], "reject": [made["tags"]["Bunker"]]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "accepted": 1,
        "rejected": 1,
        "skipped": 0,
        "accepted_ids": [made["tags"]["Fairway"]],
        "rejected_ids": [made["tags"]["Bunker"]],
    }
    assert sorted(env["learned"]) == sorted(made["tags"].values())
    # The picture has left the queue; the others have not.
    body = (await env["client"].get(URL)).json()
    assert _shape(body) == [("c.jpg", ["Bunker"]), ("b.jpg", ["Fairway"])]
    on_asset = (await env["client"].get(f"/api/v1/tags/assets/{a}")).json()
    assert {row["name"]: row["source"] for row in on_asset} == {"Fairway": "confirmed"}


async def test_an_answer_given_meanwhile_stands(env: dict) -> None:  # noqa: F811
    made = await _shoot(env)
    a, fairway = made["pictures"]["a.jpg"], made["tags"]["Fairway"]
    await env["client"].post(f"{URL}/{a}", json={"reject": [fairway]})
    env["learned"].clear()
    resp = await env["client"].post(
        f"{URL}/{a}", json={"accept": [fairway, made["tags"]["Bunker"], str(uuid.uuid4())]}
    )
    # Only Bunker was this request's doing, and only Bunker is named back.
    assert resp.json() == {
        "accepted": 1,
        "rejected": 0,
        "skipped": 2,
        "accepted_ids": [made["tags"]["Bunker"]],
        "rejected_ids": [],
    }
    assert env["learned"] == [made["tags"]["Bunker"]]


async def test_what_cannot_be_answered_is_refused(env: dict) -> None:  # noqa: F811
    made = await _shoot(env)
    a, fairway = made["pictures"]["a.jpg"], made["tags"]["Fairway"]
    assert (await env["client"].post(f"{URL}/{a}", json={})).status_code == 422
    both = await env["client"].post(f"{URL}/{a}", json={"accept": [fairway], "reject": [fairway]})
    assert both.status_code == 422
    gone = await env["client"].post(f"{URL}/{uuid.uuid4()}", json={"accept": [fairway]})
    assert gone.status_code == 404
