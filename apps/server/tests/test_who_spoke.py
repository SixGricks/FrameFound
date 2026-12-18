"""Who is talking: a name is offered only when one named person is alone
on screen, and goes on a line only when somebody says yes.

- **Alone on screen:** an offer. Two people, or an unnamed face beside the
  named one, or nobody near the line: none.
- **Yes, no, and taking it back** are kept on the line; a refused line is
  not offered again.
- **Yes to all** answers only the lines still on offer.
- **A merge moves the names, an undo moves them back, and forgetting a
  person takes their name off every line.**
"""

import uuid as uuidlib
from datetime import UTC, datetime

from httpx import AsyncClient
from test_face_recheck import World, _vec, env  # noqa: F401

from framefound.db.models import Asset, Frame, Library, Person, Transcript, TranscriptSegment
from framefound.media import who_spoke
from framefound.media.who_spoke import _Shot, offer_for

A, B = uuidlib.uuid4(), uuidlib.uuid4()


def shot(ts_ms: int, *named: uuidlib.UUID, others: int = 0) -> _Shot:
    return _Shot(ts_ms, frozenset(named), others)


# ------------------------------------------------------------- the rule


def test_one_named_person_alone_on_screen_is_offered() -> None:
    assert offer_for([shot(5_000, A), shot(7_000, A)], 4_000, 8_000) == A


def test_two_people_on_screen_is_no_offer() -> None:
    assert offer_for([shot(5_000, A, B)], 4_000, 8_000) is None


def test_an_unnamed_face_beside_them_is_no_offer() -> None:
    assert offer_for([shot(5_000, A, others=1)], 4_000, 8_000) is None


def test_a_change_of_person_during_the_line_is_no_offer() -> None:
    assert offer_for([shot(5_000, A), shot(7_000, B)], 4_000, 8_000) is None


def test_a_line_with_no_frame_inside_goes_by_the_one_before_and_the_one_after() -> None:
    assert offer_for([shot(1_000, A), shot(11_000, A)], 4_000, 8_000) == A
    assert offer_for([shot(1_000, A), shot(11_000, A, B)], 4_000, 8_000) is None
    assert offer_for([shot(1_000, A), shot(11_000, B)], 4_000, 8_000) is None
    # The last words of a clip have only a frame before them.
    assert offer_for([shot(1_000, A)], 4_000, 8_000) == A
    assert offer_for([], 4_000, 8_000) is None


def test_a_frame_too_far_away_says_nothing() -> None:
    assert offer_for([shot(1_000, A)], 60_000, 62_000) is None
    assert offer_for([shot(1_000, A), shot(120_000, A)], 20_000, 22_000) is None


def test_a_frame_with_nobody_in_it_is_no_offer() -> None:
    # The picture cut away to the course while the voice carried on.
    assert offer_for([shot(5_000, A), shot(6_000)], 4_000, 8_000) is None
    assert offer_for([shot(1_000, A), shot(11_000)], 4_000, 8_000) is None


def test_a_frame_just_outside_the_line_still_counts() -> None:
    # B walks in a second after the line ends: too close to call.
    assert offer_for([shot(5_000, A), shot(9_000, B)], 4_000, 8_000) is None


# ----------------------------------------------------------- on a clip


