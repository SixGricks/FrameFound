"""More than one look per person.

One reference per person is the mean of all their confirmed faces. A person
confirmed in two looks (a decade apart, a beard) gets a mean between the
two that is like neither, and faces of either look stop matching. With
looks on, a face is compared to the nearest look.

- **Off, nothing changes.** The setting starts off.
- **A face in one of two looks matches** with looks on, and not by the mean.
- **A refusal counts against every look.**
- **One odd photograph is not a look.**
"""

import uuid as uuidlib

from httpx import AsyncClient
from test_face_recheck import World, _run, _vec, env  # noqa: F401
from test_merge_suggestions import _group, _near

from framefound.ai import people as people_lib
from framefound.db.models import Person
from framefound.media.maps_store import load_face_config

# Two looks of one person: planes that share nothing.
THEN, NOW = 0, 1
# A new face 0.5 from the "then" look: cos(0.5) = 0.88 to that look, and
# 0.62 to the mean of both, which is under the mean's own bar.
NEW = 0.5


def _two_looks(each: int = 4) -> list[list[float]]:
    return _near(0.0, each, THEN) + _near(0.0, each, NOW)


# ------------------------------------------------------------ the grouping


def test_two_looks_are_found_each_with_its_own_reference() -> None:
    looks = people_lib.looks_for(_two_looks(), [])
    assert looks is not None and [look["faces"] for look in looks] == [4, 4]
    then = max(looks, key=lambda look: people_lib.similarity(look["reference"], _vec(0.0, THEN)))
    assert people_lib.similarity(then["reference"], _vec(0.0, THEN)) > 0.99
    assert people_lib.similarity(then["reference"], _vec(0.0, NOW)) < 0.01
    # The same faces give the same looks.
    assert people_lib.looks_for(_two_looks(), []) == looks


def test_one_look_is_no_looks_at_all() -> None:
    assert people_lib.looks_for(_near(0.0, 8, THEN), []) is None


def test_too_few_faces_are_not_split() -> None:
    assert people_lib.looks_for(_near(0.0, 2, THEN) + _near(0.0, 2, NOW), []) is None


def test_one_odd_photograph_is_not_a_look() -> None:
    faces = _near(0.0, 7, THEN) + [_vec(0.0, 9)]
    assert people_lib.looks_for(faces, []) is None
    # Nor are two, beside two real looks: they join the nearest.
    looks = people_lib.looks_for(_two_looks() + _near(0.0, 2, 9), [])
    assert looks is not None and len(looks) == 2
    assert sum(int(look["faces"]) for look in looks) == 10


def test_a_person_keeps_a_handful_of_looks_at_most() -> None:
    faces = [face for plane in range(7) for face in _near(0.0, 3, plane)]
    looks = people_lib.looks_for(faces, [])
    assert looks is not None and len(looks) == people_lib.MAX_LOOKS
    assert sum(int(look["faces"]) for look in looks) == len(faces)


def test_a_refusal_counts_against_every_look() -> None:
    free = people_lib.looks_for(_two_looks(), [])
    told = people_lib.looks_for(_two_looks(), [_vec(0.3, THEN)])
    assert free is not None and told is not None
    # The refused face is nothing like the "now" look, and still moves its
    # bar: it sits in the gap between that face and the look's own.
    now_free = max(free, key=lambda look: people_lib.similarity(look["reference"], _vec(0.0, NOW)))
    now_told = max(told, key=lambda look: people_lib.similarity(look["reference"], _vec(0.0, NOW)))
    assert now_told["threshold"] != now_free["threshold"]


def test_off_or_without_looks_the_one_mean_is_what_is_compared() -> None:
    looks = people_lib.looks_for(_two_looks(), [])
    mean = people_lib.prototype_for(_two_looks())
    assert people_lib.references(mean, 0.6, looks, use_looks=False) == [(mean, 0.6)]
    assert people_lib.references(mean, 0.6, None, use_looks=True) == [(mean, 0.6)]
    assert len(people_lib.references(mean, 0.6, looks, use_looks=True)) == 2
    assert people_lib.nearest_look([], _vec(0.0)) == (0.0, people_lib.DEFAULT_THRESHOLD)


