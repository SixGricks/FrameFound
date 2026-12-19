"""Re-check faces: what was learned, taken to the faces already found.

The properties that matter, in the order a wrong one would hurt:

- **A report changes nothing.** The button shows what a pass would do and
  waits for an answer.
- **A refusal holds.** A face the operator refused for a person is not
  given or offered to that person again by a pass.
- **Two faces in one frame are two people.**
- **Nothing is confirmed.** A join is a guess in the review queue; a
  suggestion does not move the face.
- **A group grows instead of a twin being opened.**
- **The pass can be judged:** each guess carries its run, and the next
  report counts what the operator made of them.
"""

import math
import uuid as uuidlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.ai import face_recheck
from framefound.ai import people as people_lib
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Asset, Face, FaceRecheckRun, Frame, Library, Person
from framefound.media.maps_store import load_face_config, save_face_config

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}
BASE = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)

# Angles from a person's reference, against the default bar of 0.42 and the
# search floor of 0.37: cos(0.1) joins, cos(1.16) = 0.40 is a suggestion,
# cos(1.5) = 0.07 is nobody.
CLOSE, NEAR, FAR = 0.1, 1.16, 1.5


def _vec(angle: float, plane: int = 0) -> list[float]:
    """A unit vector in one of many planes that share nothing: two people in
    different planes have similarity 0."""
    vector = [0.0] * 512
    vector[2 * plane], vector[2 * plane + 1] = math.cos(angle), math.sin(angle)
    return vector