async def _clip(
    world: World,
    lines: list[tuple[int, int]],
    frames: dict[int, list[uuidlib.UUID | None]],
) -> tuple[uuidlib.UUID, list[uuidlib.UUID]]:
    """A clip with these lines (start, end) and, at each frame time, a face
    for each entry: a person's id, or None for a face nobody has grouped.
    A frame with an empty list has nobody in it."""
    world.counter += 1
    n = world.counter
    async with world.factory() as db:
        if world.library_id is None:
            library = Library(name="L", root_path=str(world.data_dir))
            db.add(library)
            await db.flush()
            world.library_id = library.id
        asset = Asset(
            library_id=world.library_id,
            relative_path=f"c{n}.mp4",
            filename=f"c{n}.mp4",
            extension="mp4",
            media_type="video",
            size_bytes=1000,
            mtime=datetime(2026, 1, 1, tzinfo=UTC),
            availability="online",
        )
        db.add(asset)
        await db.flush()
        transcript = Transcript(
            asset_id=asset.id, language="en", model_name="fake", segment_count=len(lines)
        )
        db.add(transcript)
        await db.flush()
        segments = [
            TranscriptSegment(transcript_id=transcript.id, start_ms=s, end_ms=e, text=f"line {i}")
            for i, (s, e) in enumerate(lines)
        ]
        db.add_all(segments)
        made: dict[int, uuidlib.UUID] = {}
        for ts_ms in frames:
            frame = Frame(asset_id=asset.id, ts_ms=ts_ms, relative_path=f"frames/c{n}-{ts_ms}.jpeg")
            db.add(frame)
            await db.flush()
            made[ts_ms] = frame.id
        await db.commit()
        asset_id, segment_ids = asset.id, [s.id for s in segments]
    for ts_ms, faces in frames.items():
        for person in faces:
            await world.face(
                _vec(0.0, 0),
                person=person,
                source="confirmed" if person else "detected",
                frame=(asset_id, made[ts_ms]),
            )
    return asset_id, segment_ids


async def _named(world: World, name: str) -> uuidlib.UUID:
    async with world.factory() as db:
        person = Person(name=name, slug=name.lower().replace(" ", "-"))
        db.add(person)
        await db.commit()
        return person.id


def _states(body: dict) -> list[tuple[str, str | None]]:
    return [(line["state"], line["name"]) for line in body["lines"]]


