"""A second search index: the API (ADR-0028, the second of its three steps).

An installed search model's vectors are made beside the ones search reads,
in the background, so a newer model can be switched to once every frame
has one. Reading is for anyone signed in; starting, stopping and going on
are an administrator's. Search itself is not changed by anything here:
switching to a complete index is a later step.
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import search_benchmark, search_index, speech_redo
from framefound.api.v1.local_models import (
    QUEUE_DOWN,
    Changing,
    DepsDep,
    JobOut,
    _emails,
    _job_out,
    _wake,
)
from framefound.auth import service as auth_service
from framefound.auth.deps import CurrentUser, DbDep, client_ip, require_admin
from framefound.db.models import LocalAiJob, LocalModel, SearchIndex
from framefound.local_models import jobs
from framefound.local_models.deps import Deps
from framefound.local_models.kinds import OnnxSearch
from framefound.local_models.settings_store import load_config

router = APIRouter(prefix="/local-models/search/index", tags=["local-models"])

FILL_WAITING = "This index is already waiting to be filled or being filled."


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class IndexModel(_Out):
    """An installed search model an index could be made with."""

    id: uuid.UUID
    name: str
    # Why it cannot run now; None while it can.
    left_out: str | None = None
    has_index: bool = False


class IndexOut(_Out):
    id: uuid.UUID
    name: str
    state: Literal["filling", "stopped"]
    # Every frame search covers has a row here. Counted now, never stored.
    complete: bool
    complete_at: datetime | None = None
    dimensions: int | None = None
    # Frames search covers; those with a vector here; those whose picture
    # could not be read; those not tried yet.
    frames: int
    made: int
    unreadable: int
    behind: int
    # What was said before it started (from the comparison, when one had
    # measured this model), and what it has taken so far.
    estimate_seconds: float | None = None
    estimate_bytes: int | None = None
    seconds_spent: float = 0.0
    # From its own speed so far, else the estimate; None when neither.
    remaining_seconds: float | None = None
    bytes_now: int | None = None
    model_installed: bool = True
    job: JobOut | None = None


class SearchIndexState(_Out):
    frames: int = 0
    models: list[IndexModel] = []
    indexes: list[IndexOut] = []
    # Why none can be started; None when one can.
    problem: str | None = None
    # When "tonight" would start; None when that is now.
    tonight: datetime | None = None


class StartIn(BaseModel):
    model_id: uuid.UUID
    when: Literal["now", "tonight"] = "tonight"


class WhenIn(BaseModel):
    when: Literal["now", "tonight"] = "tonight"


async def _index_out(db: AsyncSession, deps: Deps, index: SearchIndex, *, admin: bool) -> IndexOut:
    found = await search_index.counts(db, index.id)
    made = found.tried - found.unreadable
    remaining: float | None = None
    if found.behind == 0:
        remaining = 0.0
    elif found.tried > 0 and index.seconds_spent > 0:
        remaining = index.seconds_spent / found.tried * found.behind
    elif index.estimate_seconds is not None and found.total > 0:
        remaining = index.estimate_seconds * found.behind / found.total
    job = await db.scalar(
        select(LocalAiJob)
        .where(
            LocalAiJob.kind == search_index.KIND,
            LocalAiJob.subject == search_index.subject(index.id),
        )
        .order_by(LocalAiJob.created_at.desc())
        .limit(1)
    )
    shown: JobOut | None = None
    if job is not None and (job.state in jobs.ACTIVE or job.state == "failed"):
        emails = await _emails(db, {job.requested_by} if job.requested_by else set())
        shown = _job_out(job, admin=admin, now=deps.now(), emails=emails)
    installed = index.model_id is not None and await db.get(LocalModel, index.model_id) is not None
    return IndexOut(
        id=index.id,
        name=search_index.name_of(index),
        state="stopped" if index.state == search_index.STOPPED else "filling",
        complete=found.complete,
        complete_at=index.complete_at if found.complete else None,
        dimensions=index.dimensions,
        frames=found.total,
        made=made,
        unreadable=found.unreadable,
        behind=found.behind,
        estimate_seconds=index.estimate_seconds,
        estimate_bytes=index.estimate_bytes,
        seconds_spent=index.seconds_spent or 0.0,
        remaining_seconds=remaining,
        bytes_now=None if index.dimensions is None else made * index.dimensions * 4,
        model_installed=installed,
        job=shown,
    )


async def _state(db: AsyncSession, deps: Deps, *, admin: bool) -> SearchIndexState:
    indexes = (await db.scalars(select(SearchIndex).order_by(SearchIndex.created_at))).all()
    taken = {index.model_id for index in indexes}
    out = SearchIndexState()
    for one in await search_benchmark.entrants(db, deps.settings, now=deps.now(), known=deps.kinds):
        if one.model_id is None:
            continue
        out.models.append(
            IndexModel(
                id=one.model_id,
                name=one.name,
                left_out=one.left_out,
                has_index=one.model_id in taken,
            )
        )
    out.indexes = [await _index_out(db, deps, index, admin=admin) for index in indexes]
    probe = await search_index.counts(db, uuid.UUID(int=0))
    out.frames = probe.total
    if out.frames == 0:
        out.problem = search_index.NOTHING_TO_FILL
    elif not out.models:
        out.problem = (
            "No search model is installed. Add one under Add a model, and compare it "
            "with the model in use first."
        )
    now = deps.now()
    at = speech_redo.tonight(now, (await load_config(db)).budgets())
    out.tonight = None if at == now else at
    return out


async def _queue(
    db: AsyncSession,
    deps: Deps,
    index: SearchIndex,
    *,
    when: str,
    user_id: uuid.UUID,
) -> uuid.UUID:
    """A fill for this index, now or tonight. Commits; 409 when one is
    already there, 503 when the queue is down."""
    now = deps.now()
    at = speech_redo.tonight(now, (await load_config(db)).budgets()) if when == "tonight" else now
    try:
        job = await jobs.create(
            db,
            search_index.KIND,
            subject=search_index.subject(index.id),
            model_id=index.model_id,
            payload={"index_id": str(index.id)},
            priority=search_index.PRIORITY,
            not_before=None if at == now else at,
            user_id=user_id,
        )
    except jobs.JobRefused:
        raise HTTPException(409, FILL_WAITING) from None
    job_id = job.id
    await db.commit()
    if not await _wake(deps.settings):
        await db.execute(delete(LocalAiJob).where(LocalAiJob.id == job_id))
        await db.commit()
        raise HTTPException(503, QUEUE_DOWN)
    return job_id


@router.get("", response_model=SearchIndexState)
async def search_index_state(user: CurrentUser, db: DbDep, deps: DepsDep) -> SearchIndexState:
    """The second search indexes: how far each is, what it was estimated
    to take, and the installed search models one could be made with.
    Changes nothing."""
    return await _state(db, deps, admin=user.role == "admin")


@router.post("", response_model=SearchIndexState, status_code=202, dependencies=[require_admin])
async def start_search_index(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing, body: StartIn
) -> SearchIndexState:
    """Start a second index with an installed search model: a vector for
    every frame search covers, made in the background beside the ones
    search reads. Search is not changed."""
    model = await db.get(LocalModel, body.model_id)
    if model is None or model.runtime != OnnxSearch.name:
        raise HTTPException(404, search_index.NOT_A_SEARCH_MODEL)
    who = await search_benchmark.entrants(db, deps.settings, now=deps.now(), known=deps.kinds)
    if not any(one.model_id == model.id for one in who):
        raise HTTPException(404, search_index.NOT_A_SEARCH_MODEL)
    try:
        index = await search_index.begin(db, model, user_id=user.id)
    except search_index.FillFailed as err:
        raise HTTPException(409, str(err)) from None
    index_id, name = index.id, search_index.name_of(index)
    estimate = index.estimate_seconds
    await db.commit()
    try:
        await _queue(db, deps, index, when=body.when, user_id=user.id)
    except HTTPException:
        # Nothing was made yet: an index that cannot be filled is not kept.
        await db.execute(delete(SearchIndex).where(SearchIndex.id == index_id))
        await db.commit()
        raise
    await auth_service.audit(
        db,
        "local_models.search_index_started",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"index": name, "when": body.when, "estimate_seconds": estimate},
    )
    await db.commit()
    return await _state(db, deps, admin=True)


async def _found(db: AsyncSession, index_id: uuid.UUID) -> SearchIndex:
    index = await db.get(SearchIndex, index_id, populate_existing=True)
    if index is None:
        raise HTTPException(404, search_index.NO_SUCH_INDEX)
    return index


@router.post("/{index_id}/stop", response_model=SearchIndexState, dependencies=[require_admin])
async def stop_search_index(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing, index_id: uuid.UUID
) -> SearchIndexState:
    """Stop filling an index. The vectors made so far are kept, and it
    takes no new frames until it is gone on with."""
    index = await _found(db, index_id)
    index.state = search_index.STOPPED
    active = (
        await db.scalars(
            select(LocalAiJob.id).where(
                LocalAiJob.kind == search_index.KIND,
                LocalAiJob.subject == search_index.subject(index.id),
                LocalAiJob.state.in_(jobs.ACTIVE),
            )
        )
    ).all()
    for job_id in active:
        try:
            await jobs.request_cancel(db, job_id)
        except (jobs.JobRefused, jobs.NoSuchJob):
            continue
    await auth_service.audit(
        db,
        "local_models.search_index_stopped",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"index": search_index.name_of(index)},
    )
    await db.commit()
    return await _state(db, deps, admin=True)


@router.post(
    "/{index_id}/resume",
    response_model=SearchIndexState,
    status_code=202,
    dependencies=[require_admin],
)
async def resume_search_index(
    request: Request,
    user: CurrentUser,
    db: DbDep,
    deps: Changing,
    index_id: uuid.UUID,
    body: WhenIn,
) -> SearchIndexState:
    """Go on filling an index, now or tonight, from where it was."""
    index = await _found(db, index_id)
    if index.model_id is None or await db.get(LocalModel, index.model_id) is None:
        raise HTTPException(409, search_index.MODEL_REMOVED)
    was = index.state
    index.state = search_index.FILLING
    name = search_index.name_of(index)
    await db.commit()
    try:
        await _queue(db, deps, index, when=body.when, user_id=user.id)
    except HTTPException as err:
        if err.status_code != 409:
            index = await _found(db, index_id)
            index.state = was
            await db.commit()
        raise
    await auth_service.audit(
        db,
        "local_models.search_index_resumed",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"index": name, "when": body.when},
    )
    await db.commit()
    return await _state(db, deps, admin=True)