# ------------------------------------------------------------- in the pass


async def _looks_on(client: AsyncClient, on: bool = True) -> dict:
    resp = await client.put("/api/v1/people/settings/current", json={"looks_per_person": on})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _learned(world: World, person: uuidlib.UUID, client: AsyncClient) -> None:
    """Have the server learn the person, as any confirmation does."""
    faces = [str(await world.face(_vec(0.005, look), person=person)) for look in (THEN, NOW)]
    resp = await client.post(f"/api/v1/people/{person}/confirm", json={"face_ids": faces})
    assert resp.status_code == 200, resp.text


async def test_the_setting_starts_off_and_a_pass_is_as_before(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _group(world, _two_looks(), name="Brian Ley")
    await _learned(world, brian, client)
    new = await world.face(_vec(NEW, THEN))

    async with env["factory"]() as db:
        assert (await load_face_config(db)).looks_per_person is False
        person = await db.get(Person, brian)
        # Worked out all the same, ready for the setting.
        assert person is not None and person.looks is not None and len(person.looks) == 2
        assert [look["faces"] for look in person.looks] == [5, 5]
    run = await _run(env, trigger="overnight")
    assert run is not None and run.report is not None and run.report["looks"] is False
    # By the mean of both looks, a face of one of them is nobody.
    face = await world.get(new)
    assert face.person_id is None and face.suggested_person_id is None


async def test_with_looks_on_a_face_in_one_look_joins(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    # Not learned since looks were added: turning the setting on learns them.
    brian = await _group(world, _two_looks(), name="Brian Ley")
    new = await world.face(_vec(NEW, THEN))
    stranger = await world.face(_vec(0.0, 30))

    settings = await _looks_on(client)
    assert settings["looks_per_person"] is True and settings["people_with_looks"] == 1

    run = await _run(env, trigger="overnight")
    assert run is not None and run.report is not None
    assert run.report["looks"] is True and run.report["joins"] == 1
    face = await world.get(new)
    assert face.person_id == brian and face.source == "detected"
    assert face.similarity is not None and face.similarity > 0.85
    assert (await world.get(stranger)).person_id != brian


async def test_find_more_and_the_guess_on_a_photograph_use_looks_too(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _group(world, _two_looks(), name="Brian Ley")
    await _learned(world, brian, client)
    picture = await world.frame()
    new = await world.face(_vec(NEW, THEN), frame=picture)

    found = await client.post(f"/api/v1/people/{brian}/discover")
    assert found.status_code == 200 and found.json()["found"] == 0

    await _looks_on(client)
    found = await client.post(f"/api/v1/people/{brian}/discover")
    assert found.status_code == 200 and found.json()["found"] == 1
    assert (await world.get(new)).suggested_person_id == brian

    seen = await client.get(f"/api/v1/people/faces/in-asset/{picture[0]}")
    assert seen.status_code == 200, seen.text
    (guess,) = seen.json()["faces"][0]["guesses"][:1]
    assert guess["name"] == "Brian Ley" and guess["confident"] is True


async def test_turning_looks_off_goes_back_to_the_mean(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _group(world, _two_looks(), name="Brian Ley")
    await _learned(world, brian, client)
    new = await world.face(_vec(NEW, THEN))
    await _looks_on(client)
    await _looks_on(client, on=False)

    run = await _run(env, trigger="overnight")
    assert run is not None and run.report is not None and run.report["looks"] is False
    assert (await world.get(new)).person_id is None


async def test_the_card_can_compare_a_pass_made_each_way(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _group(world, _two_looks(), name="Brian Ley")
    await _learned(world, brian, client)
    # A face the mean still reaches, so the pass made without looks has a guess.
    await world.face(_vec(0.0, THEN))
    await _run(env, trigger="overnight")
    await _looks_on(client)
    await world.face(_vec(NEW, NOW))
    await _run(env, trigger="overnight")

    card = (await client.get("/api/v1/people/recheck/current")).json()
    assert card["looks_per_person"] is True and card["people_with_looks"] == 1
    assert card["last_pass"]["looks"] is True and card["last_pass"]["made"] == 1
    assert card["last_pass_other"]["looks"] is False and card["last_pass_other"]["made"] == 1
