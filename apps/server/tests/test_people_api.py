"""The face review flow.

The operator chose confirm-before-it-counts, so these tests are mostly about
what must NOT happen: nothing attributed without agreement, and a rejection
that sticks. A face database that is confidently wrong is worse than one that
asks.
"""

import math
import uuid as uuidlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Asset, Face, Frame, Library, Person

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}
BASE = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _vec(seed: float) -> list[float]:
    vector = [0.0] * 512
    vector[0], vector[1] = math.cos(seed), math.sin(seed)
    return vector


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'people.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "people-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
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

    async with factory() as db:
        library = Library(name="L", root_path=str(tmp_path))
        db.add(library)
        await db.flush()
        person = Person(name="", slug="", face_count=0)
        db.add(person)
        await db.flush()

        face_ids: list[str] = []
        for i in range(3):
            asset = Asset(
                library_id=library.id,
                relative_path=f"p{i}.jpg",
                filename=f"p{i}.jpg",
                extension="jpg",
                media_type="image",
                size_bytes=1000,
                mtime=BASE,
                availability="online",
            )
            db.add(asset)
            await db.flush()
            frame = Frame(asset_id=asset.id, ts_ms=0, relative_path=f"f/{i}.jpeg")
            db.add(frame)
            await db.flush()
            face = Face(
                frame_id=frame.id,
                asset_id=asset.id,
                person_id=person.id,
                box_x=0.1,
                box_y=0.1,
                box_w=0.2,
                box_h=0.2,
                detection_score=0.9,
                embedding=_vec(0.05 * i),
                source="detected",
            )
            db.add(face)
            await db.flush()
            face_ids.append(str(face.id))
        await db.commit()
        person_id = str(person.id)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (
            await client.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        ).status_code == 201
        yield {
            "client": client,
            "person_id": person_id,
            "faces": face_ids,
            "factory": factory,
        }
    await engine.dispose()
    get_settings.cache_clear()


async def test_an_unnamed_cluster_is_listed_as_work_to_do(env: dict) -> None:
    body = (await env["client"].get("/api/v1/people")).json()
    assert len(body) == 1
    assert body[0]["named"] is False
    assert body[0]["name"] == "Unnamed person", "never invent a name"
    assert body[0]["pending_count"] == 3
    assert body[0]["confirmed_count"] == 0, "nothing counts before agreement"


async def test_naming_a_cluster_confirms_the_faces_in_it(env: dict) -> None:
    """Naming is the operator looking at the group and saying who it is. Asking
    them to then tick each face is asking the same question twice."""
    resp = await env["client"].put(
        f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian Kelly"}
    )
    assert resp.status_code == 200
    assert resp.json()["named"] is True
    assert resp.json()["slug"] == "brian-kelly"

    detail = (await env["client"].get(f"/api/v1/people/{env['person_id']}")).json()
    assert detail["confirmed_count"] == 3
    assert detail["pending_count"] == 0


async def test_two_people_cannot_share_a_name(env: dict) -> None:
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian Kelly"})
    async with env["factory"]() as db:
        other = Person(name="", slug="")
        db.add(other)
        await db.commit()
        other_id = str(other.id)

    resp = await env["client"].put(f"/api/v1/people/{other_id}/name", json={"name": "brian kelly"})
    assert resp.status_code == 409


async def test_rejecting_a_face_keeps_the_pair_so_it_is_not_offered_again(env: dict) -> None:
    """The face keeps its person_id while rejected. That looks odd and is the
    point: the pair is the judgement, and clearing it would lose which person
    was ruled out."""
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian"})
    resp = await env["client"].post(
        f"/api/v1/people/{env['person_id']}/reject",
        json={"face_ids": [env["faces"][0]]},
    )
    assert resp.json()["rejected"] == 1

    rejected = (
        await env["client"].get(f"/api/v1/people/{env['person_id']}", params={"source": "rejected"})
    ).json()
    assert len(rejected["faces"]) == 1
    assert rejected["faces"][0]["face_id"] == env["faces"][0]


async def test_a_rejected_face_stops_counting_toward_the_person(env: dict) -> None:
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian"})
    await env["client"].post(
        f"/api/v1/people/{env['person_id']}/reject", json={"face_ids": [env["faces"][0]]}
    )
    listing = (await env["client"].get("/api/v1/people")).json()
    assert listing[0]["confirmed_count"] == 2