class World:
    """A small catalogue, built face by face."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], data_dir: Path) -> None:
        self.factory = factory
        self.data_dir = data_dir
        self.counter = 0
        self.library_id: uuidlib.UUID | None = None

    async def person(self, name: str, plane: int, confirmed: int = 2) -> uuidlib.UUID:
        """A person (named, or an unnamed group when `name` is empty) whose
        faces all lie near angle 0 of their plane."""
        async with self.factory() as db:
            person = Person(name=name, slug=name.lower().replace(" ", "-"), face_count=0)
            db.add(person)
            await db.commit()
            pid = person.id
        vectors = []
        for i in range(confirmed):
            vector = _vec(0.01 * i, plane)
            vectors.append(vector)
            await self.face(vector, person=pid, source="confirmed" if name else "detected")
        async with self.factory() as db:
            person = await db.get(Person, pid)
            assert person is not None
            person.prototype = people_lib.prototype_for(vectors)
            person.face_count = confirmed if name else 0
            await db.commit()
        return pid

    async def frame(self, pixels: int = 512) -> tuple[uuidlib.UUID, uuidlib.UUID]:
        self.counter += 1
        n = self.counter
        async with self.factory() as db:
            if self.library_id is None:
                library = Library(name="L", root_path=str(self.data_dir))
                db.add(library)
                await db.flush()
                self.library_id = library.id
            asset = Asset(
                library_id=self.library_id,
                relative_path=f"p{n}.jpg",
                filename=f"p{n}.jpg",
                extension="jpg",
                media_type="image",
                size_bytes=1000,
                mtime=BASE,
                availability="online",
            )
            db.add(asset)
            await db.flush()
            relative = f"frames/{n}.jpeg"
            frame = Frame(asset_id=asset.id, ts_ms=0, relative_path=relative)
            db.add(frame)
            await db.commit()
            if pixels:
                (self.data_dir / "frames").mkdir(exist_ok=True)
                Image.new("RGB", (pixels, pixels)).save(self.data_dir / relative)
            return asset.id, frame.id

    async def face(
        self,
        vector: list[float],
        *,
        person: uuidlib.UUID | None = None,
        source: str = "detected",
        box: float = 0.2,
        frame: tuple[uuidlib.UUID, uuidlib.UUID] | None = None,
        pixels: int = 512,
        **more: Any,
    ) -> uuidlib.UUID:
        asset_id, frame_id = frame or await self.frame(pixels)
        async with self.factory() as db:
            face = Face(
                frame_id=frame_id,
                asset_id=asset_id,
                person_id=person,
                box_x=0.1,
                box_y=0.1,
                box_w=box,
                box_h=box,
                detection_score=0.9,
                embedding=vector,
                source=source,
                **more,
            )
            db.add(face)
            await db.commit()
            return face.id

    async def get(self, face_id: uuidlib.UUID) -> Face:
        async with self.factory() as db:
            face = await db.get(Face, face_id)
            assert face is not None
            return face

    async def plan(self, **options: Any) -> face_recheck.Plan:
        async with self.factory() as db:
            return await face_recheck.plan(db, self.data_dir, **options)

    async def pass_(self, **options: Any) -> face_recheck.Plan:
        """Plan and apply, as a pass asked for by hand does."""
        async with self.factory() as db:
            found = await face_recheck.plan(db, self.data_dir, **options)
            await face_recheck.apply(db, found, None, set_small_aside=True)
            return found


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'recheck.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "recheck-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()

    # No broker in the tests: note each wake-up in place of sending it.
    woken: list[dict[str, Any]] = []
    monkeypatch.setattr(
        face_recheck,
        "wake",
        lambda run_id=None, *, trigger, after=None: woken.append(
            {"run_id": run_id, "trigger": trigger, "after": after}
        ),
    )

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

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        assert (
            await client.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        ).status_code == 201
        yield {
            "client": client,
            "factory": factory,
            "world": World(factory, tmp_path),
            "woken": woken,
            "data_dir": tmp_path,
        }
    await engine.dispose()
    get_settings.cache_clear()


async def _quiet() -> bool:
    return False


# ---------------------------------------------------------------- the pass


async def test_a_face_above_the_bar_joins_as_an_unreviewed_guess(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    stranger = await world.face(_vec(FAR))

    found = await world.pass_()

    assert [(f, p) for f, p, _ in found.joins] == [(loose, stef)]
    face = await world.get(loose)
    assert face.person_id == stef
    assert face.source == "detected", "a guess: nothing is confirmed by a pass"
    assert face.similarity == pytest.approx(math.cos(CLOSE - 0.005), abs=1e-3)
    assert (await world.get(stranger)).person_id is None


async def test_a_face_in_an_unnamed_group_is_found_too_and_an_empty_group_goes(env: dict) -> None:
    """Grouping put Stef in a group of her own before she was named. The
    pass takes those faces to her, and does not leave an empty group behind."""
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    async with env["factory"]() as db:
        twin = Person(name="", slug="")
        db.add(twin)
        await db.commit()
    a = await world.face(_vec(CLOSE), person=twin.id)
    b = await world.face(_vec(CLOSE + 0.02), person=twin.id)

    await world.pass_()

    assert (await world.get(a)).person_id == stef
    assert (await world.get(b)).person_id == stef
    async with env["factory"]() as db:
        assert await db.get(Person, twin.id) is None, "the emptied group is not kept"


async def test_between_the_floor_and_the_bar_is_a_suggestion_that_does_not_move(
    env: dict,
) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    # A group of one person: two faces that are alike. (A group holding two
    # different people is taken apart by the pass; test_face_tidy.py.)
    group = await world.person("", plane=5, confirmed=0)
    near = await world.face(_vec(NEAR), person=group)
    beside = await world.face(_vec(NEAR + 0.005), person=group)

    found = await world.pass_()

    assert {(f, p) for f, p, _ in found.suggestions} == {(near, stef), (beside, stef)}
    assert not found.joins
    face = await world.get(near)
    assert face.person_id == group, "still in its own group"
    assert (face.suggested_person_id, face.suggestion_state) == (stef, "pending")


async def test_with_joining_off_everything_found_waits_as_a_suggestion(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))

    found = await world.pass_(join_unreviewed=False)

    assert not found.joins
    face = await world.get(loose)
    assert face.person_id is None
    assert face.suggested_person_id == stef


async def test_a_refused_face_is_not_given_or_offered_again(env: dict) -> None:
    """A bar is a heuristic; a refusal is the guarantee."""
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    # Refused as a member: the row stays with her, marked rejected. The same
    # face detected again (another row, the same vector) must not come back.
    await world.face(_vec(CLOSE), person=stef, source="rejected")
    again = await world.face(_vec(CLOSE))
    # Refused as a suggestion: the refusal sits in the face's own slot.
    offered = await world.face(
        _vec(CLOSE + 0.05), suggested_person_id=stef, suggestion_state="rejected"
    )

    found = await world.pass_()

    assert not found.joins and not found.suggestions
    # The two are alike, so they may be grouped with each other: as
    # somebody who is not her.
    assert (await world.get(again)).person_id != stef
    face = await world.get(offered)
    assert face.person_id != stef
    assert face.suggestion_state == "rejected", "the refusal is kept"


async def test_a_refusal_for_one_person_does_not_rule_out_another(env: dict) -> None:
    """Siblings: 'not Brian' must not mean 'nobody'."""
    world: World = env["world"]
    brian = await world.person("Brian", plane=0)
    # His brother's reference is a little way round the same plane.
    async with env["factory"]() as db:
        brother = Person(name="Mark", slug="mark", prototype=_vec(0.5), threshold=0.42)
        db.add(brother)
        await db.commit()
    face_id = await world.face(_vec(0.3), suggested_person_id=brian, suggestion_state="rejected")

    await world.pass_()

    assert (await world.get(face_id)).person_id == brother.id


async def test_two_faces_in_one_frame_are_never_given_to_one_person(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    frame = await world.frame()
    better = await world.face(_vec(CLOSE), frame=frame)
    worse = await world.face(_vec(CLOSE + 0.3), frame=frame)
    # And a frame she is already confirmed in gives her nobody else.
    hers = await world.frame()
    await world.face(_vec(0.0), person=stef, source="confirmed", frame=hers)
    beside = await world.face(_vec(CLOSE), frame=hers)

    found = await world.pass_()

    assert [f for f, _, _ in found.joins] == [better]
    assert not found.suggestions, "nor offered: it would be the same mistake, asked politely"
    assert (await world.get(worse)).person_id != stef
    assert (await world.get(beside)).person_id != stef


async def test_a_loose_face_joins_the_group_that_exists(env: dict) -> None:
    """Until 2026-12 loose faces were only compared to each other, so a
    scan opened another group for somebody who already had one."""
    world: World = env["world"]
    group = await world.person("", plane=3)
    one = await world.face(_vec(CLOSE, plane=3))
    two = await world.face(_vec(CLOSE + 0.05, plane=3))

    found = await world.pass_()

    assert not found.new_groups, "no twin is opened"
    assert {f for f, _ in found.grows} == {one, two}
    assert (await world.get(one)).person_id == group
    async with env["factory"]() as db:
        groups = (await db.execute(select(func.count()).select_from(Person))).scalar_one()
    assert groups == 1


async def test_what_matches_nothing_is_grouped_among_itself(env: dict) -> None:
    world: World = env["world"]
    a = await world.face(_vec(0.0, plane=7))
    b = await world.face(_vec(0.1, plane=7))
    alone = await world.face(_vec(0.0, plane=9))

    found = await world.pass_()

    assert [set(group) for group in found.new_groups] == [{a, b}]
    first, second = await world.get(a), await world.get(b)
    assert first.person_id is not None and first.person_id == second.person_id
    assert (await world.get(alone)).person_id is None, "one face is not a group"
    async with env["factory"]() as db:
        person = await db.get(Person, first.person_id)
        assert person is not None and person.name == ""
        assert person.cover_face_id in {a, b}
        assert person.prototype is not None


async def test_small_faces_are_set_aside_and_nothing_is_deleted(env: dict) -> None:
    """Under 40 pixels on its frame a face is interpolation, not identity."""
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    group = await world.person("", plane=4, confirmed=3)
    # 0.05 of a 512-pixel frame is about 26 pixels.
    small_match = await world.face(_vec(CLOSE), box=0.05)
    small_in_group = await world.face(_vec(0.0, plane=4), person=group, box=0.05)
    unreadable = await world.face(_vec(CLOSE + 0.01), box=0.05, pixels=0)
    async with env["factory"]() as db:
        before = (await db.execute(select(func.count()).select_from(Face))).scalar_one()

    found = await world.pass_()

    assert set(found.small) == {small_match, small_in_group}
    for face_id in (small_match, small_in_group):
        face = await world.get(face_id)
        assert face.source == "small" and face.person_id is None
    assert found.unmeasured == 1
    assert (await world.get(unreadable)).person_id == stef, "not measured, so not judged small"
    async with env["factory"]() as db:
        after = (await db.execute(select(func.count()).select_from(Face))).scalar_one()
    assert after == before, "kept in the database"

    # And a second pass leaves them where they are.
    again = await world.pass_()
    assert not again.small and not again.joins


async def test_a_plan_writes_nothing(env: dict) -> None:
    world: World = env["world"]
    await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    tiny = await world.face(_vec(CLOSE), box=0.05)

    found = await world.plan()

    assert found.changes == 2
    assert (await world.get(loose)).person_id is None
    assert (await world.get(tiny)).source == "detected"


async def test_a_face_judged_while_the_pass_was_worked_out_is_left_as_judged(env: dict) -> None:
    world: World = env["world"]
    await world.person("Stef Grick", plane=0)
    other = await world.person("Someone Else", plane=6)
    loose = await world.face(_vec(CLOSE))

    async with env["factory"]() as db:
        found = await face_recheck.plan(db, world.data_dir)
        # The operator says who it is, in the picture, before the pass saves.
        face = await db.get(Face, loose)
        assert face is not None
        face.person_id, face.source = other, "confirmed"
        await db.commit()
        await face_recheck.apply(db, found, None, set_small_aside=True)

    face = await world.get(loose)
    assert (face.person_id, face.source) == (other, "confirmed")


# ----------------------------------------------------------------- the run


async def _run(env: dict, **options: Any) -> FaceRecheckRun | None:
    options.setdefault("busy", _quiet)
    run_id = await face_recheck.run(env["factory"], env["data_dir"], **options)
    if run_id is None:
        return None
    async with env["factory"]() as db:
        return await db.get(FaceRecheckRun, run_id)


async def test_the_button_reports_first_and_changes_nothing_until_asked(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    near = await world.face(_vec(NEAR))
    tiny = await world.face(_vec(CLOSE), box=0.05)

    started = await client.post("/api/v1/people/recheck/start")
    assert started.status_code == 200, started.text
    run_id = uuidlib.UUID(started.json()["id"])
    assert env["woken"][-1] == {"run_id": run_id, "trigger": "button", "after": None}
    assert (await client.post("/api/v1/people/recheck/start")).status_code == 409

    await _run(env, run_id=run_id)

    body = (await client.get("/api/v1/people/recheck/current")).json()
    assert body["run"]["state"] == "reported"
    report = body["run"]["report"]
    assert (report["joins"], report["suggestions"], report["small"]) == (1, 1, 1)
    assert report["sets_small_aside"] is True
    assert report["people"] == [
        {"id": str(stef), "name": "Stef Grick", "joins": 1, "suggestions": 1}
    ]
    assert (await world.get(loose)).person_id is None, "a report changes nothing"
    assert (await world.get(near)).suggested_person_id is None
    assert (await world.get(tiny)).source == "detected"
    assert body["measures"]["loose_faces"] == 3

    asked = await client.post(f"/api/v1/people/recheck/{run_id}/apply")
    assert asked.status_code == 200, asked.text
    await _run(env, run_id=run_id)

    body = (await client.get("/api/v1/people/recheck/current")).json()
    run = body["run"]
    assert run["state"] == "done" and run["applied"] is True
    assert (await world.get(loose)).person_id == stef
    assert (await world.get(near)).suggested_person_id == stef
    assert (await world.get(tiny)).source == "small"
    assert run["before"]["loose_faces"] == 3
    assert run["after"]["loose_faces"] == 1, "the suggestion has not moved"
    assert run["after"]["suggestions_waiting"] == 1
    assert run["after"]["small_set_aside"] == 1
    assert run["after"]["named_share"] > run["before"]["named_share"]
    # A second answer to the same report is refused.
    assert (await client.post(f"/api/v1/people/recheck/{run_id}/apply")).status_code == 409


async def test_the_next_report_counts_what_was_accepted_and_refused(env: dict) -> None:
    """The figure that says whether it is learning."""
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    right = await world.face(_vec(CLOSE))
    wrong = await world.face(_vec(CLOSE + 0.2))
    offered = await world.face(_vec(NEAR))
    unanswered = await world.face(_vec(NEAR - 0.01))

    run_id = uuidlib.UUID((await client.post("/api/v1/people/recheck/start")).json()["id"])
    await _run(env, run_id=run_id)
    await client.post(f"/api/v1/people/recheck/{run_id}/apply")
    await _run(env, run_id=run_id)

    last = (await client.get("/api/v1/people/recheck/current")).json()["last_pass"]
    assert (last["made"], last["accepted"], last["refused"], last["waiting"]) == (4, 0, 0, 4)

    base = f"/api/v1/people/{stef}"
    assert (
        await client.post(f"{base}/confirm", json={"face_ids": [str(right)]})
    ).status_code == 200
    assert (await client.post(f"{base}/reject", json={"face_ids": [str(wrong)]})).status_code == 200
    assert (
        await client.post(f"{base}/suggestions/reject", json={"face_ids": [str(offered)]})
    ).status_code == 200

    last = (await client.get("/api/v1/people/recheck/current")).json()["last_pass"]
    assert (last["made"], last["accepted"], last["refused"], last["waiting"]) == (4, 1, 2, 1)
    assert (await world.get(unanswered)).suggestion_state == "pending"


async def test_a_merge_keeps_the_count_of_what_a_pass_got_right(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    short = await world.person("Stef", plane=0)
    full = await world.person("Stef Grick", plane=1)
    guess = await world.face(_vec(CLOSE))
    run = await _run(env, trigger="overnight")
    assert run is not None

    merged = await client.post(f"/api/v1/people/{full}/merge/{short}")
    assert merged.status_code == 200, merged.text
    await client.post(f"/api/v1/people/{full}/confirm", json={"face_ids": [str(guess)]})

    async with env["factory"]() as db:
        assert (await face_recheck.answers(db, run.id))["accepted"] == 1


async def test_a_review_session_asks_for_one_pass_once_it_goes_quiet(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    pending = await world.face(_vec(0.02), person=stef)
    loose = await world.face(_vec(CLOSE))
    tiny = await world.face(_vec(CLOSE), box=0.05)

    for _ in range(3):
        resp = await client.post(
            f"/api/v1/people/{stef}/confirm", json={"face_ids": [str(pending)]}
        )
        assert resp.status_code == 200
    async with env["factory"]() as db:
        held = (
            (await db.execute(select(FaceRecheckRun).where(FaceRecheckRun.state == "held")))
            .scalars()
            .all()
        )
    assert len(held) == 1, "three confirmations, one pass"
    assert {w["trigger"] for w in env["woken"]} == {"review"}
    assert all(w["after"] > face_recheck.HOLD for w in env["woken"])

    # Its first wake-ups find the session still going.
    soon = datetime.now(UTC) + timedelta(minutes=1)
    assert await _run(env, trigger="review", now=lambda: soon) is None
    assert (await world.get(loose)).person_id is None

    later = datetime.now(UTC) + face_recheck.HOLD + timedelta(minutes=1)

    async def ingesting() -> bool:
        return True

    assert await _run(env, trigger="review", now=lambda: later, busy=ingesting) is None, (
        "new footage comes first by day"
    )

    run = await _run(env, trigger="review", now=lambda: later)
    assert run is not None and run.state == "done" and run.applied
    assert (await world.get(loose)).person_id == stef
    # An automatic pass does only what the review queue can undo.
    assert (await world.get(tiny)).source == "detected"
    assert (await world.get(tiny)).person_id is None, "left out, but not set aside"
    assert run.report is not None and run.report["sets_small_aside"] is False
    assert await _run(env, trigger="review", now=lambda: later) is None, "nothing more was asked"


async def test_the_night_takes_what_the_day_left(env: dict) -> None:
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    async with env["factory"]() as db:
        assert await face_recheck.ask_after_review(db)

    run = await _run(env, trigger="overnight")

    assert run is not None and (run.trigger, run.state) == ("overnight", "done")
    assert (await world.get(loose)).person_id == stef
    async with env["factory"]() as db:
        runs = (await db.execute(select(func.count()).select_from(FaceRecheckRun))).scalar_one()
    assert runs == 1, "the held pass became the night's, not a second one"


async def test_with_faces_off_nothing_runs_and_nothing_is_asked(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    async with env["factory"]() as db:
        config = await load_face_config(db)
        config.enabled = False
        await save_face_config(db, config)
        assert not await face_recheck.ask_after_review(db)

    assert await _run(env, trigger="overnight") is None
    assert (await world.get(loose)).person_id is None
    assert (await client.post("/api/v1/people/recheck/start")).status_code == 400
    assert (await client.get("/api/v1/people/recheck/current")).json()["enabled"] is False


async def test_a_run_whose_worker_died_does_not_hold_the_button(env: dict) -> None:
    client: AsyncClient = env["client"]
    long_ago = datetime.now(UTC) - face_recheck.STALE_AFTER - timedelta(minutes=1)
    async with env["factory"]() as db:
        db.add(FaceRecheckRun(trigger="button", state="reporting", updated_at=long_ago))
        await db.commit()

    body = (await client.get("/api/v1/people/recheck/current")).json()
    assert body["run"]["state"] == "failed"
    assert "restarted" in body["run"]["message"]
    assert (await client.post("/api/v1/people/recheck/start")).status_code == 200


async def test_whether_a_strong_match_joins_is_a_setting(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))

    saved = await client.put(
        "/api/v1/people/settings/current", json={"recheck_joins_unreviewed": False}
    )
    assert saved.status_code == 200 and saved.json()["recheck_joins_unreviewed"] is False
    await _run(env, trigger="overnight")

    face = await world.get(loose)
    assert face.person_id is None and face.suggested_person_id == stef


async def test_find_more_does_not_offer_a_face_set_aside_as_small(env: dict) -> None:
    world: World = env["world"]
    client: AsyncClient = env["client"]
    stef = await world.person("Stef Grick", plane=0)
    await world.face(_vec(CLOSE), source="small")

    found = await client.post(f"/api/v1/people/{stef}/discover")

    assert found.status_code == 200 and found.json()["found"] == 0


async def test_grouping_alone_is_what_the_scanner_asks_for(env: dict) -> None:
    """New faces arrived: they are grouped, the named are left to a pass."""
    world: World = env["world"]
    await world.person("Stef Grick", plane=0)
    group = await world.person("", plane=3)
    like_stef = await world.face(_vec(CLOSE))
    like_group = await world.face(_vec(CLOSE, plane=3))

    async with env["factory"]() as db:
        found = await face_recheck.regroup(db, world.data_dir)

    assert not found.joins and not found.suggestions and not found.small
    assert (await world.get(like_group)).person_id == group
    assert (await world.get(like_stef)).person_id is None


# ------------------------------------------------------------ the ops tool


async def test_the_ops_tool_reports_and_only_changes_with_apply(
    env: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    from framefound.ops import recheck_faces as tool

    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE))
    tiny = await world.face(_vec(CLOSE), box=0.05)

    assert await tool.main([]) == 0
    said = capsys.readouterr().out
    assert "would join a named person as an unreviewed guess: 1" in said
    assert "under 40 pixels, would be set aside: 1" in said
    assert "Stef Grick: 1 to join, 0 suggested" in said
    assert "Nothing was changed" in said
    assert (await world.get(loose)).person_id is None
    # Its report does not wait for an answer on the People page.
    body = (await env["client"].get("/api/v1/people/recheck/current")).json()
    assert body["run"]["state"] == "done" and body["run"]["applied"] is False

    assert await tool.main(["--apply"]) == 0
    said = capsys.readouterr().out
    assert "joined a named person as an unreviewed guess: 1" in said
    assert "Loose faces: 2 -> 0" in said
    assert (await world.get(loose)).person_id == stef
    assert (await world.get(tiny)).source == "small"


async def test_a_suggestion_refused_while_the_pass_was_worked_out_does_not_join(env: dict) -> None:
    """A refusal holds, whenever it is made."""
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    loose = await world.face(_vec(CLOSE), suggested_person_id=stef, suggestion_state="pending")

    async with env["factory"]() as db:
        found = await face_recheck.plan(db, world.data_dir)
        assert [f for f, _, _ in found.joins] == [loose]
        face = await db.get(Face, loose)
        assert face is not None
        face.suggestion_state = "rejected"
        await db.commit()
        await face_recheck.apply(db, found, None, set_small_aside=True)

    face = await world.get(loose)
    assert face.person_id is None
    assert face.suggestion_state == "rejected"


async def test_progress_is_written_while_many_faces_are_read(
    env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Progress is a commit from another session. On SQLite that waits for
    every open read, so the faces are read a finished page at a time."""
    monkeypatch.setattr(face_recheck, "CHUNK", 1)
    world: World = env["world"]
    stef = await world.person("Stef Grick", plane=0)
    faces = [await world.face(_vec(CLOSE + 0.01 * i)) for i in range(9)]

    run = await _run(env, trigger="overnight")

    assert run is not None and run.state == "done"
    assert all([(await world.get(face_id)).person_id == stef for face_id in faces])
