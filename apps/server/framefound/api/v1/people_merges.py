"""Merge suggestions and undo, for the People page (ai/merge_suggestions.py).

A re-check pass leaves pairs of groups that may be one person. Each pair
gets one of three answers: **merge**, **not the same** (remembered, never
offered again) or **later**. A suggestion never merges by itself.

Every merge, from here or from a person's own page, is recorded, and
**undo** puts back the person who was folded in with the faces that came
with them. An undo also says "not the same" for the pair, so the next pass
does not offer the merge that was just taken back.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select, update

from framefound.ai import face_recheck, merge_suggestions
from framefound.api.v1 import people as people_api
from framefound.api.v1.people import FaceOut
from framefound.auth.deps import CurrentUser, DbDep, require_admin
from framefound.db.models import Face, Person, PersonMerge, PersonMergeSuggestion
from framefound.media import who_spoke

log = structlog.get_logger()

router = APIRouter(prefix="/people", tags=["people"])

GONE = "That suggestion is no longer there. One of the two has changed since."
NO_MERGE = "No such merge."
UNDONE = "That merge was already undone."
TARGET_GONE = "The person this was merged into is no longer there, so it cannot be undone."
NAME_TAKEN = "Somebody else has that name now. Rename them first, then undo."


class Side(BaseModel):
    id: uuid.UUID
    name: str
    named: bool
    faces: int
    cover: FaceOut | None


class SuggestionOut(BaseModel):
    id: uuid.UUID
    # The side that stays, and the one that would be folded into it.
    keep: Side
    other: Side
    kind: int
    score: float
    agreeing: int
    compared: int
    later: bool


class MergeOut(BaseModel):
    id: uuid.UUID
    # "" when an unnamed group was folded in.
    name: str
    faces: int
    merged_at: datetime


class Merged(BaseModel):
    faces_moved: int
    merge_id: uuid.UUID
    person_id: uuid.UUID


class Undone(BaseModel):
    person_id: uuid.UUID
    faces_moved: int
    # Faces that came with them and are not going back: judged since, or
    # moved to somebody else.
    faces_left: int


@router.get("/merge-suggestions", response_model=list[SuggestionOut])
async def list_merge_suggestions(
    _user: CurrentUser,
    db: DbDep,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[SuggestionOut]:
    """Pairs that may be one person: the ones not looked at first, an
    unnamed group into a named person before two unnamed groups before two
    named people, closest first."""
    rows = (
        (
            await db.execute(
                select(PersonMergeSuggestion)
                .order_by(
                    PersonMergeSuggestion.later,
                    PersonMergeSuggestion.kind,
                    PersonMergeSuggestion.score.desc(),
                    PersonMergeSuggestion.id,
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    ids = {row.keep_id for row in rows} | {row.other_id for row in rows}
    people = {
        p.id: p for p in (await db.execute(select(Person).where(Person.id.in_(ids)))).scalars()
    }
    counts = {
        pid: n
        for pid, n in (
            await db.execute(
                select(Face.person_id, func.count())
                .where(
                    Face.person_id.in_(ids),
                    Face.source != "rejected",
                    people_api._reviewable(),
                )
                .group_by(Face.person_id)
            )
        ).all()
    }
    covers = await people_api._cover_faces(db, list(people.values()))

    def side(person: Person) -> Side:
        return Side(
            id=person.id,
            name=person.name or people_api.UNNAMED_LABEL,
            named=bool(person.name),
            faces=counts.get(person.id, 0),
            cover=covers.get(person.id),
        )

    return [
        SuggestionOut(
            id=row.id,
            keep=side(people[row.keep_id]),
            other=side(people[row.other_id]),
            kind=row.kind,
            score=row.score,
            agreeing=row.agreeing,
            compared=row.compared,
            later=row.later,
        )
        for row in rows
        if row.keep_id in people and row.other_id in people
    ]


async def _suggestion(db: DbDep, suggestion_id: uuid.UUID) -> PersonMergeSuggestion:
    row = await db.get(PersonMergeSuggestion, suggestion_id)
    if row is None:
        raise HTTPException(status_code=404, detail=GONE)
    return row


@router.post(
    "/merge-suggestions/{suggestion_id}/merge",
    response_model=Merged,
    dependencies=[require_admin],
)
async def merge_suggested(suggestion_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> Merged:
    """Yes, the same person: fold the other side into the one that stays."""
    row = await _suggestion(db, suggestion_id)
    keep, other = await db.get(Person, row.keep_id), await db.get(Person, row.other_id)
    if keep is None or other is None:
        raise HTTPException(status_code=404, detail=GONE)
    count, merge_id = await people_api.fold_into(db, keep, other)
    return Merged(faces_moved=count, merge_id=merge_id, person_id=keep.id)


@router.post("/merge-suggestions/{suggestion_id}/not-same", status_code=200)
async def not_the_same(suggestion_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> dict[str, bool]:
    """Two people. Remembered for the pair, and never offered again."""
    row = await _suggestion(db, suggestion_id)
    await merge_suggestions.refuse(db, row.keep_id, row.other_id)
    await db.commit()
    log.info("people.merge_refused", one=str(row.keep_id), two=str(row.other_id))
    return {"ok": True}


@router.post("/merge-suggestions/{suggestion_id}/later", status_code=200)
async def decide_later(suggestion_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> dict[str, bool]:
    """Not now: the pair stays, after the ones not yet looked at."""
    row = await _suggestion(db, suggestion_id)
    row.later = True
    await db.commit()
    return {"ok": True}


@router.get("/merges", response_model=list[MergeOut])
async def list_merges(
    _user: CurrentUser,
    db: DbDep,
    person_id: uuid.UUID,
) -> list[MergeOut]:
    """The merges into one person that can still be undone, newest first."""
    rows = (
        (
            await db.execute(
                select(PersonMerge)
                .where(PersonMerge.target_id == person_id, PersonMerge.undone_at.is_(None))
                .order_by(PersonMerge.created_at.desc(), PersonMerge.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        MergeOut(id=row.id, name=row.source_name, faces=row.face_count, merged_at=row.created_at)
        for row in rows
    ]


@router.post("/merges/{merge_id}/undo", response_model=Undone, dependencies=[require_admin])
async def undo_merge(merge_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> Undone:
    """Take a merge back.

    The person who was folded in returns under the id, name and cover they
    had, with the faces that came with them, each as it was then: a guess
    confirmed since the merge was confirmed for the merged person, and
    nobody has said which of the two that meant.

    Two kinds of face stay where they are, because somebody has decided
    about them since: one refused for the merged person, and one moved to
    somebody else.
    """
    record = await db.get(PersonMerge, merge_id)
    if record is None:
        raise HTTPException(status_code=404, detail=NO_MERGE)
    if record.undone_at is not None:
        raise HTTPException(status_code=409, detail=UNDONE)
    target = await db.get(Person, record.target_id)
    if target is None:
        raise HTTPException(status_code=409, detail=TARGET_GONE)
    was: dict[str, Any] = record.source_row or {}
    name, slug = str(was.get("name") or ""), str(was.get("slug") or "")
    if await db.get(Person, record.source_id) is not None:
        raise HTTPException(status_code=409, detail=UNDONE)
    if name and slug:
        clash = (
            await db.execute(select(Person.id).where(Person.slug == slug, Person.id != target.id))
        ).first()
        if clash is not None:
            raise HTTPException(status_code=409, detail=NAME_TAKEN)

    cover = was.get("cover_face_id")
    back = Person(
        id=record.source_id,
        name=name,
        slug=slug,
        threshold=float(was.get("threshold") or target.threshold),
        prototype=was.get("prototype"),
        cover_face_id=uuid.UUID(cover) if cover else None,
    )
    db.add(back)
    await db.flush()
    await who_spoke.restored(db, list(was.get("spoke") or []), target.id, back.id)

    then = {uuid.UUID(f["id"]): f for f in record.faces or []}
    now = (
        await db.execute(
            select(Face.id, Face.source).where(Face.id.in_(then), Face.person_id == target.id)
        )
        if then
        else None
    )
    moved = 0
    for face_id, source in now.all() if now is not None else []:
        before = then[face_id]
        if source == "rejected" and before["source"] != "rejected":
            continue  # refused since the merge: that answer stands
        await db.execute(
            update(Face)
            .where(Face.id == face_id, Face.person_id == target.id)
            .values(
                person_id=back.id,
                source=before["source"],
                similarity=before.get("similarity"),
            )
        )
        # What a re-check guessed for them was moved by the merge too.
        await db.execute(
            update(Face)
            .where(Face.id == face_id, Face.recheck_person_id == target.id)
            .values(recheck_person_id=back.id)
        )
        moved += 1
    # Suggestions that were for them and are still open under the merged
    # person go back as well.
    slots = [uuid.UUID(face_id) for face_id in record.suggested or []]
    if slots:
        await db.execute(
            update(Face)
            .where(Face.id.in_(slots), Face.suggested_person_id == target.id)
            .values(suggested_person_id=back.id)
        )
    # The operator has now said these are two people.
    await merge_suggestions.refuse(db, target.id, back.id)
    record.undone_at = datetime.now(UTC)
    await db.commit()

    await people_api._relearn(db, target)
    if name:
        await people_api._relearn(db, back)
    await face_recheck.learned(db)
    log.info("people.merge_undone", person=str(back.id), from_=str(target.id), faces=moved)
    return Undone(person_id=back.id, faces_moved=moved, faces_left=len(then) - moved)