async def test_person_counts_are_totals_not_the_page(env: dict) -> None:
    """The counts used to be summed over the page of faces returned — so
    someone with 295 faces to review showed "200 pending", and filtering the
    page to detections showed "0 confirmed" for everyone."""
    url = f"/api/v1/people/{env['person_id']}"
    one = (await env["client"].get(url, params={"limit": 1})).json()
    assert len(one["faces"]) == 1
    assert one["pending_count"] == 3

    await env["client"].post(f"{url}/confirm", json={"face_ids": [env["faces"][0]]})
    filtered = (await env["client"].get(url, params={"source": "detected"})).json()
    assert filtered["confirmed_count"] == 1
    assert filtered["pending_count"] == 2


async def test_a_cover_that_moved_to_someone_else_is_never_shown_under_the_old_name(
    env: dict,
) -> None:
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian"})
    moved = env["faces"][0]
    async with env["factory"]() as db:
        person = await db.get(Person, uuidlib.UUID(env["person_id"]))
        assert person is not None
        person.cover_face_id = uuidlib.UUID(moved)
        await db.commit()

    resp = await env["client"].post(
        f"/api/v1/people/faces/{moved}/assign", json={"name": "Aunt Sue"}
    )
    assert resp.status_code == 200, resp.text

    brian = (await env["client"].get("/api/v1/people/suggest/names", params={"q": "bri"})).json()
    assert brian[0]["name"] == "Brian"
    assert brian[0]["cover"] is None or brian[0]["cover"]["face_id"] != moved
    sue = (await env["client"].get("/api/v1/people/suggest/names", params={"q": "sue"})).json()
    assert sue[0]["cover"]["face_id"] == moved, "it is Aunt Sue's photograph now"


async def test_a_rejected_cover_is_let_go(env: dict) -> None:
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian"})
    async with env["factory"]() as db:
        person = await db.get(Person, uuidlib.UUID(env["person_id"]))
        assert person is not None
        person.cover_face_id = uuidlib.UUID(env["faces"][0])
        await db.commit()

    await env["client"].post(
        f"/api/v1/people/{env['person_id']}/reject", json={"face_ids": [env["faces"][0]]}
    )
    brian = (await env["client"].get("/api/v1/people/suggest/names", params={"q": "bri"})).json()
    assert brian[0]["cover"] is None, "a face ruled out is not their picture"


async def test_confirming_a_suggestion_counts_it(env: dict) -> None:
    async with env["factory"]() as db:
        await db.execute(sql_update(Face).values(source="detected"))
        await db.commit()

    resp = await env["client"].post(
        f"/api/v1/people/{env['person_id']}/confirm",
        json={"face_ids": [env["faces"][0], env["faces"][1]]},
    )
    assert resp.json()["confirmed"] == 2


async def test_merging_moves_faces_and_removes_the_absorbed_cluster(env: dict) -> None:
    """Clustering splits one person whenever a haircut moves them far enough in
    embedding space, so merging is the commonest correction there is."""
    async with env["factory"]() as db:
        other = Person(name="", slug="")
        db.add(other)
        await db.flush()
        await db.execute(
            sql_update(Face)
            .where(Face.id == uuidlib.UUID(env["faces"][2]))
            .values(person_id=other.id)
        )
        await db.commit()
        other_id = str(other.id)

    resp = await env["client"].post(f"/api/v1/people/{env['person_id']}/merge/{other_id}")
    assert resp.json()["faces_moved"] == 1
    assert (await env["client"].get(f"/api/v1/people/{other_id}")).status_code == 404


async def test_a_person_cannot_be_merged_into_themselves(env: dict) -> None:
    resp = await env["client"].post(f"/api/v1/people/{env['person_id']}/merge/{env['person_id']}")
    assert resp.status_code == 400


async def test_forgetting_a_person_removes_the_face_vectors_too(env: dict) -> None:
    """Someone asking to be removed from a face database is entitled to
    actually be removed. A soft delete would be a lie about that."""
    await env["client"].delete(f"/api/v1/people/{env['person_id']}")
    assert (await env["client"].get(f"/api/v1/people/{env['person_id']}")).status_code == 404

    async with env["factory"]() as db:
        remaining = (await db.execute(select(func.count()).select_from(Face))).scalar_one()
    assert remaining == 0, "the embeddings must be gone, not just unlinked"


async def test_face_recognition_is_on_by_default(env: dict) -> None:
    body = (await env["client"].get("/api/v1/people/settings/current")).json()
    assert body["enabled"] is True
    assert body["unnamed_clusters"] == 1


async def test_turning_it_off_does_not_delete_the_names(env: dict) -> None:
    """Losing named people on a toggle would be its own bug. Purging is a
    separate, explicit choice."""
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Brian"})
    await env["client"].put("/api/v1/people/settings/current", json={"enabled": False})

    settings = (await env["client"].get("/api/v1/people/settings/current")).json()
    assert settings["enabled"] is False
    assert settings["people_count"] == 1
    assert (await env["client"].get("/api/v1/people")).json()[0]["name"] == "Brian"


