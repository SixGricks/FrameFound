"""Taking back what grouping got wrong (2026-12-19).

What the operator asked for, each as a property:

- **One person, once a picture.** Two faces of one frame are never left
  with one person or one group.
- **A mixed group is taken apart**, and what leaves does not go back.
- **Dates count.** Nobody is in a picture from before they were born, and
  a child is compared to how they looked around the picture's date.
- **An unnamed group has a base face**, and "no" takes a face out of the
  group and groups it by who it is.
"""

import uuid as uuidlib
from datetime import UTC, datetime
from typing import Any

import numpy as np
import test_face_recheck as recheck_tests
from sqlalchemy import select, update
from test_face_recheck import CLOSE, World, _vec

from framefound.ai import face_groups, face_recheck
from framefound.ai import people as people_lib
from framefound.db.models import Asset, Face, Person

# The same small catalogue the re-check's own tests build.
env = recheck_tests.env


def _matrix(*vectors: list[float]) -> Any:
    return np.asarray(vectors, dtype="float32")


async def _taken(world: World, face_id: uuidlib.UUID, when: datetime) -> None:
    async with world.factory() as db:
        face = await db.get(Face, face_id)
        assert face is not None
        await db.execute(update(Asset).where(Asset.id == face.asset_id).values(captured_at=when))
        await db.commit()


async def _people(world: World) -> list[Person]:
    async with world.factory() as db:
        return list((await db.execute(select(Person))).scalars().all())


# ------------------------------------------------------------------ split


def test_a_group_of_one_person_is_left_whole() -> None:
    parts, alone = face_groups.split(_matrix(_vec(0.0), _vec(0.1), _vec(0.2), _vec(0.3)))
    assert parts == [[0, 1, 2, 3]]
    assert alone == []


def test_three_people_in_one_group_come_apart_largest_first() -> None:
    faces = [_vec(0.0, 1), _vec(0.0, 2), _vec(0.05, 1), _vec(0.05, 2), _vec(0.1, 1), _vec(0.0, 3)]
    parts, alone = face_groups.split(_matrix(*faces))
    assert parts == [[0, 2, 4], [1, 3]]
    assert alone == [5], "one face of a third person goes with nobody"


def test_two_looks_of_one_person_stay_together() -> None:
    # 0.9 apart is cos 0.62 between the two looks: unlike enough for one
    # face to start a part, alike enough for the parts to be one person.
    faces = [_vec(0.0), _vec(0.02), _vec(1.2), _vec(1.22), _vec(0.6)]
    parts, alone = face_groups.split(_matrix(*faces))
    assert parts == [[0, 1, 2, 3, 4]]
    assert alone == []


# ------------------------------------------------------------- the pass


async def test_a_pass_takes_a_mixed_group_apart_and_nothing_goes_back(env: dict) -> None:
    world: World = env["world"]
    group = await world.person("", plane=1, confirmed=3)
    others = [await world.face(_vec(0.01 * i, 2), person=group) for i in range(2)]
    stray = await world.face(_vec(0.0, 3), person=group)

    found = await world.pass_()

    assert (found.groups_split, found.split_off) == (1, 3)
    moved = [await world.get(face_id) for face_id in others]
    assert moved[0].person_id == moved[1].person_id not in (None, group)
    assert (await world.get(stray)).person_id is None

    again = await world.pass_()
    assert again.changes == 0, "a second pass finds nothing left to do"


async def test_one_group_never_keeps_two_faces_of_one_frame(env: dict) -> None:
    world: World = env["world"]
    group = await world.person("", plane=1, confirmed=3)
    frame = await world.frame()
    better = await world.face(_vec(0.02, 1), person=group, frame=frame)
    worse = await world.face(_vec(0.6, 1), person=group, frame=frame)

    found = await world.pass_()

    assert found.doubles == 1
    assert (await world.get(better)).person_id == group
    assert (await world.get(worse)).person_id is None, "let go, and not back into the group"


