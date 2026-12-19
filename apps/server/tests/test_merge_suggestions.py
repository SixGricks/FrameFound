"""Merge suggestions and undo.

The properties that matter, in the order a wrong one would hurt:

- **A suggestion never merges.** Only the operator's answer moves faces.
- **Two groups seen in one picture are never offered.**
- **"Not the same" holds,** and follows either side into a later merge.
- **One lucky face does not propose a merge.**
- **A merge can be taken back:** the person returns under the id and name
  they had, with the faces that came with them as they were, and what was
  decided since the merge stays decided.
"""

import uuid as uuidlib

from httpx import AsyncClient
from sqlalchemy import func, select
from test_face_recheck import World, _run, _vec, env  # noqa: F401

from framefound.ai import merge_suggestions
from framefound.ai import people as people_lib
from framefound.db.models import (
    Face,
    Person,
    PersonMerge,
    PersonMergeSuggestion,
    PersonPairRefusal,
)

# Angles from a person at 0 in the same plane. cos(0.6) = 0.83: the same
# person in another light. cos(1.0) = 0.54: alike enough to be offered.
SAME, ALIKE = 0.6, 1.0


async def _group(
    world: World, vectors: list[list[float]], name: str = "", **more: object
) -> uuidlib.UUID:
    """A group with exactly these faces: confirmed when it has a name."""
    async with world.factory() as db:
        person = Person(name=name, slug=name.lower().replace(" ", "-"))
        db.add(person)
        await db.commit()
        pid = person.id
    for vector in vectors:
        await world.face(vector, person=pid, source="confirmed" if name else "detected", **more)
    async with world.factory() as db:
        person = await db.get(Person, pid)
        assert person is not None
        person.prototype = people_lib.prototype_for(vectors)
        person.face_count = len(vectors) if name else 0
        await db.commit()
    return pid


def _near(angle: float, count: int, plane: int = 0) -> list[list[float]]:
    return [_vec(angle + 0.01 * i, plane) for i in range(count)]


async def _refresh(world: World) -> list[PersonMergeSuggestion]:
    async with world.factory() as db:
        await merge_suggestions.refresh(db)
        rows = await db.execute(select(PersonMergeSuggestion))
        return list(rows.scalars().all())


async def _faces_of(world: World, person: uuidlib.UUID) -> dict[uuidlib.UUID, str]:
    async with world.factory() as db:
        rows = await db.execute(select(Face.id, Face.source).where(Face.person_id == person))
        return {face_id: source for face_id, source in rows}


# ------------------------------------------------------------ what is found