async def test_a_crop_box_is_returned_rather_than_an_image(env: dict) -> None:
    """No crop is stored or served: the frame is already available, and a second
    copy of everyone's face would double the most sensitive data here."""
    body = (await env["client"].get(f"/api/v1/people/faces/{env['faces'][0]}/crop-box")).json()
    assert 0 <= body["box_x"] <= 1
    assert 0 <= body["box_w"] <= 1
    assert body["frame_id"]


async def test_people_requires_a_session(env: dict) -> None:
    await env["client"].post("/api/v1/auth/logout")
    assert (await env["client"].get("/api/v1/people")).status_code == 401


async def test_faces_on_a_paired_proxy_are_neither_shown_nor_counted(env: dict) -> None:
    """A proxy processed before it was paired keeps its faces, which are the
    original's faces again. The grid hides them, so the counts, the cover and
    bulk confirm must leave them out too — or the person advertises a queue
    the page cannot clear (Codex review, PR 41)."""
    async with env["factory"]() as db:
        assets = (await db.execute(select(Asset).order_by(Asset.relative_path))).scalars().all()
        await db.execute(
            sql_update(Asset).where(Asset.id == assets[0].id).values(proxy_of_id=assets[1].id)
        )
        # The proxy's face is the detector's most confident: the cover pick
        # would take it first if proxies were not left out.
        await db.execute(
            sql_update(Face).where(Face.asset_id == assets[0].id).values(detection_score=0.99)
        )
        await db.commit()
    url = f"/api/v1/people/{env['person_id']}"

    listing = (await env["client"].get("/api/v1/people")).json()
    assert listing[0]["pending_count"] == 2
    assert listing[0]["cover"]["face_id"] != env["faces"][0]

    detail = (await env["client"].get(url)).json()
    assert detail["pending_count"] == 2
    assert {face["face_id"] for face in detail["faces"]} == set(env["faces"][1:])

    await env["client"].post(f"{url}/confirm-above", json={"min_similarity": 0.0})
    async with env["factory"]() as db:
        proxy_face = await db.get(Face, uuidlib.UUID(env["faces"][0]))
        assert proxy_face is not None and proxy_face.source == "detected"


async def _clip_faces(env: dict, moments: list[int], *, suggested: bool = False) -> list[str]:
    """Faces of this person in one clip, one per moment (milliseconds). With
    `suggested`, they are a sweep's offers to the person instead of members."""
    person_id = uuidlib.UUID(env["person_id"])
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        clip = Asset(
            library_id=library.id,
            relative_path=f"clip-{len(moments)}-{suggested}.mp4",
            filename="party.mp4",
            extension="mp4",
            media_type="video",
            size_bytes=1000,
            mtime=BASE,
            availability="online",
        )
        db.add(clip)
        await db.flush()
        ids: list[str] = []
        for ts_ms in moments:
            frame = Frame(asset_id=clip.id, ts_ms=ts_ms, relative_path=f"f/clip-{ts_ms}.jpeg")
            db.add(frame)
            await db.flush()
            face = Face(
                frame_id=frame.id,
                asset_id=clip.id,
                person_id=None if suggested else person_id,
                suggested_person_id=person_id if suggested else None,
                suggested_similarity=0.8 if suggested else None,
                suggestion_state="pending" if suggested else None,
                box_x=0.1,
                box_y=0.1,
                box_w=0.2,
                box_h=0.2,
                detection_score=0.9,
                embedding=_vec(0.01),
                source="detected",
            )
            db.add(face)
            await db.flush()
            ids.append(str(face.id))
        await db.commit()
    return ids


async def test_a_face_says_whether_it_is_in_a_photograph_or_a_clip_and_when(env: dict) -> None:
    """The review page opens a face's picture in the viewer. It used to ask
    for every asset in turn to learn whether it was a photograph or a clip,
    and a clip played from 0:00 with "the face appears somewhere in this
    clip". The face now says both, so the clip starts where the face is."""
    (in_clip,) = await _clip_faces(env, [12_500])
    (offered,) = await _clip_faces(env, [40_000], suggested=True)
    await env["client"].put(f"/api/v1/people/{env['person_id']}/name", json={"name": "Ann"})

    detail = (await env["client"].get(f"/api/v1/people/{env['person_id']}")).json()
    faces = {face["face_id"]: face for face in detail["faces"]}
    assert (faces[in_clip]["media_type"], faces[in_clip]["ts_ms"]) == ("video", 12_500)
    photo = faces[env["faces"][0]]
    # A photograph's single frame is at 0, which is no moment at all.
    assert (photo["media_type"], photo["ts_ms"]) == ("image", None)

    found = (await env["client"].get(f"/api/v1/people/{env['person_id']}/suggestions")).json()
    assert [(f["face_id"], f["media_type"], f["ts_ms"]) for f in found] == [
        (offered, "video", 40_000)
    ]
    box = (await env["client"].get(f"/api/v1/people/faces/{in_clip}/crop-box")).json()
    assert (box["media_type"], box["ts_ms"]) == ("video", 12_500)


