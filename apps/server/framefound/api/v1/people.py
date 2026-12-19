"""People: face clusters, naming, and review.

The operator chose **confirm before it counts**. So:

- Clustering proposes groups. Nothing is attributed to a named person until
  someone says so.
- A named person's new matches arrive as *suggestions* and need a thumbs-up.
- A thumbs-down is stored as a rejection for that person specifically, and is
  never offered again — the threshold is a heuristic, this is the guarantee.

The consequence is more clicking at the start and a catalogue that is never
confidently wrong, which is the right trade for something that puts one
person's photograph in another person's album.
"""

import asyncio
import io
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from typing import Any, cast

import structlog
from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.engine import CursorResult

from framefound.ai import face_groups, face_recheck, merge_suggestions
from framefound.ai import people as people_lib
from framefound.auth.deps import CurrentUser, DbDep, SettingsDep, require_admin
from framefound.db.models import Asset, Face, Frame, Person, PersonMerge, catalogued
from framefound.media import who_spoke
from framefound.media.maps_store import load_face_config, save_face_config

log = structlog.get_logger()

router = APIRouter(prefix="/people", tags=["people"])

UNNAMED_LABEL = "Unnamed person"


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug[:140]


class FaceOut(BaseModel):
    face_id: uuid.UUID
    asset_id: uuid.UUID
    frame_id: uuid.UUID
    filename: str
    # Normalised, so the UI can crop from whatever size it renders the frame at.
    box_x: float
    box_y: float
    box_w: float
    box_h: float
    detection_score: float
    similarity: float | None
    source: str
    # What the face is in, and when in it, so the review page can open the
    # picture as the right kind and start a clip where the face is seen
    # without asking about every asset first. `ts_ms` is null for anything
    # but a clip: a photograph's one frame is at 0 and that says nothing.
    media_type: str
    ts_ms: int | None


class PersonOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    named: bool
    confirmed_count: int
    pending_count: int
    cover: FaceOut | None
    # Their birthday, when the operator has given it (ai/people.py, "ages").
    born_on: date | None = None
    # About when they were born, worked out from their pictures.
    born_estimate: date | None = None


class PersonDetail(PersonOut):
    faces: list[FaceOut]
    # An unnamed group only: the face the others are compared to. "Yes" and
    # "No" on the group's page are answers about this face.
    base: FaceOut | None = None
    # Childhood years this person has a reference of their own for.
    era_ages: list[int] = []
    # Faces a catalogue-wide sweep has offered but nobody has judged yet.
    suggestion_count: int = 0


class NameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class JudgementRequest(BaseModel):
    face_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


class FaceSettingsOut(BaseModel):
    enabled: bool
    suggest_across_libraries: bool
    recheck_joins_unreviewed: bool
    looks_per_person: bool
    # Named people who have more than one look learned.
    people_with_looks: int
    people_count: int
    faces_count: int
    unnamed_clusters: int


class FaceSettingsUpdate(BaseModel):
    enabled: bool | None = None
    suggest_across_libraries: bool | None = None
    recheck_joins_unreviewed: bool | None = None
    looks_per_person: bool | None = None


def _reviewable() -> Any:
    """Faces not on a paired Premiere proxy (ADR-0021). A proxy processed
    before it was paired keeps its face rows, but they are the original's
    faces again and the person's grid never shows them; every count, cover,
    suggestion and bulk action uses this so they describe the faces the
    page can actually show."""
    return Face.asset_id.not_in(select(Asset.id).where(Asset.proxy_of_id.is_not(None)))


def _rows(result: object) -> int:
    """Affected-row count. SQLAlchemy types execute() as Result, which has no
    rowcount; an UPDATE actually returns a CursorResult."""
    return cast("CursorResult[Any]", result).rowcount or 0


def _faces() -> Any:
    """Faces with the asset each is in and the moment of its frame: the one
    shape every `FaceOut` is built from, read in the same query as the faces
    themselves. The page used to ask for each asset in turn to learn whether
    it was a photograph or a clip. The frame is an outer join: a face whose
    frame row is missing is still a face, it just has no moment."""
    return (
        select(Face, Asset, Frame.ts_ms)
        .join(Asset, Asset.id == Face.asset_id)
        .outerjoin(Frame, Frame.id == Face.frame_id)
    )


def _face_out(face: Face, asset: Asset, ts_ms: int | None) -> FaceOut:
    return FaceOut(
        face_id=face.id,
        asset_id=face.asset_id,
        frame_id=face.frame_id,
        filename=asset.filename,
        box_x=face.box_x,
        box_y=face.box_y,
        box_w=face.box_w,
        box_h=face.box_h,
        detection_score=face.detection_score,
        similarity=face.similarity,
        source=face.source,
        media_type=asset.media_type,
        ts_ms=ts_ms if asset.media_type == "video" else None,
    )