async def test_a_group_that_matches_a_named_person_is_offered_to_them(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    group = await _group(world, _near(SAME, 3))
    await world.person("Somebody Else", plane=5)

    (found,) = await _refresh(world)
    assert (found.keep_id, found.other_id) == (stef, group)
    assert found.kind == merge_suggestions.UNNAMED_INTO_NAMED
    assert (found.agreeing, found.compared) == (3, 3)
    assert found.score > 0.8
    # Suggesting moved nothing.
    assert len(await _faces_of(world, group)) == 3


async def test_the_side_that_stays_is_the_named_one_or_the_larger(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    big = await _group(world, _near(0.0, 4, plane=1))
    small = await _group(world, _near(SAME, 2, plane=1))
    long_name = await world.person("Stef Grick", plane=2, confirmed=3)
    short_name = await _group(world, _near(SAME, 2, plane=2), name="Stef")

    found = {row.kind: row for row in await _refresh(world)}
    assert set(found) == {merge_suggestions.TWO_UNNAMED, merge_suggestions.TWO_NAMED}
    unnamed, named = found[merge_suggestions.TWO_UNNAMED], found[merge_suggestions.TWO_NAMED]
    assert (unnamed.keep_id, unnamed.other_id) == (big, small)
    assert (named.keep_id, named.other_id) == (long_name, short_name)


async def test_two_groups_in_one_picture_are_never_offered(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    twin = await _group(world, _near(SAME, 3))
    # One photograph with both of them in it.
    picture = await world.frame()
    await world.face(_vec(0.02), person=stef, source="confirmed", frame=picture)
    await world.face(_vec(SAME), person=twin, frame=picture)

    assert await _refresh(world) == []


async def test_one_lucky_face_does_not_propose_a_merge(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    await world.person("Stef Grick", plane=0, confirmed=3)
    # One face that is Stef exactly and two that are nobody: the group's
    # reference lands at 0.58 from Stef's, but only one face in three agrees.
    await _group(world, [_vec(0.0), _vec(0.0, plane=7), _vec(0.0, plane=8)])

    assert await _refresh(world) == []


async def test_groups_that_are_not_alike_are_not_offered(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    await world.person("Stef Grick", plane=0, confirmed=3)
    await _group(world, _near(1.2, 3))  # cos(1.2) = 0.36

    assert await _refresh(world) == []


# --------------------------------------------------------------- the answers


async def test_the_page_lists_pairs_with_both_sides(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    group = await _group(world, _near(SAME, 2))
    one = await _group(world, _near(0.0, 3, plane=1))
    two = await _group(world, _near(SAME, 2, plane=1))
    await _refresh(world)

    listed = (await client.get("/api/v1/people/merge-suggestions")).json()
    assert [(row["keep"]["id"], row["other"]["id"]) for row in listed] == [
        (str(stef), str(group)),
        (str(one), str(two)),
    ]
    first = listed[0]
    assert first["keep"]["name"] == "Stef Grick" and first["keep"]["named"] is True
    assert first["other"]["named"] is False and first["other"]["faces"] == 2
    assert first["keep"]["cover"] is not None and first["other"]["cover"] is not None
    assert first["agreeing"] == first["compared"]


async def test_not_the_same_is_remembered(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    await world.person("Stef Grick", plane=0, confirmed=3)
    brother = await _group(world, _near(ALIKE, 3))
    (found,) = await _refresh(world)

    said = await client.post(f"/api/v1/people/merge-suggestions/{found.id}/not-same")
    assert said.status_code == 200, said.text
    assert (await client.get("/api/v1/people/merge-suggestions")).json() == []
    assert await _refresh(world) == []
    assert len(await _faces_of(world, brother)) == 3


async def test_a_refusal_follows_a_group_into_a_merge(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    brother = await _group(world, _near(ALIKE, 2))
    (found,) = await _refresh(world)
    await client.post(f"/api/v1/people/merge-suggestions/{found.id}/not-same")

    # The brother gets a bigger group of his own, and the first is merged in.
    whole = await _group(world, _near(ALIKE + 0.05, 4))
    merged = await client.post(f"/api/v1/people/{whole}/merge/{brother}")
    assert merged.status_code == 200, merged.text

    # Stef and the brother's whole group are alike, and were refused.
    assert await _refresh(world) == []
    async with world.factory() as db:
        (pair,) = (await db.execute(select(PersonPairRefusal))).scalars().all()
        assert {pair.a_id, pair.b_id} == {stef, whole}


async def test_later_keeps_the_pair_and_shows_it_last(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    await _group(world, _near(SAME, 2))
    one = await _group(world, _near(0.0, 3, plane=1))
    await _group(world, _near(SAME, 2, plane=1))
    found = {row.keep_id: row for row in await _refresh(world)}

    later = await client.post(f"/api/v1/people/merge-suggestions/{found[stef].id}/later")
    assert later.status_code == 200, later.text
    # The next pass makes the list again; "later" is still later.
    await _refresh(world)
    listed = (await client.get("/api/v1/people/merge-suggestions")).json()
    assert [(row["keep"]["id"], row["later"]) for row in listed] == [
        (str(one), False),
        (str(stef), True),
    ]


async def test_merging_a_suggestion_folds_the_other_side_in(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    group = await _group(world, _near(SAME, 2))
    (found,) = await _refresh(world)

    merged = await client.post(f"/api/v1/people/merge-suggestions/{found.id}/merge")
    assert merged.status_code == 200, merged.text
    body = merged.json()
    assert body["faces_moved"] == 2 and body["person_id"] == str(stef)

    faces = await _faces_of(world, stef)
    # Still guesses: a merge confirms nothing.
    assert sorted(faces.values()) == ["confirmed"] * 3 + ["detected"] * 2
    async with world.factory() as db:
        assert await db.get(Person, group) is None
        assert await db.get(PersonMergeSuggestion, found.id) is None
    again = await client.post(f"/api/v1/people/merge-suggestions/{found.id}/merge")
    assert again.status_code == 404


# -------------------------------------------------------------------- undo


async def test_a_merge_can_be_taken_back(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    full = await world.person("Stef Grick", plane=0, confirmed=3)
    short = await _group(world, _near(SAME, 2), name="Stef")
    was = await _faces_of(world, short)
    # A face a sweep had offered to the one being folded in.
    offered = await world.face(
        _vec(SAME), suggested_person_id=short, suggested_similarity=0.5, suggestion_state="pending"
    )

    merged = await client.post(f"/api/v1/people/{full}/merge/{short}")
    assert merged.status_code == 200, merged.text
    merge_id = merged.json()["merge_id"]
    listed = (await client.get("/api/v1/people/merges", params={"person_id": str(full)})).json()
    assert [(row["id"], row["name"], row["faces"]) for row in listed] == [(merge_id, "Stef", 2)]

    undone = await client.post(f"/api/v1/people/merges/{merge_id}/undo")
    assert undone.status_code == 200, undone.text
    assert undone.json() == {"person_id": str(short), "faces_moved": 2, "faces_left": 0}

    assert await _faces_of(world, short) == was
    assert len(await _faces_of(world, full)) == 3
    async with world.factory() as db:
        back = await db.get(Person, short)
        assert back is not None
        assert (back.name, back.slug, back.face_count) == ("Stef", "stef", 2)
        assert back.prototype is not None
    assert (await world.get(offered)).suggested_person_id == short
    # Nothing left to undo, and it cannot be undone twice.
    assert (await client.get("/api/v1/people/merges", params={"person_id": str(full)})).json() == []
    assert (await client.post(f"/api/v1/people/merges/{merge_id}/undo")).status_code == 409
    # Taking it back says they are two people: the pair is not offered again.
    assert await _refresh(world) == []


async def test_what_was_decided_since_the_merge_stays_decided(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0, confirmed=3)
    other = await world.person("Somebody Else", plane=5)
    group = await _group(world, _near(SAME, 4))
    refused, moved, agreed, untouched = sorted(await _faces_of(world, group), key=str)

    merge_id = (await client.post(f"/api/v1/people/{stef}/merge/{group}")).json()["merge_id"]
    # Since the merge: one face refused, one given to somebody else, one confirmed.
    assert (
        await client.post(f"/api/v1/people/{stef}/reject", json={"face_ids": [str(refused)]})
    ).status_code == 200
    async with world.factory() as db:
        face = await db.get(Face, moved)
        assert face is not None
        face.person_id = other
        await db.commit()
    assert (
        await client.post(f"/api/v1/people/{stef}/confirm", json={"face_ids": [str(agreed)]})
    ).status_code == 200

    undone = await client.post(f"/api/v1/people/merges/{merge_id}/undo")
    assert undone.status_code == 200, undone.text
    assert undone.json() == {"person_id": str(group), "faces_moved": 2, "faces_left": 2}

    # Back as the guesses they were; the confirmation was for the merged person.
    assert await _faces_of(world, group) == {agreed: "detected", untouched: "detected"}
    assert (await world.get(refused)).person_id == stef
    assert (await world.get(refused)).source == "rejected"
    assert (await world.get(moved)).person_id == other


async def test_an_undo_does_not_bring_back_a_name_somebody_else_has(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    full = await world.person("Stef Grick", plane=0, confirmed=3)
    short = await _group(world, _near(SAME, 2), name="Stef")
    merge_id = (await client.post(f"/api/v1/people/{full}/merge/{short}")).json()["merge_id"]
    await _group(world, _near(0.0, 2, plane=3), name="Stef")

    undone = await client.post(f"/api/v1/people/merges/{merge_id}/undo")
    assert undone.status_code == 409
    assert "name" in undone.text
    assert len(await _faces_of(world, full)) == 5


async def test_forgetting_a_person_forgets_their_merges_too(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    full = await world.person("Stef Grick", plane=0, confirmed=3)
    short = await _group(world, _near(SAME, 2), name="Stef")
    await client.post(f"/api/v1/people/{full}/merge/{short}")

    assert (await client.delete(f"/api/v1/people/{full}")).status_code == 204
    async with world.factory() as db:
        assert (await db.execute(select(func.count()).select_from(PersonMerge))).scalar_one() == 0


# ----------------------------------------------------------------- the pass


async def test_a_pass_ends_by_saying_which_groups_may_be_one_person(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    one = await _group(world, _near(0.0, 3, plane=1))
    two = await _group(world, _near(SAME, 2, plane=1))

    run = await _run(env, trigger="overnight")
    assert run is not None and run.state == "done"
    assert run.after is not None and run.after["merge_suggestions"] == 1
    async with world.factory() as db:
        (found,) = (await db.execute(select(PersonMergeSuggestion))).scalars().all()
        assert (found.keep_id, found.other_id) == (one, two)