async def test_the_person_page_costs_the_same_queries_however_many_faces_it_shows(
    env: dict,
) -> None:
    """The kind and the moment come with the faces, not one question per
    face: a review queue holds hundreds."""
    from sqlalchemy import event

    engine = env["factory"].kw["bind"].sync_engine
    url = f"/api/v1/people/{env['person_id']}"

    async def selects() -> int:
        seen: list[str] = []

        def capture(_conn, _cursor, statement, _params, _context, _many) -> None:  # type: ignore[no-untyped-def]
            if statement.lstrip().upper().startswith("SELECT"):
                seen.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            resp = await env["client"].get(url)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert resp.status_code == 200
        return len(seen)

    few = await selects()
    await _clip_faces(env, [1_000, 2_000, 3_000, 4_000, 5_000, 6_000])
    many = await selects()
    assert len((await env["client"].get(url)).json()["faces"]) == 9
    assert many == few


async def _group(db: AsyncSession, name: str, faces: int, start: int) -> str:
    """A person with `faces` unreviewed faces, each in a photograph of its own."""
    library_id = (await db.execute(select(Library.id))).scalars().first()
    person = Person(name=name, slug=name.lower().replace(" ", "-"), face_count=0)
    db.add(person)
    await db.flush()
    for i in range(faces):
        asset = Asset(
            library_id=library_id,
            relative_path=f"g{start + i}.jpg",
            filename=f"g{start + i}.jpg",
            extension="jpg",
            media_type="image",
            size_bytes=1000,
            mtime=BASE,
            availability="online",
        )
        db.add(asset)
        await db.flush()
        frame = Frame(asset_id=asset.id, ts_ms=0, relative_path=f"g/{start + i}.jpeg")
        db.add(frame)
        await db.flush()
        db.add(
            Face(
                frame_id=frame.id,
                asset_id=asset.id,
                person_id=person.id,
                box_x=0.1,
                box_y=0.1,
                box_w=0.2,
                box_h=0.2,
                detection_score=0.9,
                embedding=_vec(1.0 + 0.01 * (start + i)),
                source="detected",
            )
        )
    await db.flush()
    return str(person.id)


async def test_named_people_come_before_unnamed_groups_however_small(env: dict) -> None:
    """The fixture's unnamed group has three faces. A named person with one
    face still comes first: with size alone, thousands of unnamed groups
    pushed the people who have names off the page."""
    async with env["factory"]() as db:
        ann = await _group(db, "Ann", 1, 0)
        big = await _group(db, "", 6, 10)
        bob = await _group(db, "Bob", 2, 20)
        small = await _group(db, "", 1, 30)
        await db.commit()

    client = env["client"]
    everyone = [p["id"] for p in (await client.get("/api/v1/people")).json()]
    assert everyone == [bob, ann, big, env["person_id"], small]

    named = (await client.get("/api/v1/people", params={"named_only": True})).json()
    assert [p["id"] for p in named] == [bob, ann]

    unnamed = (await client.get("/api/v1/people", params={"unnamed_only": True})).json()
    assert [p["id"] for p in unnamed] == [big, env["person_id"], small], "largest first"
    assert [p["pending_count"] for p in unnamed] == [6, 3, 1]


async def test_unnamed_groups_page_without_repeating_or_skipping(env: dict) -> None:
    async with env["factory"]() as db:
        made = [await _group(db, "", 2, 100 + 10 * i) for i in range(5)]
        await db.commit()

    client = env["client"]
    seen: list[str] = []
    for offset in (0, 2, 4, 6):
        page = (
            await client.get(
                "/api/v1/people", params={"unnamed_only": True, "limit": 2, "offset": offset}
            )
        ).json()
        seen += [p["id"] for p in page]
    assert seen[0] == env["person_id"], "three faces beats two"
    assert sorted(seen) == sorted([env["person_id"], *made])
    assert len(seen) == len(set(seen))