@router.get("", response_model=list[PersonOut])
async def list_people(
    _user: CurrentUser,
    db: DbDep,
    named_only: bool = Query(default=False),
    unnamed_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[PersonOut]:
    """People: the named ones first, then the unnamed groups, each biggest
    first. Unnamed clusters are included by default — they are the work
    queue, not clutter.

    Named people lead because they are who the operator comes here for. With
    size alone, a library with thousands of unnamed groups filled the whole
    first page with them, and a named person with a handful of faces was on
    no page the People screen ever asked for (2026-12-18). `named_only` and
    `unnamed_only` give the screen each list by itself, and `offset` lets it
    ask for the next page of unnamed groups, still largest first.

    Ordered by how many faces are actually *in* each group, not by
    `Person.face_count`, which counts only confirmed ones. That distinction
    used to make this endpoint useless for its stated purpose: every unnamed
    cluster has a confirmed count of zero, so on this deployment 2,205 of them
    tied at zero and the first hundred came back in whatever order the planner
    chose. The operator was shown a hundred arbitrary clusters rather than the
    hundred biggest — precisely inverting the triage this page exists for,
    since naming the group that appears in eighty photographs is worth more
    than naming one that appears in two.
    """
    totals = (
        select(Face.person_id.label("pid"), func.count().label("total"))
        .where(Face.person_id.is_not(None), Face.source != "rejected", _reviewable())
        .group_by(Face.person_id)
        .subquery()
    )
    stmt = (
        select(Person)
        .outerjoin(totals, totals.c.pid == Person.id)
        .order_by(
            # False sorts before True: a person with a name comes first.
            Person.name == "",
            func.coalesce(totals.c.total, 0).desc(),
            Person.created_at,
            # Two groups made in the same instant must not swap between pages.
            Person.id,
        )
        .limit(limit)
        .offset(offset)
    )
    if named_only:
        stmt = stmt.where(Person.name != "")
    if unnamed_only:
        stmt = stmt.where(Person.name == "")
    people = (await db.execute(stmt)).scalars().all()
    if not people:
        return []

    ids = [p.id for p in people]
    counts = {
        (pid, source): n
        for pid, source, n in (
            await db.execute(
                select(Face.person_id, Face.source, func.count())
                .where(Face.person_id.in_(ids), _reviewable())
                .group_by(Face.person_id, Face.source)
            )
        ).all()
    }

    covers = await _cover_faces(db, people)
    return [
        PersonOut(
            id=person.id,
            name=person.name or UNNAMED_LABEL,
            slug=person.slug,
            named=bool(person.name),
            confirmed_count=counts.get((person.id, "confirmed"), 0),
            pending_count=counts.get((person.id, "detected"), 0),
            cover=covers.get(person.id),
            born_on=person.born_on,
            born_estimate=person.born_estimate,
        )
        for person in people
    ]


async def _cover_faces(db: DbDep, people: Sequence[Person]) -> dict[uuid.UUID, FaceOut]:
    """One representative face per person, for a whole page at once.

    The cover the operator chose comes first (`_covers`), while it is still
    theirs. Otherwise a confirmed face over an unreviewed guess, the
    detector's most confident first — a cover taken from a guess would make
    the card assert something nobody agreed to. This was one query per
    person: a page of a hundred cards cost a hundred round trips, and the
    chosen cover was honoured only by the name typeahead (review, 2026-09/10).
    """
    covers = await _covers(db, people)
    missing = [p.id for p in people if p.id not in covers]
    if not missing:
        return covers
    rank = (
        func.row_number()
        .over(
            partition_by=Face.person_id,
            order_by=(Face.source != "confirmed", Face.detection_score.desc()),
        )
        .label("rank")
    )
    ranked = (
        select(Face.id.label("face_id"), rank)
        .where(Face.person_id.in_(missing), Face.source != "rejected", _reviewable())
        .subquery()
    )
    rows = (
        await db.execute(
            _faces().join(ranked, ranked.c.face_id == Face.id).where(ranked.c.rank == 1)
        )
    ).all()
    for face, asset, ts_ms in rows:
        if face.person_id is not None:
            covers[face.person_id] = _face_out(face, asset, ts_ms)
    return covers


async def _cover_for(db: DbDep, person: Person) -> FaceOut | None:
    return (await _cover_faces(db, [person])).get(person.id)


class NameSuggestion(BaseModel):
    id: uuid.UUID
    name: str
    confirmed_count: int
    exact: bool
    cover: FaceOut | None


@router.get("/suggest/names", response_model=list[NameSuggestion])
async def suggest_names(
    _user: CurrentUser,
    db: DbDep,
    q: str = Query(default="", max_length=120),
    # Plain default rather than Query(): FastAPI infers the query parameter
    # either way, and the wrapper is what trips B008 on an optional UUID.
    exclude: uuid.UUID | None = None,
    limit: int = Query(default=8, ge=1, le=25),
) -> list[NameSuggestion]:
    """People whose name matches what is being typed.

    Clustering routinely produces several groups for the same person — a
    different haircut, a decade, a bad angle — so "Dad" already existing when
    you go to name a new cluster "Dad" is the normal case, not an error. Left
    to fend for itself the catalogue accumulates four people called Dad and no
    single album for any of them.

    Surfacing the match at the moment of typing lets the operator merge instead
    of duplicating, which is the only point at which they have the context to
    know it *is* the same person.

    Prefix matches rank above contains-matches, and the exact match is flagged
    so the UI can say "this already exists" rather than making them read.
    """
    term = q.strip().lower()
    if not term:
        return []

    stmt = select(Person).where(Person.name != "", func.lower(Person.name).contains(term))
    if exclude is not None:
        stmt = stmt.where(Person.id != exclude)
    # Every match, ranked below. A LIMIT without an ORDER BY kept an
    # arbitrary subset, so the exact match could be cut before ranking saw it.
    people = (await db.execute(stmt)).scalars().all()
    if not people:
        return []

    counts = await _confirmed_counts(db, [p.id for p in people])
    covers = await _covers(db, people)

    def rank(person: Person) -> tuple[int, int, str]:
        lowered = person.name.lower()
        # Exact first, then prefix, then anywhere; bigger groups before smaller.
        tier = 0 if lowered == term else (1 if lowered.startswith(term) else 2)
        return (tier, -counts.get(person.id, 0), lowered)

    people = sorted(people, key=rank)[:limit]
    return [
        NameSuggestion(
            id=person.id,
            name=person.name,
            confirmed_count=counts.get(person.id, 0),
            exact=person.name.lower() == term,
            cover=covers.get(person.id),
        )
        for person in people
    ]


async def _confirmed_counts(db: DbDep, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Face.person_id, func.count())
            .where(Face.person_id.in_(ids), Face.source == "confirmed", _reviewable())
            .group_by(Face.person_id)
        )
    ).all()
    return {row[0]: row[1] for row in rows if row[0] is not None}


async def _covers(db: DbDep, people: Sequence[Person]) -> dict[uuid.UUID, FaceOut]:
    """Each person's chosen cover, keyed by person — honoured only while that
    face is still theirs and not rejected. The pointer is a plain column with
    no constraint behind it, and a face that had moved on showed one
    person's photograph under another person's name."""
    pairs = [(p.id, p.cover_face_id) for p in people if p.cover_face_id]
    if not pairs:
        return {}
    rows = (
        await db.execute(
            _faces().where(
                Face.id.in_({face_id for _, face_id in pairs}),
                Face.source != "rejected",
                _reviewable(),
            )
        )
    ).all()
    faces = {face.id: (face, asset, ts_ms) for face, asset, ts_ms in rows}
    covers: dict[uuid.UUID, FaceOut] = {}
    for person_id, face_id in pairs:
        found = faces.get(face_id)
        if found is not None and found[0].person_id == person_id:
            covers[person_id] = _face_out(*found)
    return covers


