"""Re-check faces, from the People page (ai/face_recheck.py).

Two steps, and the second is the operator's: **start** works out what a
pass would change and changes nothing; **apply** does it. Progress and the
report are read from the run's row, so they outlive the tab.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from framefound.ai import face_recheck
from framefound.auth.deps import CurrentUser, DbDep, require_admin
from framefound.db.models import FaceRecheckRun, Person
from framefound.media.maps_store import load_face_config

log = structlog.get_logger()

router = APIRouter(prefix="/people/recheck", tags=["people"])

OFF = "Face recognition is off, so there is nothing to re-check."
UNDER_WAY = "A re-check is already under way."
NOT_REPORTED = "That report is no longer waiting for an answer. Start a new re-check."


class RunOut(BaseModel):
    id: uuid.UUID
    trigger: str
    state: str
    applied: bool
    phase: str
    done: int
    total: int
    message: str
    report: dict[str, Any] | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    created_at: datetime
    finished_at: datetime | None


class LastPass(BaseModel):
    run_id: uuid.UUID
    finished_at: datetime | None
    trigger: str
    # Were people compared by their nearest look, or by one reference?
    looks: bool = False
    made: int
    accepted: int
    refused: int
    waiting: int


class RecheckOut(BaseModel):
    enabled: bool
    # The newest pass that is not merely held for a review session to end.
    run: RunOut | None
    measures: dict[str, Any]
    # The newest pass that made a guess or a suggestion, and what the
    # operator made of them.
    last_pass: LastPass | None
    # The newest pass made the other way (by looks if the last was not, and
    # the reverse), so the two can be compared. None until there is one.
    last_pass_other: LastPass | None = None
    joins_unreviewed: bool
    looks_per_person: bool = False
    # Named people who have more than one look learned.
    people_with_looks: int = 0


def _out(run: FaceRecheckRun) -> RunOut:
    return RunOut(
        id=run.id,
        trigger=run.trigger,
        state=run.state,
        applied=run.applied,
        phase=run.phase,
        done=run.done,
        total=run.total,
        message=run.message,
        report=run.report,
        before=run.before,
        after=run.after,
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


@router.get("/current", response_model=RecheckOut)
async def current(_user: CurrentUser, db: DbDep) -> RecheckOut:
    config = await load_face_config(db)
    await face_recheck.active_run(db, datetime.now(UTC))  # closes one that died
    run = (
        await db.execute(
            select(FaceRecheckRun)
            .where(FaceRecheckRun.state != "held")
            .order_by(FaceRecheckRun.created_at.desc(), FaceRecheckRun.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    last = await face_recheck.last_pass(db)
    other = await face_recheck.last_pass(db, looks=not last["looks"]) if last is not None else None
    with_looks = sum(
        1
        for looks in (await db.execute(select(Person.looks).where(Person.name != ""))).scalars()
        if looks
    )
    return RecheckOut(
        enabled=config.active,
        run=_out(run) if run is not None else None,
        measures=await face_recheck.measures(db),
        last_pass=LastPass(**last) if last is not None else None,
        last_pass_other=LastPass(**other) if other is not None else None,
        joins_unreviewed=config.recheck_joins_unreviewed,
        looks_per_person=config.looks_per_person,
        people_with_looks=with_looks,
    )


@router.post("/start", response_model=RunOut, dependencies=[require_admin])
async def start(_user: CurrentUser, db: DbDep) -> RunOut:
    """Work out what a pass would change. Nothing is changed."""
    if not (await load_face_config(db)).active:
        raise HTTPException(status_code=400, detail=OFF)
    now = datetime.now(UTC)
    if await face_recheck.active_run(db, now) is not None:
        raise HTTPException(status_code=409, detail=UNDER_WAY)
    run = FaceRecheckRun(trigger="button", state="queued", updated_at=now)
    db.add(run)
    await db.commit()
    face_recheck.wake(run.id, trigger="button")
    log.info("people.recheck_started", run_id=str(run.id))
    return _out(run)


@router.post("/{run_id}/apply", response_model=RunOut, dependencies=[require_admin])
async def apply(run_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> RunOut:
    """Do what the report said. The pass is worked out again as it is
    applied, so a face judged since the report is left as it was judged; the
    figures can differ from the report by those faces."""
    if not (await load_face_config(db)).active:
        raise HTTPException(status_code=400, detail=OFF)
    run = await db.get(FaceRecheckRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="No such re-check")
    if run.state != "reported":
        raise HTTPException(status_code=409, detail=NOT_REPORTED)
    now = datetime.now(UTC)
    other = await face_recheck.active_run(db, now)
    if other is not None and other.id != run.id:
        raise HTTPException(status_code=409, detail=UNDER_WAY)
    run.state = "queued"
    run.apply_requested = True
    run.updated_at = now
    run.phase, run.done, run.total = "", 0, 0
    await db.commit()
    face_recheck.wake(run.id, trigger="button")
    log.info("people.recheck_apply_asked", run_id=str(run.id))
    return _out(run)