async def test_a_named_persons_second_guess_in_a_frame_is_let_go(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    frame = await world.frame()
    better = await world.face(_vec(0.05), person=stef, frame=frame, similarity=0.99)
    worse = await world.face(_vec(0.3), person=stef, frame=frame, similarity=0.95)

    found = await world.pass_()

    assert found.doubles == 1
    assert (await world.get(better)).person_id == stef
    face = await world.get(worse)
    assert face.person_id is None
    assert face.suggested_person_id is None, "nor offered to them again from that frame"


async def test_a_confirmed_double_becomes_a_suggestion_only_by_hand(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    frame = await world.frame()
    kept = await world.face(
        _vec(0.0), person=stef, frame=frame, source="confirmed", similarity=0.99
    )
    second = await world.face(
        _vec(0.2), person=stef, frame=frame, source="confirmed", similarity=0.9
    )
    mirror_frame = await world.frame()
    await world.face(
        _vec(0.0), person=stef, frame=mirror_frame, source="confirmed", similarity=0.99
    )
    mirror = await world.face(
        _vec(0.2), person=stef, frame=mirror_frame, source="confirmed", twin_ok=True
    )

    async with world.factory() as db:
        found = await face_recheck.plan(db, world.data_dir)
        await face_recheck.apply(db, found, None, set_small_aside=False)
    assert [face_id for face_id, _, _ in found.untwins] == [second]
    assert (await world.get(second)).person_id == stef, "an automatic pass leaves it"

    async with world.factory() as db:
        await face_recheck.apply(db, found, None, set_small_aside=False, untwin_confirmed=True)
    face = await world.get(second)
    assert (face.person_id, face.source) == (None, "detected")
    assert (face.suggested_person_id, face.suggestion_state) == (stef, "pending")
    assert (await world.get(kept)).person_id == stef
    assert (await world.get(mirror)).person_id == stef, "the operator said it is them too"


# ----------------------------------------------------------------- dates


async def test_nobody_is_in_a_picture_from_before_they_were_born(env: dict) -> None:
    world: World = env["world"]
    client = env["client"]
    son = await world.person("Son", plane=0)
    assert (
        await client.put(f"/api/v1/people/{son}/born", json={"born_on": "2020-03-01"})
    ).status_code == 200

    old_guess = await world.face(_vec(0.05), person=son, similarity=0.99)
    await _taken(world, old_guess, datetime(2015, 6, 1, tzinfo=UTC))
    old_loose = await world.face(_vec(0.06))
    await _taken(world, old_loose, datetime(2016, 6, 1, tzinfo=UTC))
    new_loose = await world.face(_vec(0.07))
    await _taken(world, new_loose, datetime(2022, 6, 1, tzinfo=UTC))
    undated = await world.face(_vec(0.08))

    found = await world.pass_()

    assert found.not_born == 1
    # Somebody, but not the son: the two are alike, so they are a group.
    guess, loose = await world.get(old_guess), await world.get(old_loose)
    assert guess.person_id == loose.person_id not in (None, son)
    assert (guess.suggested_person_id, loose.suggested_person_id) == (None, None)
    assert (await world.get(undated)).person_id == son, "no date says nothing"
    # Two years old, and nothing confirmed at that age: offered, not joined.
    young = await world.get(new_loose)
    assert young.person_id != son
    assert young.suggested_person_id == son


async def test_a_child_is_compared_to_how_they_looked_that_year(env: dict) -> None:
    """The nephew at seven looks like the son at seven. In a picture from
    the year the son was one, that is not the son."""
    world: World = env["world"]
    client = env["client"]
    son = await world.person("Son", plane=0, confirmed=0)
    for i in range(3):
        baby = await world.face(_vec(0.01 * i), person=son, source="confirmed")
        await _taken(world, baby, datetime(2019, 6, 1 + i, tzinfo=UTC))
        boy = await world.face(_vec(1.2 + 0.01 * i), person=son, source="confirmed")
        await _taken(world, boy, datetime(2025, 6, 1 + i, tzinfo=UTC))

    nephew = await world.face(_vec(1.2))
    await _taken(world, nephew, datetime(2019, 8, 1, tzinfo=UTC))
    son_at_seven = await world.face(_vec(1.19))
    await _taken(world, son_at_seven, datetime(2025, 8, 1, tzinfo=UTC))

    # Without a birthday the one mean sits between the two ages, and the
    # nephew clears it.
    assert (
        await client.post(f"/api/v1/people/{son}/confirm", json={"face_ids": [str(baby)]})
    ).status_code == 200
    plain = await world.plan()
    assert nephew in {face_id for face_id, _, _ in plain.joins}

    assert (
        await client.put(f"/api/v1/people/{son}/born", json={"born_on": "2018-05-01"})
    ).status_code == 200
    await world.pass_()

    placed = await world.get(nephew)
    assert (placed.person_id, placed.suggested_person_id) == (None, None)
    assert (await world.get(son_at_seven)).person_id == son


def test_ages_and_eras() -> None:
    from datetime import date

    born = date(2018, 5, 1)
    assert people_lib.age_at(born, None) is None
    assert people_lib.not_born(people_lib.age_at(born, datetime(2017, 1, 1, tzinfo=UTC)))
    assert not people_lib.not_born(people_lib.age_at(born, datetime(2018, 4, 30, 20, tzinfo=UTC)))
    dated = [(_vec(0.0), datetime(2019, 6, d, tzinfo=UTC)) for d in (1, 2, 3)]
    eras = people_lib.eras_for(born, dated)
    assert eras is not None
    assert [era["age"] for era in eras] == [0, 1, 2], "the year, and one either side"
    refs = [(_vec(0.6), 0.42)]
    assert people_lib.compare(refs, _vec(1.2), born, eras, datetime(2019, 8, 1, tzinfo=UTC)) == (
        people_lib.similarity(_vec(0.0), _vec(1.2)),
        0.42,
        True,
    )
    score, _bar, sure = people_lib.compare(
        refs, _vec(1.2), born, eras, datetime(2025, 8, 1, tzinfo=UTC)
    )
    assert not sure and score > 0.8, "seven, with nothing confirmed at seven: offered only"
    assert people_lib.compare(refs, _vec(1.2), born, eras, datetime(2010, 1, 1, tzinfo=UTC))[0] < 0


# ------------------------------------------------------- the group's page


async def test_an_unnamed_group_is_ranked_against_its_base_face(env: dict) -> None:
    world: World = env["world"]
    client = env["client"]
    group = await world.person("", plane=1, confirmed=3)
    other = await world.face(_vec(0.0, 2), person=group)

    body = (await client.get(f"/api/v1/people/{group}")).json()
    assert body["base"] is not None
    assert body["faces"][0]["face_id"] == body["base"]["face_id"]
    assert body["faces"][0]["similarity"] == 1.0
    assert body["faces"][-1]["face_id"] == str(other), "the other person is last"
    assert body["faces"][-1]["similarity"] == 0.0

    # Compared to the other person's face, the page turns over.
    assert (
        await client.put(f"/api/v1/people/{group}/base", json={"face_id": str(other)})
    ).status_code == 200
    body = (await client.get(f"/api/v1/people/{group}")).json()
    assert body["base"]["face_id"] == body["faces"][0]["face_id"] == str(other)


async def test_no_in_an_unnamed_group_takes_the_face_out_for_good(env: dict) -> None:
    world: World = env["world"]
    client = env["client"]
    group = await world.person("", plane=1, confirmed=3)
    others = [await world.face(_vec(0.01 * i, 2), person=group) for i in range(2)]
    stray = await world.face(_vec(0.3, 1), person=group)

    answer = await client.post(
        f"/api/v1/people/{group}/reject",
        json={"face_ids": [str(face_id) for face_id in [*others, stray]]},
    )
    assert answer.json() == {"rejected": 3, "new_groups": 1, "alone": 1}
    moved = [await world.get(face_id) for face_id in others]
    assert moved[0].person_id == moved[1].person_id not in (None, group)

    # The stray is like the group (cos 0.3 = 0.96) and was still refused:
    # no pass puts it back.
    await world.pass_()
    assert (await world.get(stray)).person_id is None


async def test_split_keeps_the_base_faces_person_and_makes_groups_of_the_rest(
    env: dict,
) -> None:
    world: World = env["world"]
    client = env["client"]
    group = await world.person("", plane=1, confirmed=2)
    others = [await world.face(_vec(0.01 * i, 2), person=group) for i in range(3)]
    # The operator picked a face of the smaller party as the base.
    async with world.factory() as db:
        kept = (
            (await db.execute(select(Face.id).where(Face.person_id == group).order_by(Face.id)))
            .scalars()
            .all()
        )
    base = next(face_id for face_id in kept if face_id not in others)
    await client.put(f"/api/v1/people/{group}/base", json={"face_id": str(base)})

    answer = await client.post(f"/api/v1/people/{group}/split")

    assert answer.json() == {"people": 2, "moved": 3, "new_groups": 1, "alone": 0}
    assert (await world.get(base)).person_id == group
    assert len(await _people(world)) == 2
    named = await world.person("Stef Grick", plane=0)
    assert (await client.post(f"/api/v1/people/{named}/split")).status_code == 400


async def test_find_more_leaves_out_frames_they_are_in_and_years_before_them(
    env: dict,
) -> None:
    world: World = env["world"]
    client = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    frame = await world.frame()
    await world.face(_vec(0.0), person=stef, frame=frame, source="confirmed")
    beside = await world.face(_vec(CLOSE), frame=frame)
    early = await world.face(_vec(CLOSE))
    await _taken(world, early, datetime(1990, 1, 1, tzinfo=UTC))
    fine = await world.face(_vec(CLOSE))
    await client.put(f"/api/v1/people/{stef}/born", json={"born_on": "1995-01-01"})

    found = (await client.post(f"/api/v1/people/{stef}/discover")).json()

    assert found["found"] == 1
    assert (await world.get(fine)).suggested_person_id == stef
    assert (await world.get(beside)).suggested_person_id is None
    assert (await world.get(early)).suggested_person_id is None


async def test_a_confirmed_base_stays_the_base(env: dict) -> None:
    world: World = env["world"]
    client = env["client"]
    group = await world.person("", plane=1, confirmed=3)
    other = await world.face(_vec(0.0, 2), person=group)
    await client.put(f"/api/v1/people/{group}/base", json={"face_id": str(other)})
    await client.post(f"/api/v1/people/{group}/confirm", json={"face_ids": [str(other)]})

    body = (await client.get(f"/api/v1/people/{group}")).json()

    assert body["base"]["face_id"] == str(other)
    assert all(face["similarity"] == 0.0 for face in body["faces"] if face["source"] == "detected")


async def test_a_birthday_takes_away_suggestions_from_before_it(env: dict) -> None:
    world: World = env["world"]
    client = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    early = await world.face(
        _vec(CLOSE), suggested_person_id=stef, suggested_similarity=0.9, suggestion_state="pending"
    )
    await _taken(world, early, datetime(1990, 1, 1, tzinfo=UTC))
    later = await world.face(
        _vec(CLOSE), suggested_person_id=stef, suggested_similarity=0.9, suggestion_state="pending"
    )
    await _taken(world, later, datetime(2000, 1, 1, tzinfo=UTC))

    await client.put(f"/api/v1/people/{stef}/born", json={"born_on": "1995-01-01"})

    assert (await world.get(early)).suggested_person_id is None
    assert (await world.get(later)).suggested_person_id == stef


# -------------------------------------------------- ages read from faces


def test_a_birth_year_is_worked_out_from_how_old_the_faces_look() -> None:
    aged = [(1.0 + i, datetime(2019 + i, 6, 1, tzinfo=UTC)) for i in range(5)]
    born = people_lib.born_from([*aged, (None, datetime(2020, 1, 1, tzinfo=UTC)), (-1.0, None)])
    assert born is not None and born.year == 2018
    assert people_lib.born_from(aged[:4]) is None, "too few to say"


def test_the_age_a_face_looks_must_fit_the_age_they_were() -> None:
    assert people_lib.looks_verdict(None, 1.0) == "fits"
    assert people_lib.looks_verdict(2.0, 1.0) == "fits"
    assert people_lib.looks_verdict(8.0, 1.0) == "doubt"
    assert people_lib.looks_verdict(14.0, 1.0) == "never"
    assert people_lib.looks_verdict(3.0, 30.0) == "never"
    assert people_lib.looks_verdict(45.0, 30.0) == "fits", "between adults it is not asked"


async def test_a_boy_who_looks_much_older_is_not_the_toddler(env: dict) -> None:
    """Nobody typed a birthday. The son's confirmed faces look one to five
    from late 2018 on, so he was born about 2018; a face that looks twelve
    in a 2019 picture is not him, however alike the vectors are."""
    world: World = env["world"]
    client = env["client"]
    son = await world.person("Son", plane=0, confirmed=0)
    for i in range(5):
        face = await world.face(_vec(0.01 * i), person=son, source="confirmed", age=0.5 + i)
        await _taken(world, face, datetime(2018 + i, 12, 1, tzinfo=UTC))
    await client.post(f"/api/v1/people/{son}/confirm", json={"face_ids": [str(face)]})
    async with world.factory() as db:
        person = await db.get(Person, son)
        assert person is not None and person.born_on is None
        assert person.born_estimate is not None and person.born_estimate.year == 2018

    nephew = await world.face(_vec(0.02), age=12.0)
    await _taken(world, nephew, datetime(2019, 8, 1, tzinfo=UTC))
    himself = await world.face(_vec(0.03), age=2.0)
    await _taken(world, himself, datetime(2019, 8, 2, tzinfo=UTC))
    earlier = await world.face(_vec(0.04), age=3.0)
    await _taken(world, earlier, datetime(2012, 8, 2, tzinfo=UTC))

    await world.pass_()

    assert (await world.get(himself)).person_id == son
    for other in (nephew, earlier):
        placed = await world.get(other)
        assert placed.person_id != son
        assert placed.suggested_person_id is None


async def test_an_earlier_guess_that_looks_too_old_goes_back_to_a_question(env: dict) -> None:
    """A guess made before ages were read: joined to the son, in a 2019
    picture, looking eight. Today it would only be offered, so the pass
    takes it back and asks."""
    world: World = env["world"]
    client = env["client"]
    son = await world.person("Son", plane=0, confirmed=0)
    for i in range(5):
        face = await world.face(_vec(0.01 * i), person=son, source="confirmed", age=0.5 + i)
        await _taken(world, face, datetime(2018 + i, 12, 1, tzinfo=UTC))
    await client.post(f"/api/v1/people/{son}/confirm", json={"face_ids": [str(face)]})

    cousin = await world.face(_vec(0.02), person=son, age=8.0)
    await _taken(world, cousin, datetime(2019, 8, 1, tzinfo=UTC))
    himself = await world.face(_vec(0.03), person=son, age=2.0)
    await _taken(world, himself, datetime(2019, 8, 2, tzinfo=UTC))

    await world.pass_()

    assert (await world.get(himself)).person_id == son
    asked = await world.get(cousin)
    assert asked.person_id is None
    assert asked.suggested_person_id == son
    assert asked.suggestion_state == "pending"


async def test_faces_found_before_ages_were_read_get_one(env: dict) -> None:
    world: World = env["world"]
    seen = await world.face(_vec(0.0))
    gone = await world.face(_vec(0.1), pixels=0)

    def reader(path: Any, boxes: list[tuple[float, float, float, float]]) -> list[float | None]:
        if not path.is_file():
            raise FileNotFoundError(path)
        return [7.0 for _ in boxes]

    read = await face_recheck.fill_ages(world.factory, world.data_dir, reader=reader)

    assert read == 2
    assert (await world.get(seen)).age == 7.0
    assert (await world.get(gone)).age == -1.0, "marked, so it is not tried for ever"
    assert await face_recheck.fill_ages(world.factory, world.data_dir, reader=reader) == 0