@router.get("/{person_id}", response_model=PersonDetail)
async def get_person(
    person_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    source: str | None = Query(default=None, pattern="^(confirmed|detected|rejected)$"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> PersonDetail:
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if not person.name:
        # An unnamed group is ranked against one face of its own. Worked out
        # here when the group has changed since it was last looked at.
        await _score_group(db, person)

    stmt = (
        _faces()
        .where(Face.person_id == person_id, catalogued())
        # Unreviewed first: the review queue is the reason to open this page.
        #
        # Within the queue, by similarity to this person — not by detection
        # score, which is what the detector thought of the *box* ("is that a
        # face at all"), and says nothing about whose face it is. Sorting a
        # review queue by it scattered the confident matches among the doubtful
        # ones at random, which is what forced the operator to open every image
        # in turn: with no usable order, there was no prefix worth confirming
        # in bulk. Ranked properly, one pass down the grid crosses a single
        # boundary from yes to no.
        .order_by(
            Face.source != "detected",
            func.coalesce(Face.similarity, 0.0).desc(),
            Face.detection_score.desc(),
        )
        .limit(limit)
    )
    if source:
        stmt = stmt.where(Face.source == source)
    rows = (await db.execute(stmt)).all()
    faces = [_face_out(face, asset, ts_ms) for face, asset, ts_ms in rows]

    suggestions = (
        await db.execute(
            select(func.count())
            .select_from(Face)
            .where(
                Face.suggested_person_id == person_id,
                Face.suggestion_state == "pending",
                _reviewable(),
            )
        )
    ).scalar_one()
    # Totals over every face, not the page: counting the limited, possibly
    # source-filtered list said "200 pending" for someone with 295, and
    # "0 confirmed" whenever the page was filtered to detections.
    by_source: dict[str, int] = {
        source_name: count
        for source_name, count in (
            await db.execute(
                select(Face.source, func.count())
                .where(Face.person_id == person_id, _reviewable())
                .group_by(Face.source)
            )
        ).all()
    }

    return PersonDetail(
        id=person.id,
        name=person.name or UNNAMED_LABEL,
        slug=person.slug,
        named=bool(person.name),
        confirmed_count=by_source.get("confirmed", 0),
        pending_count=by_source.get("detected", 0),
        cover=faces[0] if faces else None,
        faces=faces,
        suggestion_count=suggestions,
        born_on=person.born_on,
        born_estimate=person.born_estimate,
        base=None if person.name else (await _covers(db, [person])).get(person.id),
        era_ages=[int(era["age"]) for era in person.eras or []],
    )


async def _score_group(db: DbDep, person: Person, *, again: bool = False) -> None:
    """Rank an unnamed group's faces against its base face.

    A group's mean is a blend of whoever is in it, and "is this the same
    person?" has no answer when the reader cannot see who "the same" is
    (operator, 2026-12-19). So the group has a base: one real face, the
    cover, the one most like the rest unless the operator picked another.
    Every other face is scored against it, which puts the base's own person
    at the top of the page and everybody else at the bottom.

    Does nothing when the scores are already there, unless `again`.
    """
    import numpy as np

    rows = (
        await db.execute(
            select(Face.id, Face.embedding, Face.similarity)
            .where(
                Face.person_id == person.id,
                Face.source == "detected",
                Face.embedding.is_not(None),
                _reviewable(),
            )
            .order_by(Face.id)
        )
    ).all()
    if not rows:
        return
    ids = [face_id for face_id, _, _ in rows]
    matrix = np.asarray([embedding for _, embedding, _ in rows], dtype="float32")
    # The base stays the base once the operator has said yes to it: it is
    # then confirmed and no longer among the faces being asked about.
    base_vector = None
    if person.cover_face_id in ids:
        base_vector = matrix[ids.index(person.cover_face_id)]
    elif person.cover_face_id is not None:
        kept = (
            await db.execute(
                select(Face.embedding).where(
                    Face.id == person.cover_face_id,
                    Face.person_id == person.id,
                    Face.source == "confirmed",
                    Face.embedding.is_not(None),
                )
            )
        ).scalar_one_or_none()
        if kept is not None:
            base_vector = np.asarray(kept, dtype="float32")
    if base_vector is not None and not again and all(s is not None for _, _, s in rows):
        return
    if base_vector is None:
        chosen = face_groups.base_index(matrix)
        person.cover_face_id = ids[chosen]
        base_vector = matrix[chosen]
    scores = matrix @ base_vector
    await db.execute(
        update(Face),
        [
            {"id": face_id, "similarity": round(float(score), 4)}
            for face_id, score in zip(ids, scores, strict=True)
        ],
    )
    await db.commit()


class BaseRequest(BaseModel):
    face_id: uuid.UUID


@router.put("/{person_id}/base", status_code=200)
async def set_base(
    person_id: uuid.UUID, body: BaseRequest, _user: CurrentUser, db: DbDep
) -> dict[str, str]:
    """Compare an unnamed group to another of its faces.

    The way out of a group whose base is the wrong person: pick a face of
    the person the group should be, and the page is ranked against it.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    face = await db.get(Face, body.face_id)
    if face is None or face.person_id != person_id or face.source == "rejected":
        raise HTTPException(status_code=400, detail="That face is not in this group")
    person.cover_face_id = face.id
    await db.commit()
    if not person.name:
        await _score_group(db, person, again=True)
    return {"base": str(face.id)}


class SplitOut(BaseModel):
    # People found in the group, this one included.
    people: int
    # Faces that left, and the new groups they made.
    moved: int
    new_groups: int
    # Faces that left and match nobody else that left: on their own.
    alone: int


async def _regroup(db: DbDep, face_ids: Sequence[uuid.UUID]) -> tuple[int, int]:
    """Group faces that have just been let go among themselves: a new
    unnamed group for each person among them. Returns (new groups, faces
    left on their own). The next re-check places the ones on their own."""
    import numpy as np

    rows = (
        await db.execute(
            select(Face.id, Face.embedding, Face.frame_id)
            .where(Face.id.in_(face_ids), Face.person_id.is_(None), Face.embedding.is_not(None))
            .order_by(Face.id)
        )
    ).all()
    if len(rows) < people_lib.MIN_CLUSTER_SIZE:
        return 0, len(rows)
    matrix = np.asarray([embedding for _, embedding, _ in rows], dtype="float32")
    parts, _alone = face_groups.split(matrix)
    made = 0
    grouped = 0
    for part in parts:
        # One person, once a picture: the first face from a frame stays.
        frames: set[uuid.UUID] = set()
        members = []
        for k in part:
            if rows[k][2] not in frames:
                frames.add(rows[k][2])
                members.append(k)
        if len(members) < people_lib.MIN_CLUSTER_SIZE:
            continue
        mean = matrix[members].mean(axis=0)
        norm = float(np.linalg.norm(mean))
        group = Person(
            name="",
            slug="",
            threshold=people_lib.DEFAULT_THRESHOLD,
            face_count=0,
            prototype=[float(v) for v in (mean / norm if norm > 0 else mean)],
            cover_face_id=rows[members[face_groups.base_index(matrix[members])]][0],
        )
        db.add(group)
        await db.flush()
        await db.execute(
            update(Face)
            .where(Face.id.in_([rows[k][0] for k in members]), Face.person_id.is_(None))
            .values(person_id=group.id, similarity=None)
        )
        made += 1
        grouped += len(members)
    await db.commit()
    return made, len(rows) - grouped


async def _refresh_group(db: DbDep, person: Person) -> None:
    """An unnamed group after faces left it: its reference again, or gone
    when nothing is left in it."""
    import numpy as np

    rows = (
        await db.execute(
            select(Face.id, Face.embedding, Face.source).where(Face.person_id == person.id)
        )
    ).all()
    if not rows:
        await merge_suggestions.drop_for(db, person.id)
        await db.delete(person)
        await db.commit()
        return
    held = [e for _, e, source in rows if source != "rejected" and e is not None]
    if held:
        mean = np.asarray(held, dtype="float32").mean(axis=0)
        norm = float(np.linalg.norm(mean))
        person.prototype = [float(v) for v in (mean / norm if norm > 0 else mean)]
    await db.commit()
    await _score_group(db, person, again=True)


async def _take_out(db: DbDep, person: Person, face_ids: Sequence[uuid.UUID]) -> int:
    """Take faces out of an unnamed group and remember that they are not
    it, so no pass puts them back: the refusal goes in the face's one
    suggestion slot, where a named person's refusals are kept too, and is
    left out when the slot holds somebody else's suggestion."""
    result = await db.execute(
        update(Face)
        .where(Face.id.in_(face_ids), Face.person_id == person.id, Face.source != "confirmed")
        .values(person_id=None, source="detected", similarity=None)
    )
    await db.execute(
        update(Face)
        .where(
            Face.id.in_(face_ids),
            Face.person_id.is_(None),
            or_(Face.suggested_person_id.is_(None), Face.suggested_person_id == person.id),
        )
        .values(
            suggested_person_id=person.id, suggested_similarity=None, suggestion_state="rejected"
        )
    )
    if person.cover_face_id in face_ids:
        person.cover_face_id = None
    await db.commit()
    return _rows(result)


@router.post("/{person_id}/split", response_model=SplitOut, dependencies=[require_admin])
async def split_group(person_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> SplitOut:
    """Take an unnamed group apart by person.

    The person the base face belongs to keeps this group. Each other person
    found becomes a group of their own, and a face that goes with nobody is
    left on its own for the next re-check to place.
    """
    import numpy as np

    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if person.name:
        raise HTTPException(
            status_code=400,
            detail="Only a group without a name can be split. Refuse the faces that are not them.",
        )
    rows = (
        await db.execute(
            select(Face.id, Face.embedding)
            .where(
                Face.person_id == person_id,
                Face.source == "detected",
                Face.embedding.is_not(None),
            )
            .order_by(Face.id)
        )
    ).all()
    if len(rows) < 2:
        return SplitOut(people=1, moved=0, new_groups=0, alone=0)
    matrix = np.asarray([embedding for _, embedding in rows], dtype="float32")
    parts, alone = face_groups.split(matrix)
    ids = [face_id for face_id, _ in rows]
    # The part with the base face in it stays; without one, the largest.
    stays = next(
        (n for n, part in enumerate(parts) if person.cover_face_id in {ids[k] for k in part}),
        0,
    )
    leaving = [ids[k] for n, part in enumerate(parts) if n != stays for k in part]
    leaving += [ids[k] for k in alone]
    if not leaving:
        return SplitOut(people=1, moved=0, new_groups=0, alone=0)
    moved = await _take_out(db, person, leaving)
    made, on_their_own = await _regroup(db, leaving)
    await _refresh_group(db, person)
    await merge_suggestions.refresh(db)
    log.info("people.split", person_id=str(person_id), moved=moved, new_groups=made)
    return SplitOut(
        people=len(parts) + len(alone), moved=moved, new_groups=made, alone=on_their_own
    )


class BornRequest(BaseModel):
    born_on: date | None = None


@router.put("/{person_id}/born", response_model=PersonOut)
async def set_birthday(
    person_id: uuid.UUID, body: BornRequest, _user: CurrentUser, db: DbDep
) -> PersonOut:
    """Say when somebody was born, or take the date away.

    From then on no picture from before that day is given or offered to
    them, and while they are a child a face is compared to how they looked
    around the picture's date. Guesses already made that the date rules
    out are taken back by the next re-check.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if not person.name:
        raise HTTPException(status_code=400, detail="Name them first.")
    if body.born_on is not None and body.born_on > date.today():
        raise HTTPException(status_code=400, detail="That day has not come yet.")
    person.born_on = body.born_on
    if body.born_on is not None:
        # A suggestion already waiting for them from before that day is
        # ruled out too: nobody should be asked about it.
        await db.execute(
            update(Face)
            .where(
                Face.suggested_person_id == person_id,
                Face.suggestion_state == "pending",
                Face.asset_id.in_(
                    select(Asset.id).where(
                        Asset.captured_at
                        < datetime.combine(body.born_on, time.min, tzinfo=UTC)
                        - people_lib.BIRTH_GRACE
                    )
                ),
            )
            .values(suggested_person_id=None, suggested_similarity=None, suggestion_state=None)
            .execution_options(synchronize_session=False)
        )
    await db.commit()
    await _relearn(db, person)
    await face_recheck.learned(db)
    counts = await _confirmed_counts(db, [person.id])
    return PersonOut(
        id=person.id,
        name=person.name,
        slug=person.slug,
        named=True,
        confirmed_count=counts.get(person.id, 0),
        pending_count=0,
        cover=await _cover_for(db, person),
        born_on=person.born_on,
    )


@router.put("/{person_id}/name", response_model=PersonOut)
async def name_person(
    person_id: uuid.UUID, body: NameRequest, _user: CurrentUser, db: DbDep
) -> PersonOut:
    """Give a cluster a name.

    Naming is also the moment the cluster's own faces become confirmed: the
    operator has looked at the group and said who it is, and asking them to
    then tick each face individually would be asking the same question twice.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")

    name = body.name.strip()
    slug = slugify(name)
    clash = (
        await db.execute(select(Person).where(Person.slug == slug, Person.id != person_id))
    ).scalar_one_or_none()
    if clash is not None:
        raise HTTPException(
            status_code=409,
            detail=f"'{clash.name}' already uses that name. Merge them instead.",
        )

    person.name, person.slug = name, slug
    await db.execute(
        update(Face)
        .where(Face.person_id == person_id, Face.source == "detected")
        .values(source="confirmed")
    )
    await db.commit()
    await _relearn(db, person)
    log.info("people.named", person_id=str(person_id), name=name)
    await face_recheck.learned(db)
    return PersonOut(
        id=person.id,
        name=person.name,
        slug=person.slug,
        named=True,
        confirmed_count=person.face_count,
        pending_count=0,
        cover=await _cover_for(db, person),
        born_on=person.born_on,
    )


@router.post("/{person_id}/confirm", status_code=200)
async def confirm_faces(
    person_id: uuid.UUID, body: JudgementRequest, _user: CurrentUser, db: DbDep
) -> dict[str, int]:
    """Agree that these faces are this person."""
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    result = await db.execute(
        update(Face)
        .where(Face.id.in_(body.face_ids), Face.person_id == person_id)
        .values(source="confirmed")
    )
    await db.commit()
    await _relearn(db, person)
    await face_recheck.learned(db)
    return {"confirmed": _rows(result)}


@router.post("/{person_id}/reject", status_code=200)
async def reject_faces(
    person_id: uuid.UUID, body: JudgementRequest, _user: CurrentUser, db: DbDep
) -> dict[str, int]:
    """Say these faces are not this person.

    The face keeps its `person_id` while marked rejected. That looks odd but is
    deliberate: the pair is what must be remembered. Clearing the link would
    lose which person was ruled out, and the face would be offered again on the
    next pass — the exact nagging this design exists to prevent.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if not person.name:
        # Nobody to be "not": the faces are somebody else, so they leave the
        # group and are grouped by who they are. Kept here as rejected they
        # were stranded: in a group they do not belong to, never looked at
        # again by any pass.
        taken_out = await _take_out(db, person, body.face_ids)
        made, alone = await _regroup(db, body.face_ids)
        await _refresh_group(db, person)
        return {"rejected": taken_out, "new_groups": made, "alone": alone}
    result = await db.execute(
        update(Face)
        .where(Face.id.in_(body.face_ids), Face.person_id == person_id)
        .values(source="rejected", similarity=None)
    )
    if person.cover_face_id in body.face_ids:
        person.cover_face_id = None
    await db.commit()
    await _relearn(db, person)
    return {"rejected": _rows(result)}


class BulkJudgement(BaseModel):
    """Either an explicit list of faces, or everything at or above a bar.

    The bar exists because a list cannot express what the operator means when
    they scroll a ranked grid and say "down to here". Sending ids would make
    the answer depend on how many faces the page happened to have loaded — 295
    unreviewed faces were never going to fit in one request, and a bulk action
    that silently covered only the first 200 is worse than one that refuses.
    Sending the bar instead lets the server settle every face that qualifies,
    loaded or not.
    """

    face_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=500)
    min_similarity: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def exactly_one(self) -> "BulkJudgement":
        if (self.face_ids is None) == (self.min_similarity is None):
            raise ValueError("Give either face_ids or min_similarity, not both and not neither")
        return self

    def restrict(self, id_column: Any, similarity_column: Any) -> Any:
        """The WHERE clause this judgement means."""
        if self.face_ids is not None:
            return id_column.in_(self.face_ids)
        return func.coalesce(similarity_column, 0.0) >= self.min_similarity


@router.post("/{person_id}/confirm-above", status_code=200)
async def confirm_above(
    person_id: uuid.UUID, body: BulkJudgement, _user: CurrentUser, db: DbDep
) -> dict[str, int]:
    """Agree with every unreviewed face at or above a similarity."""
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    result = await db.execute(
        update(Face)
        .where(
            Face.person_id == person_id,
            Face.source == "detected",
            body.restrict(Face.id, Face.similarity),
            _reviewable(),
        )
        .values(source="confirmed")
    )
    await db.commit()
    await _relearn(db, person)
    confirmed = _rows(result)
    await face_recheck.learned(db)
    log.info(
        "people.confirmed_above",
        person_id=str(person_id),
        min_similarity=body.min_similarity,
        confirmed=confirmed,
    )
    return {"confirmed": confirmed}


class DiscoverResponse(BaseModel):
    found: int
    searched: int
    threshold: float


# One sweep offers at most this many faces. Not a limit on what could be found
# — a bar that admits 3,000 faces is a bar set wrong, and burying the operator
# under them would teach them to stop trusting the button. Sweeping again after
# confirming the good ones finds the next tranche against a better prototype,
# which is the whole point of learning as you go.
DISCOVERY_BATCH = 120


@router.post("/{person_id}/discover", response_model=DiscoverResponse)
async def discover_more(
    person_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    limit: int = Query(default=DISCOVERY_BATCH, ge=1, le=500),
) -> DiscoverResponse:
    """Search the whole catalogue for faces that could be this person.

    Clustering only ever compared a face to the group it landed in. This
    compares every ungrouped and un-named face to what the operator has
    actually confirmed, so the person's own corrections are what does the
    finding — and each accepted face sharpens the prototype the next sweep
    uses.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if not person.name:
        raise HTTPException(
            status_code=400,
            detail="Name this group first — searching needs somebody to search for.",
        )
    if not person.prototype:
        raise HTTPException(
            status_code=400,
            detail="Confirm a few faces first; there is nothing yet to match against.",
        )

    # Each look with the bar for offering a face against it; one mean when
    # looks are off or the person has one.
    refs = [
        (ref, people_lib.discovery_threshold(bar))
        for ref, bar in people_lib.references(
            person.prototype,
            person.threshold,
            person.looks,
            (await load_face_config(db)).looks_per_person,
        )
    ]
    # The lowest of them is the one reported: nothing under it was offered.
    floor = min(bar for _, bar in refs)
    unnamed = select(Person.id).where(Person.name == "").scalar_subquery()
    eligible: tuple[Any, ...] = (
        Face.embedding.is_not(None),
        _reviewable(),
        # A face a re-check set aside as too small tells nobody apart.
        Face.source != face_recheck.SMALL,
        # Only faces that are nobody yet: loose, or in a cluster no one has
        # named. A face already attributed to a *named* person is somebody
        # else's answer and is not up for grabs here.
        or_(Face.person_id.is_(None), Face.person_id.in_(unnamed)),
        # Never re-offer what this person has already refused. A face standing
        # as a suggestion for someone else is left alone too: there is one
        # suggestion slot per face, and stealing it would silently drop a
        # review the operator has not done yet.
        or_(
            Face.suggested_person_id.is_(None),
            and_(
                Face.suggested_person_id == person_id,
                func.coalesce(Face.suggestion_state, "") != "rejected",
            ),
        ),
        # One person, once a picture: not a frame they are already in.
        Face.frame_id.not_in(
            select(Face.frame_id).where(
                Face.person_id == person_id,
                Face.source.not_in(("rejected", face_recheck.SMALL)),
            )
        ),
    )
    born = person.born_on or person.born_estimate
    exact = person.born_on is not None
    if born is not None:
        # Nor a picture from before they were born.
        eligible = (
            *eligible,
            Face.asset_id.not_in(
                select(Asset.id).where(
                    Asset.captured_at
                    < datetime.combine(born, time.min, tzinfo=UTC)
                    - (
                        people_lib.BIRTH_GRACE
                        if exact
                        else people_lib.ESTIMATE_GRACE * people_lib.YEAR
                    )
                )
            ),
        )

    if db.get_bind().dialect.name == "postgresql":
        # Embeddings are L2-normalised, so cosine distance is 1 - similarity.
        # Their childhood references too, so a face only like them at that
        # age is among the candidates scored below.
        near_by = [
            *refs,
            *((list(era["reference"]), floor) for era in person.eras or []),
        ]
        distances = [Face.embedding.cosine_distance(ref) for ref, _ in near_by]
        distance = func.least(*distances) if len(distances) > 1 else distances[0]
        near = or_(*(d <= 1.0 - bar for d, (_, bar) in zip(distances, near_by, strict=True)))
        rows = (
            await db.execute(
                select(Face.id, distance.label("distance"))
                .where(*eligible, near)
                .order_by(distance)
                # More than asked for: some go below, by date or by frame.
                .limit(limit * 3)
            )
        ).all()
        near_ids = [face_id for face_id, _ in rows]
        loose = (
            await db.execute(
                select(Face.id, Face.embedding, Face.frame_id, Asset.captured_at, Face.age)
                .outerjoin(Asset, Asset.id == Face.asset_id)
                .where(Face.id.in_(near_ids))
            )
        ).all()
    else:  # tests / SQLite, which has no vector operators
        loose = (
            await db.execute(
                select(Face.id, Face.embedding, Face.frame_id, Asset.captured_at, Face.age)
                .outerjoin(Asset, Asset.id == Face.asset_id)
                .where(*eligible)
            )
        ).all()
    # Scored here, the same way on both: a child against how they looked
    # around the picture's date (ai/people.py, "ages").
    ranked = sorted(
        (
            (sim, face_id, frame_id)
            for face_id, vector, frame_id, taken, looks in loose
            if (
                sim := (
                    best := people_lib.compare(
                        refs, vector, born, person.eras, taken, looks=looks, exact=exact
                    )
                )[0]
            )
            >= best[1]
        ),
        key=lambda found: (-found[0], str(found[1])),
    )
    scored: list[tuple[uuid.UUID, float]] = []
    frames_offered: set[uuid.UUID] = set()
    for sim, face_id, frame_id in ranked:
        if frame_id in frames_offered:
            continue  # the better face from this frame is already offered
        frames_offered.add(frame_id)
        scored.append((face_id, sim))
        if len(scored) >= limit:
            break

    searched = (
        await db.execute(
            select(func.count())
            .select_from(Face)
            .where(
                Face.embedding.is_not(None),
                _reviewable(),
                or_(Face.person_id.is_(None), Face.person_id.in_(unnamed)),
            )
        )
    ).scalar_one()

    if scored:
        await db.execute(
            update(Face),
            [
                {
                    "id": face_id,
                    "suggested_person_id": person_id,
                    "suggested_similarity": sim,
                    "suggestion_state": "pending",
                }
                for face_id, sim in scored
            ],
        )
        await db.commit()

    log.info(
        "people.discovered",
        person_id=str(person_id),
        found=len(scored),
        searched=searched,
        threshold=floor,
    )
    return DiscoverResponse(found=len(scored), searched=searched, threshold=floor)


@router.get("/{person_id}/suggestions", response_model=list[FaceOut])
async def list_suggestions(
    person_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    limit: int = Query(default=200, ge=1, le=500),
) -> list[FaceOut]:
    """Faces a sweep thinks could be this person, best match first."""
    rows = (
        await db.execute(
            _faces()
            .where(
                Face.suggested_person_id == person_id,
                Face.suggestion_state == "pending",
                catalogued(),
            )
            .order_by(Face.suggested_similarity.desc())
            .limit(limit)
        )
    ).all()
    out = []
    for face, asset, ts_ms in rows:
        item = _face_out(face, asset, ts_ms)
        item.similarity = face.suggested_similarity
        item.source = "suggested"
        out.append(item)
    return out


@router.post("/{person_id}/suggestions/accept", status_code=200)
async def accept_suggestions(
    person_id: uuid.UUID, body: BulkJudgement, _user: CurrentUser, db: DbDep
) -> dict[str, int]:
    """Take every suggestion at or above a similarity.

    Accepting is the only thing that moves a face: it leaves whatever cluster
    it was in and becomes a confirmed face of this person.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    if body.face_ids is not None:
        await _mark_twins(db, person_id, body.face_ids)
    result = await db.execute(
        update(Face)
        .where(
            Face.suggested_person_id == person_id,
            Face.suggestion_state == "pending",
            body.restrict(Face.id, Face.suggested_similarity),
            _reviewable(),
        )
        .values(
            person_id=person_id,
            source="confirmed",
            similarity=Face.suggested_similarity,
            suggested_person_id=None,
            suggested_similarity=None,
            suggestion_state=None,
        )
    )
    await db.commit()
    await _relearn(db, person)
    await face_recheck.learned(db)
    return {"accepted": _rows(result)}


@router.post("/{person_id}/suggestions/reject", status_code=200)
async def reject_suggestions(
    person_id: uuid.UUID, body: JudgementRequest, _user: CurrentUser, db: DbDep
) -> dict[str, int]:
    """Say these suggested faces are not this person.

    The face stays exactly where it was — in its own cluster, or in none. Only
    the refusal is recorded, so the face remains available to be grouped and
    named as whoever it actually is, and no sweep offers it here again.
    """
    person = await db.get(Person, person_id)
    if person is None:
        raise HTTPException(status_code=404, detail="No such person")
    result = await db.execute(
        update(Face)
        .where(
            Face.id.in_(body.face_ids),
            Face.suggested_person_id == person_id,
            Face.suggestion_state == "pending",
        )
        .values(suggestion_state="rejected")
    )
    await db.commit()
    # Refusals sharpen the threshold as much as agreements do.
    await _relearn(db, person)
    return {"rejected": _rows(result)}


@router.post("/{person_id}/merge/{other_id}", status_code=200, dependencies=[require_admin])
async def merge_people(
    person_id: uuid.UUID, other_id: uuid.UUID, _user: CurrentUser, db: DbDep
) -> dict[str, Any]:
    """Fold one cluster into another.

    Clustering splits a person whenever lighting or a haircut moves them far
    enough in embedding space, so merging is the single most common correction.
    Rejections move too: they were judgements about a face, and losing them
    would resurrect every mistake the operator already dismissed.
    """
    if person_id == other_id:
        raise HTTPException(status_code=400, detail="Cannot merge a person into themselves")
    target, source = await db.get(Person, person_id), await db.get(Person, other_id)
    if target is None or source is None:
        raise HTTPException(status_code=404, detail="No such person")
    count, merge_id = await fold_into(db, target, source)
    return {"faces_moved": count, "merge_id": str(merge_id)}


async def _mark_twins(db: DbDep, person_id: uuid.UUID, face_ids: Sequence[uuid.UUID]) -> None:
    """The operator is saying, face by face, that these are this person. One
    in a frame the person is already in is a second face of theirs in one
    picture (a mirror, a photograph on the wall): marked, so a re-check
    does not take it back as a mistake. Not committed here."""
    theirs = (
        select(Face.frame_id)
        .where(
            Face.person_id == person_id,
            Face.source.not_in(("rejected", face_recheck.SMALL)),
            Face.id.not_in(face_ids),
        )
        .scalar_subquery()
    )
    await db.execute(
        update(Face)
        .where(Face.id.in_(face_ids), Face.frame_id.in_(theirs))
        .values(twin_ok=True)
        .execution_options(synchronize_session=False)
    )


async def fold_into(db: DbDep, target: Person, source: Person) -> tuple[int, uuid.UUID]:
    """Fold `source` into `target`, recorded so it can be undone
    (api/v1/people_merges.py). Returns the faces moved and the record's id."""
    person_id, other_id = target.id, source.id
    # What an undo needs: the row that is about to go, the faces that come
    # with it and what each was, and whose suggestion slot named it.
    held = (
        await db.execute(
            select(Face.id, Face.source, Face.similarity).where(Face.person_id == other_id)
        )
    ).all()
    slots = (
        (await db.execute(select(Face.id).where(Face.suggested_person_id == other_id)))
        .scalars()
        .all()
    )
    # Lines of transcript the one that is going was said to have spoken.
    spoke = await who_spoke.moved(db, other_id, person_id)
    record = PersonMerge(
        target_id=person_id,
        source_id=other_id,
        source_name=source.name,
        source_row={
            "spoke": spoke,
            "name": source.name,
            "slug": source.slug,
            "threshold": source.threshold,
            "cover_face_id": str(source.cover_face_id) if source.cover_face_id else None,
            "prototype": list(source.prototype) if source.prototype is not None else None,
        },
        faces=[
            {"id": str(face_id), "source": was, "similarity": similarity}
            for face_id, was, similarity in held
        ],
        suggested=[str(face_id) for face_id in slots],
        face_count=len(held),
    )
    db.add(record)

    moved = await db.execute(
        update(Face).where(Face.person_id == other_id).values(person_id=person_id)
    )
    # Pending and refused suggestions follow the same reasoning as rejections:
    # they are judgements about a face, and the person they were about is now
    # this person. Leaving them behind would let the FK null them out and hand
    # every dismissed near-miss straight back on the next sweep.
    await db.execute(
        update(Face)
        .where(Face.suggested_person_id == other_id, Face.person_id.is_distinct_from(person_id))
        .values(suggested_person_id=person_id)
    )
    # Except where the merge already answered the question: a face that is now
    # in this person's cluster does not need offering to them.
    await db.execute(
        update(Face)
        .where(Face.suggested_person_id.in_((other_id, person_id)), Face.person_id == person_id)
        .values(suggested_person_id=None, suggested_similarity=None, suggestion_state=None)
    )
    # And the count of what a re-check pass got right: a guess made for the
    # one that is going was a guess about this person.
    await db.execute(
        update(Face).where(Face.recheck_person_id == other_id).values(recheck_person_id=person_id)
    )
    # "Not the same as X" said of the one that is going is now said of this
    # person, so a refused pair is not offered again under a new id.
    await merge_suggestions.carry_refusals(db, other_id, person_id)
    await merge_suggestions.drop_for(db, other_id)
    await db.delete(source)
    await db.commit()
    await _relearn(db, target)
    await face_recheck.learned(db)
    count = _rows(moved)
    log.info("people.merged", into=str(person_id), from_=str(other_id), faces=count)
    return count, record.id


@router.delete("/{person_id}", status_code=204, dependencies=[require_admin])
async def forget_person(person_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> None:
    """Forget a person entirely: the name, the grouping, and the face vectors.

    A real delete, not a flag. Someone asking to be removed from a face
    database is entitled to actually be removed, and a soft delete would be a
    lie about that.
    """
    person = await db.get(Person, person_id)
    if person is None:
        return
    from sqlalchemy import delete as sql_delete

    await db.execute(sql_delete(Face).where(Face.person_id == person_id))
    await merge_suggestions.drop_for(db, person_id, forgotten=True)
    await who_spoke.forgotten(db, person_id)
    await db.delete(person)
    await db.commit()
    log.info("people.forgotten", person_id=str(person_id))


async def _relearn(db: DbDep, person: Person) -> None:
    """Recompute a person's prototype and threshold from their judgements.

    Every judgement, including the ones made on faces that never joined this
    person. A refused suggestion is the most informative negative there is —
    it is a face the catalogue-wide search ranked *highly* and the operator
    still said no to, which is exactly the case a threshold learned only from
    cluster members never sees. Ignoring those would let each sweep re-propose
    the same kind of near-miss for ever, so the tool would feel like it was not
    listening.
    """
    rows = (
        await db.execute(
            select(Face.id, Face.embedding, Face.source, Asset.captured_at, Face.age)
            .outerjoin(Asset, Asset.id == Face.asset_id)
            .where(Face.person_id == person.id, Face.embedding.is_not(None))
            # In a fixed order, so the same faces give the same looks.
            .order_by(Face.id)
        )
    ).all()
    confirmed = [e for _, e, s, _, _ in rows if s == "confirmed" and e]
    rejected = [e for _, e, s, _, _ in rows if s == "rejected" and e]
    # About when they were born, from how old their confirmed faces look
    # and when each was taken. Nobody has to type a birthday.
    person.born_estimate = (
        people_lib.born_from([(looks, taken) for _, _, s, taken, looks in rows if s == "confirmed"])
        if person.name
        else None
    )
    born = person.born_on or person.born_estimate
    # A reference for each year of childhood there are enough confirmed,
    # dated faces around.
    person.eras = people_lib.eras_for(
        born, [(e, taken) for _, e, s, taken, _ in rows if s == "confirmed" and e]
    )

    refused = (
        (
            await db.execute(
                select(Face.embedding).where(
                    Face.suggested_person_id == person.id,
                    Face.suggestion_state == "rejected",
                    Face.embedding.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    rejected.extend(e for e in refused if e)

    person.prototype = people_lib.prototype_for(confirmed)
    person.threshold = people_lib.threshold_for(person.prototype, confirmed, rejected)
    # Always worked out, used only when the setting is on: turning it on
    # then needs nothing but the comparison to change.
    person.looks = people_lib.looks_for(confirmed, rejected)
    person.face_count = len(confirmed)
    refs = people_lib.references(
        person.prototype,
        person.threshold,
        person.looks,
        (await load_face_config(db)).looks_per_person,
    )

    # Re-score this person's faces against the prototype that just changed.
    #
    # Without this the review queue has nothing to rank by. A face that joined
    # when the *cluster* was named was never compared to anybody — on this
    # deployment all 295 of Stef Grick's unreviewed faces had a NULL
    # similarity, so ordering by it fell straight back to detection score and
    # the queue stayed in the arbitrary order that made bulk review impossible.
    # Learning is also the only honest moment to do it: every confirmation
    # moves the prototype, so a score from three corrections ago is stale.
    #
    # Rejected faces keep their deliberate NULL — `reject_faces` clears the
    # score to say the question is closed, not open at some low confidence.
    if person.prototype:
        rescored = [
            {
                "id": face_id,
                # Against how they looked that year, when that is known.
                "similarity": max(
                    0.0,
                    people_lib.compare(refs, embedding, born, person.eras, taken)[0],
                ),
            }
            for face_id, embedding, source, taken, _ in rows
            if source != "rejected" and embedding
        ]
        if rescored:
            await db.execute(update(Face), rescored)
    await db.commit()


@router.get("/settings/current", response_model=FaceSettingsOut)
async def face_settings(_user: CurrentUser, db: DbDep) -> FaceSettingsOut:
    config = await load_face_config(db)
    people_count = (await db.execute(select(func.count()).select_from(Person))).scalar_one()
    faces_count = (await db.execute(select(func.count()).select_from(Face))).scalar_one()
    unnamed = (
        await db.execute(select(func.count()).select_from(Person).where(Person.name == ""))
    ).scalar_one()
    return FaceSettingsOut(
        enabled=config.enabled,
        suggest_across_libraries=config.suggest_across_libraries,
        recheck_joins_unreviewed=config.recheck_joins_unreviewed,
        looks_per_person=config.looks_per_person,
        people_with_looks=sum(
            1
            for looks in (await db.execute(select(Person.looks).where(Person.name != ""))).scalars()
            if looks
        ),
        people_count=people_count,
        faces_count=faces_count,
        unnamed_clusters=unnamed,
    )


@router.put("/settings/current", response_model=FaceSettingsOut, dependencies=[require_admin])
async def update_face_settings(
    body: FaceSettingsUpdate, _user: CurrentUser, db: DbDep
) -> FaceSettingsOut:
    config = await load_face_config(db)
    fields = body.model_dump(exclude_unset=True)
    if "enabled" in fields:
        config.enabled = bool(fields["enabled"])
    if "suggest_across_libraries" in fields:
        config.suggest_across_libraries = bool(fields["suggest_across_libraries"])
    if "recheck_joins_unreviewed" in fields:
        config.recheck_joins_unreviewed = bool(fields["recheck_joins_unreviewed"])
    relearn = False
    if "looks_per_person" in fields:
        relearn = bool(fields["looks_per_person"]) != config.looks_per_person
        config.looks_per_person = bool(fields["looks_per_person"])
    await save_face_config(db, config)
    if relearn:
        # Scores in the review queue are against the nearest look or the
        # mean, whichever is now in use; and a person not learned since
        # looks were added has none yet.
        for person in (await db.execute(select(Person).where(Person.name != ""))).scalars().all():
            await _relearn(db, person)
        await face_recheck.learned(db)
    log.info("people.settings_updated", enabled=config.enabled)
    return await face_settings(_user, db)


@router.get("/faces/{face_id}/crop-box", response_model=FaceOut)
async def face_crop_box(face_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> FaceOut:
    """Where a face sits in its frame, in normalised coordinates."""
    row = (await db.execute(_faces().where(Face.id == face_id))).first()
    if row is None:
        raise HTTPException(status_code=404, detail="No such face")
    return _face_out(row[0], row[1], row[2])


# A little air around the box. Detectors crop tight to the features, and a
# portrait with no forehead is genuinely hard to recognise.
CROP_PADDING = 0.35
MAX_CROP_SIZE = 512


@router.get("/faces/{face_id}/crop")
async def face_crop(  # type: ignore[no-untyped-def]
    face_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    settings: SettingsDep,
    size: int = Query(default=192, ge=32, le=MAX_CROP_SIZE),
):
    """The face itself, cropped out of the frame it was found in.

    This replaces a client-side crop that was wrong in two independent ways,
    and the reason it moved to the server is that both were geometry bugs that
    looked fine until someone studied the grid.

    The first was the source image. Faces are detected in *sampled frames*, and
    161 of the 307 faces on the reference deployment came from frames partway
    through a video. The UI was cropping from the asset's thumbnail — a
    different picture entirely — so more than half the grid showed whatever
    happened to be at that spot in an unrelated frame. That is the "random
    objects" an operator sees, and no amount of detector tuning would have
    fixed it, because detection was never the problem: those faces average
    0.73 confidence.

    The second was `object-fit: cover` on the tile. The stored box is
    normalised against the whole frame, but `cover` crops the image to fill a
    square before any of the box maths applies, so the coordinates no longer
    referred to what was on screen.

    Still no crop is *stored*. It is computed per request from a frame that is
    already on disk, which keeps the promise that mattered — there is no second
    copy of everyone's face to leak — while removing the client's need to know
    any geometry at all.
    """
    from PIL import Image

    row = (
        await db.execute(
            select(Face, Frame).join(Frame, Frame.id == Face.frame_id).where(Face.id == face_id)
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="No such face")
    face, frame = row[0], row[1]

    path = settings.data_dir / frame.relative_path
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The frame image is no longer on disk")

    def render() -> bytes:
        with Image.open(path) as image:
            rgb = image.convert("RGB")
            width, height = rgb.size
            # Normalised -> pixels, in the frame this face was actually found in.
            cx = (face.box_x + face.box_w / 2) * width
            cy = (face.box_y + face.box_h / 2) * height
            # One square side from the larger edge, so the crop never distorts
            # the face — a box normalised against differing width and height is
            # not square in pixels even when it looks square in the numbers.
            half = max(face.box_w * width, face.box_h * height) * (1 + CROP_PADDING * 2) / 2
            box = (
                int(max(0, cx - half)),
                int(max(0, cy - half)),
                int(min(width, cx + half)),
                int(min(height, cy + half)),
            )
            crop = rgb.crop(box)
            if crop.width == 0 or crop.height == 0:
                raise ValueError("degenerate crop")
            crop = crop.resize((size, size), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            crop.save(buffer, format="JPEG", quality=85)
            return buffer.getvalue()

    try:
        payload = await asyncio.to_thread(render)
    except (OSError, ValueError) as exc:
        log.warning("people.crop_failed", face_id=str(face_id), error=str(exc)[:200])
        raise HTTPException(status_code=422, detail="That frame could not be read") from None

    return Response(
        content=payload,
        media_type="image/jpeg",
        # A face's box never changes once detected, so this is safe to hold on
        # to. Private: it is a picture of somebody.
        headers={"Cache-Control": "private, max-age=86400"},
    )


# --- naming faces where you actually see them -----------------------------
#
# The People page is a review queue: it shows one person's faces and asks
# whether they belong. That is the right shape for bulk work and the wrong
# shape for the moment an operator is *looking at a photograph* and can see
# who is in it. Making them memorise a face, navigate to People, find the
# right cluster and confirm is asking them to hold context the picture was
# already showing them.
#
# So: boxes over the photograph, click one, say who it is.
#
# Everything here assumes the person is **already known**. A face that matches
# nobody is the exception, not the default — by the time a catalogue has been
# used for a week most faces in it belong to someone already named. The
# suggestion is therefore offered first and naming somebody new is the
# secondary path, which is the inverse of how the review queue works.


class FaceGuess(BaseModel):
    person_id: uuid.UUID
    name: str
    similarity: float
    # True when the match clears that person's own learned threshold, so the
    # UI can offer a one-click "yes" instead of a list to choose from.
    confident: bool


class FaceInPhoto(BaseModel):
    face_id: uuid.UUID
    box_x: float
    box_y: float
    box_w: float
    box_h: float
    detection_score: float
    source: str
    # Who this face is already attributed to, if anyone.
    person_id: uuid.UUID | None
    person_name: str
    # Best guesses, strongest first. Empty when nobody is named yet.
    guesses: list[FaceGuess]


class FacesInPhoto(BaseModel):
    asset_id: uuid.UUID
    faces: list[FaceInPhoto]
    note: str


# How many alternatives to offer under the top guess. Three is enough to catch
# "it proposed my brother, I want me"; a longer list is a worse experience than
# typing the name.
MAX_GUESSES = 3


@router.get("/faces/in-asset/{asset_id}", response_model=FacesInPhoto)
async def faces_in_asset(asset_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> FacesInPhoto:
    """Every face found in one photograph, with a guess at who each one is.

    Guesses are scored against each *named* person's prototype. Unnamed
    clusters are deliberately excluded: "is this Unnamed person 7?" is not a
    question anybody can answer, and offering it would bury the useful options.
    """
    faces = (
        (await db.execute(select(Face).where(Face.asset_id == asset_id).order_by(Face.box_x)))
        .scalars()
        .all()
    )
    if not faces:
        return FacesInPhoto(asset_id=asset_id, faces=[], note="No faces were found here.")

    people = (await db.execute(select(Person).where(Person.name != ""))).scalars().all()
    named = {p.id: p for p in people}
    use_looks = (await load_face_config(db)).looks_per_person
    with_prototype = [
        (p, people_lib.references(p.prototype, p.threshold, p.looks, use_looks))
        for p in people
        if p.prototype
    ]

    taken_at = (
        await db.execute(select(Asset.captured_at).where(Asset.id == asset_id))
    ).scalar_one_or_none()
    # Who the operator has already said is in each frame: that person is
    # not a guess for another face in it.
    said = {(f.frame_id, f.person_id) for f in faces if f.source == "confirmed" and f.person_id}

    out: list[FaceInPhoto] = []
    for face in faces:
        guesses: list[FaceGuess] = []
        if face.embedding:
            scored = [
                (score, bar, person)
                for person, refs in with_prototype
                if not ((face.frame_id, person.id) in said and face.person_id != person.id)
                # Not somebody who was not born when this was taken; a
                # child by how they looked that year.
                for score, bar, _sure in [
                    people_lib.compare(
                        refs,
                        face.embedding,
                        person.born_on or person.born_estimate,
                        person.eras,
                        taken_at,
                        looks=face.age,
                        exact=person.born_on is not None,
                    )
                ]
            ]
            scored.sort(key=lambda found: found[0], reverse=True)
            guesses = [
                FaceGuess(
                    person_id=person.id,
                    name=person.name,
                    similarity=round(score, 4),
                    confident=score >= bar,
                )
                for score, bar, person in scored[:MAX_GUESSES]
                if score > 0
            ]

        owner = named.get(face.person_id) if face.person_id else None
        # Detectors return boxes that run past the edge of the frame — a face
        # at the top of a group shot came back at y=-0.03 on real data. Clamped
        # here so every consumer can treat these as drawable coordinates rather
        # than each discovering the same thing.
        box_x = min(max(face.box_x, 0.0), 1.0)
        box_y = min(max(face.box_y, 0.0), 1.0)
        out.append(
            FaceInPhoto(
                face_id=face.id,
                box_x=box_x,
                box_y=box_y,
                box_w=min(face.box_w, 1.0 - box_x),
                box_h=min(face.box_h, 1.0 - box_y),
                detection_score=face.detection_score,
                source=face.source,
                person_id=face.person_id,
                person_name=owner.name if owner else "",
                guesses=guesses,
            )
        )

    # Counted on *name*, not on person_id. A face sitting in an unnamed
    # cluster has been grouped but not identified, and calling that "known"
    # would tell the operator the work is done when the only thing anyone can
    # do with it is put a name to it.
    unknown = sum(1 for f in out if not f.person_name)
    if not with_prototype:
        note = "Nobody is named yet, so there is nothing to compare against."
    elif unknown:
        note = f"{unknown} of {len(out)} not yet attributed."
    else:
        note = "Everyone here is already named."
    return FacesInPhoto(asset_id=asset_id, faces=out, note=note)


class AssignFaceRequest(BaseModel):
    # Exactly one of these. `person_id` attributes to somebody who exists;
    # `name` is the escape hatch for a face that belongs to nobody yet, and
    # matches an existing name rather than making a duplicate.
    person_id: uuid.UUID | None = None
    name: str = Field(default="", max_length=120)


class AssignFaceResponse(BaseModel):
    face_id: uuid.UUID
    person_id: uuid.UUID
    name: str
    created: bool
    confirmed_count: int


@router.post("/faces/{face_id}/assign", response_model=AssignFaceResponse)
async def assign_face(
    face_id: uuid.UUID, body: AssignFaceRequest, _user: CurrentUser, db: DbDep
) -> AssignFaceResponse:
    """Say who a face is, from the photograph.

    Counts as a **confirmation**, not a suggestion: the operator is looking at
    the picture and naming the person in it, which is the strongest evidence
    this system ever receives. That is consistent with confirm-before-it-counts
    rather than a departure from it — the confirmation is the click.

    Every assignment re-learns the person, so the next photograph is guessed
    better. This is the training loop the operator asked for: correcting it is
    how it improves, and doing that where the faces are visible is what makes
    the correction cheap enough to bother with.
    """
    face = await db.get(Face, face_id)
    if face is None:
        raise HTTPException(status_code=404, detail="No such face")

    created = False
    if body.person_id is not None:
        person = await db.get(Person, body.person_id)
        if person is None:
            raise HTTPException(status_code=404, detail="No such person")
    else:
        wanted = body.name.strip()
        if not wanted:
            raise HTTPException(status_code=400, detail="Give a person or a name")
        # Match on slug so "Dad", "dad" and "DAD" are one person rather than
        # three — the same rule the naming autocomplete follows.
        slug = slugify(wanted)
        person = (
            await db.execute(select(Person).where(Person.slug == slug, Person.slug != ""))
        ).scalar_one_or_none()
        if person is None:
            person = Person(name=wanted, slug=slug, threshold=people_lib.DEFAULT_THRESHOLD)
            db.add(person)
            await db.flush()
            created = True

    previous = face.person_id
    await _mark_twins(db, person.id, [face.id])
    await db.refresh(face, ["twin_ok"])
    face.person_id = person.id
    face.source = "confirmed"
    face.similarity = None
    if person.cover_face_id is None:
        person.cover_face_id = face.id
    if previous and previous != person.id:
        prior = await db.get(Person, previous)
        if prior is not None and prior.cover_face_id == face.id:
            # Freed, so their next confirmed face can take the cover.
            prior.cover_face_id = None
    await db.commit()

    await _relearn(db, person)
    # The person this face used to belong to has lost evidence, so their
    # prototype is now wrong until it is recomputed. Skipping this is how a
    # cluster keeps matching faces it no longer contains.
    if previous and previous != person.id:
        stale = await db.get(Person, previous)
        if stale is not None:
            await _relearn(db, stale)

    log.info(
        "people.face_assigned",
        face_id=str(face_id),
        person=person.name,
        created=created,
        moved_from=str(previous) if previous else None,
    )
    return AssignFaceResponse(
        face_id=face_id,
        person_id=person.id,
        name=person.name,
        created=created,
        confirmed_count=person.face_count,
    )