async def test_a_clip_offers_a_name_where_one_person_is_alone(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian, corey = await _named(world, "Brian Ley"), await _named(world, "Corey")
    asset, _ = await _clip(
        world,
        [
            (0, 4_000),
            (10_000, 14_000),
            (20_000, 24_000),
            (30_000, 34_000),
            (42_000, 44_000),
            (50_000, 54_000),
            (90_000, 94_000),
        ],
        {
            2_000: [brian],
            12_000: [brian, corey],
            22_000: [brian, None],
            32_000: [],
            40_000: [brian],
            46_000: [brian],
        },
    )

    body = (await client.get(f"/api/v1/assets/{asset}/transcript/speakers")).json()

    assert _states(body) == [
        ("offered", "Brian Ley"),  # alone in the frame inside the line
        ("none", None),  # two named people
        ("none", None),  # an unnamed face beside them
        ("none", None),  # nobody in the picture
        ("offered", "Brian Ley"),  # no frame inside; alone before and after
        ("offered", "Brian Ley"),  # the last frame, four seconds before
        ("none", None),  # the nearest frame is too far away
    ]
    assert (body["confirmed"], body["offered"]) == (0, 3)
    assert [p["name"] for p in body["people"]] == ["Brian Ley", "Corey"]


async def test_reading_stores_nothing(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _named(world, "Brian Ley")
    asset, segments = await _clip(world, [(0, 4_000)], {2_000: [brian]})

    await client.get(f"/api/v1/assets/{asset}/transcript/speakers")

    async with world.factory() as db:
        line = await db.get(TranscriptSegment, segments[0])
        assert line is not None
        assert (line.speaker_person_id, line.speaker_state) == (None, None)


async def test_yes_no_and_taking_it_back(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian, corey = await _named(world, "Brian Ley"), await _named(world, "Corey")
    asset, segments = await _clip(
        world, [(0, 4_000), (10_000, 14_000)], {2_000: [brian], 12_000: [brian]}
    )
    url = f"/api/v1/assets/{asset}/transcript/segments"

    # Somebody else was talking over the first line; the offer was wrong.
    said = await client.put(f"{url}/{segments[0]}/speaker", json={"person_id": str(corey)})
    assert said.status_code == 200, said.text
    no = await client.put(f"{url}/{segments[1]}/speaker", json={"refused": True})
    assert _states(no.json()) == [("confirmed", "Corey"), ("refused", None)]

    # A refused line is not offered again until the answer is taken off.
    again = (await client.get(f"/api/v1/assets/{asset}/transcript/speakers")).json()
    assert again["lines"][1]["state"] == "refused"
    back = await client.put(f"{url}/{segments[1]}/speaker", json={})
    assert _states(back.json())[1] == ("offered", "Brian Ley")


async def test_a_person_without_a_name_cannot_be_said(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    group = await _named(world, "")
    asset, segments = await _clip(world, [(0, 4_000)], {})

    said = await client.put(
        f"/api/v1/assets/{asset}/transcript/segments/{segments[0]}/speaker",
        json={"person_id": str(group)},
    )

    assert said.status_code == 422
    assert "no name" in said.text


async def test_a_line_from_another_clip_is_refused(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _named(world, "Brian Ley")
    asset, _ = await _clip(world, [(0, 4_000)], {})
    _, others = await _clip(world, [(0, 4_000)], {})

    said = await client.put(
        f"/api/v1/assets/{asset}/transcript/segments/{others[0]}/speaker",
        json={"person_id": str(brian)},
    )

    assert said.status_code == 422


async def test_yes_to_all_answers_only_the_lines_on_offer(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian, corey = await _named(world, "Brian Ley"), await _named(world, "Corey")
    asset, segments = await _clip(
        world,
        [(0, 4_000), (10_000, 14_000), (20_000, 24_000), (30_000, 34_000)],
        {2_000: [brian], 12_000: [brian], 22_000: [brian], 32_000: [corey]},
    )
    url = f"/api/v1/assets/{asset}/transcript"
    await client.put(f"{url}/segments/{segments[1]}/speaker", json={"refused": True})

    done = await client.post(f"{url}/speakers/accept", json={"person_id": str(brian)})

    assert done.status_code == 200, done.text
    assert done.json()["accepted"] == 2
    assert _states(done.json()) == [
        ("confirmed", "Brian Ley"),
        ("refused", None),
        ("confirmed", "Brian Ley"),
        ("offered", "Corey"),
    ]


async def test_a_rename_is_followed(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    brian = await _named(world, "Brian")
    asset_id, segments = await _clip(world, [(0, 4_000)], {})
    async with world.factory() as db:
        asset = await db.get(Asset, asset_id)
        assert asset is not None
        await who_spoke.say(db, asset, segments[0], brian)
        person = await db.get(Person, brian)
        assert person is not None
        person.name = "Brian Ley"
        await db.commit()
        reading = await who_spoke.read(db, asset)
    assert reading.lines[0].name == "Brian Ley"


async def test_a_merge_moves_the_names_and_an_undo_moves_them_back(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    whole = await world.person("Brian Ley", plane=0, confirmed=3)
    other = await world.person("Brian L", plane=0, confirmed=3)
    asset, segments = await _clip(world, [(0, 4_000), (10_000, 14_000)], {})
    url = f"/api/v1/assets/{asset}/transcript"
    await client.put(f"{url}/segments/{segments[0]}/speaker", json={"person_id": str(other)})
    await client.put(f"{url}/segments/{segments[1]}/speaker", json={"person_id": str(other)})

    merged = await client.post(f"/api/v1/people/{whole}/merge/{other}")
    assert merged.status_code == 200, merged.text
    after = (await client.get(f"{url}/speakers")).json()
    assert _states(after) == [("confirmed", "Brian Ley"), ("confirmed", "Brian Ley")]

    # Changed since the merge: that answer stands through an undo.
    await client.put(f"{url}/segments/{segments[1]}/speaker", json={"refused": True})
    undone = await client.post(f"/api/v1/people/merges/{merged.json()['merge_id']}/undo")
    assert undone.status_code == 200, undone.text
    back = (await client.get(f"{url}/speakers")).json()
    assert _states(back) == [("confirmed", "Brian L"), ("refused", None)]


async def test_forgetting_a_person_takes_their_name_off_every_line(env: dict) -> None:  # noqa: F811
    world: World = env["world"]
    client: AsyncClient = env["client"]
    brian = await _named(world, "Brian Ley")
    asset, segments = await _clip(world, [(0, 4_000)], {})
    url = f"/api/v1/assets/{asset}/transcript"
    await client.put(f"{url}/segments/{segments[0]}/speaker", json={"person_id": str(brian)})

    assert (await client.delete(f"/api/v1/people/{brian}")).status_code == 204

    async with world.factory() as db:
        line = await db.get(TranscriptSegment, segments[0])
        assert line is not None
        assert (line.speaker_person_id, line.speaker_state) == (None, None)
    assert _states((await client.get(f"{url}/speakers")).json()) == [("none", None)]
