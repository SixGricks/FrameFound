"""A second search index: the API (ADR-0028, the second of its three steps).

An installed search model's vectors are made beside the ones search reads,
in the background, so a newer model can be switched to once every frame
has one. Reading is for anyone signed in; starting, stopping and going on
are an administrator's. Search itself is not changed by anything here:
switching to a complete index is a later step.
"""

import time
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import search_benchmark, search_index, search_space, speech_redo
from framefound.ai.embeddings import EmbeddingUnavailable
from framefound.ai.speech_sample import _peak_rss_gb
from framefound.api.v1.local_models import (
    QUEUE_DOWN,
    Changing,
    DepsDep,
    JobOut,
    _emails,
    _job_out,
    _wake,
)
from framefound.api.v1.search import VisualHit
from framefound.auth import service as auth_service
from framefound.auth.deps import CurrentUser, DbDep, client_ip, require_admin
from framefound.db.models import LocalAiJob, LocalModel, SearchIndex
from framefound.local_models import jobs, registry, schedule
from framefound.local_models.deps import Deps
from framefound.local_models.kinds import OnnxSearch
from framefound.local_models.settings_store import load_config, save_config

router = APIRouter(prefix="/local-models/search/index", tags=["local-models"])

FILL_WAITING = "This index is already waiting to be filled or being filled."
IN_USE = "Search is reading this index. Switch search back to another one first."
NOT_COMPLETE = (
    "This index is not complete yet. Search can only read an index that has every frame, "
    "because a frame without a vector in it would not be found at all."
)
NOT_TAKING = "This index is stopped, so new files would not be found. Go on filling it first."
NOT_QUICK = (
    "Every frame has a vector, but the index that makes them quick to search has not been "
    "made. Press Go on and it will be."
)
NOTHING_YET = "This index has no vectors yet, so there is nothing to search."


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
    # Search and "more like this" read this index now.
    in_use: bool = False
    # Why search cannot be switched to it; None when it can (or already is).
    not_ready: str | None = None


class SearchIndexState(_Out):
    frames: int = 0
    models: list[IndexModel] = []
    indexes: list[IndexOut] = []
    # Why none can be started; None when one can.
    problem: str | None = None
    # When "tonight" would start; None when that is now.
    tonight: datetime | None = None
    # The model whose vectors search reads now, and why that is the built-in
    # one although an index was chosen (it was removed, say); None otherwise.
    using: str = ""
    using_built_in: bool = True
    using_problem: str | None = None


class StartIn(BaseModel):
    model_id: uuid.UUID
    when: Literal["now", "tonight"] = "tonight"


class WhenIn(BaseModel):
    when: Literal["now", "tonight"] = "tonight"


class TryIn(BaseModel):
    # None: the built-in model.
    index_id: uuid.UUID | None = None
    words: str = Field(min_length=1, max_length=200)


class TryOut(_Out):
    """One search, answered from one index, with what it cost."""

    name: str
    words: str
    # Putting the words into numbers (the first time, this includes loading
    # the half of the model that reads words), then finding the nearest.
    words_seconds: float
    search_seconds: float
    # By how much this raised the server's peak memory; None when it did
    # not (the model was already loaded, or fitted in what was in use).
    memory_gb: float | None = None
    # Frames this index can answer from, of those search covers.
    made: int
    frames: int
    hits: list[VisualHit] = []


async def _not_ready(
    db: AsyncSession, deps: Deps, index: SearchIndex, found: search_index.Counts
) -> str | None:
    """Why search cannot be switched to this index; None when it can."""
    if not found.complete or index.complete_at is None:
        return NOT_COMPLETE
    if index.state != search_index.FILLING:
        return NOT_TAKING
    space = await search_space.of_index(db, index, deps.settings, deps.kinds)
    if isinstance(space, str):
        return space
    if not await search_space.ann_ready(db, index.id):
        return NOT_QUICK
    return None


async def _index_out(
    db: AsyncSession,
    deps: Deps,
    index: SearchIndex,
    *,
    admin: bool,
    in_use: uuid.UUID | None = None,
) -> IndexOut:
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
    installed = await search_index.model_of(db, index) is not None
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
        in_use=index.id == in_use,
        not_ready=None if index.id == in_use else await _not_ready(db, deps, index, found),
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
    using = await search_space.current(db, deps.settings, deps.kinds)
    out.using, out.using_built_in, out.using_problem = using.name, using.built_in, using.problem
    out.indexes = [
        await _index_out(db, deps, index, admin=admin, in_use=using.index_id) for index in indexes
    ]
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
    if search_space.chosen((await load_config(db)).search_index_id) == index.id:
        # Stopped, it would take no new files and search would not find them.
        raise HTTPException(409, IN_USE)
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
    if await search_index.model_of(db, index) is None:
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


async def _switch(
    request: Request, user_id: uuid.UUID, db: AsyncSession, to: SearchIndex | None
) -> None:
    config = await load_config(db)
    was = config.search_index_id
    config.search_index_id = "" if to is None else str(to.id)
    await save_config(db, config)
    # The model that worded queries until now is let go of in this process.
    search_space.forget()
    await auth_service.audit(
        db,
        "local_models.search_switched",
        actor_user_id=user_id,
        ip=client_ip(request),
        detail={
            "to": "the built-in model" if to is None else search_index.name_of(to),
            "from_index": was or None,
        },
    )
    await db.commit()


# Declared before `/{index_id}/use`, which would otherwise take "built-in"
# for an id and refuse it.
@router.post("/built-in/use", response_model=SearchIndexState, dependencies=[require_admin])
async def use_built_in(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing
) -> SearchIndexState:
    """The way back: have search read the built-in model's vectors again.
    They are kept up to date whatever search reads, so this is at once.
    The index search was reading is kept, and goes on taking new files."""
    await _switch(request, user.id, db, None)
    return await _state(db, deps, admin=True)


@router.post("/{index_id}/use", response_model=SearchIndexState, dependencies=[require_admin])
async def use_search_index(
    request: Request, user: CurrentUser, db: DbDep, deps: Changing, index_id: uuid.UUID
) -> SearchIndexState:
    """Have search and "more like this" read this index: queries are put
    into words by its model and compared only with its vectors. Only a
    complete index that is taking new files can be switched to. Tags, shot
    descriptions and rooms are not changed; they keep the built-in model."""
    index = await _found(db, index_id)
    why = await _not_ready(db, deps, index, await search_index.counts(db, index.id))
    if why is not None:
        raise HTTPException(409, why)
    await _switch(request, user.id, db, index)
    return await _state(db, deps, admin=True)


TRY_HITS = 8


@router.post("/try", response_model=TryOut, dependencies=[require_admin])
async def try_search_index(db: DbDep, deps: DepsDep, body: TryIn) -> TryOut:
    """Try it on a sample: one search answered from one index (the
    built-in model's when none is named), with the measured time and
    memory. An index need not be complete to be tried; it answers from the
    frames it has. Search is not changed."""
    from framefound.api.v1 import search as search_api

    words = " ".join(body.words.split())
    if not words:
        raise HTTPException(422, "Type something to search for.")
    using = await search_space.current(db, deps.settings, deps.kinds)
    if body.index_id is None:
        space = search_space.built_in()
        probe = await search_index.counts(db, uuid.UUID(int=0))
        made = frames = probe.total
    else:
        index = await _found(db, body.index_id)
        found = await search_space.of_index(db, index, deps.settings, deps.kinds)
        if isinstance(found, str):
            raise HTTPException(409, NOTHING_YET if found == search_space.NOT_FINISHED else found)
        space = found
        if space.index_id != using.index_id:
            # Its model is loaded into the server for this: held to the
            # memory budget in force like any other.
            model = await search_index.model_of(db, index)
            config = await load_config(db)
            if model is not None:
                fits = schedule.decide(
                    registry.memory_gb(model), deps.now(), config.budgets(), paused=config.paused
                )
                if not fits.run:
                    raise HTTPException(409, fits.message)
        counted = await search_index.counts(db, index.id)
        made, frames = counted.tried - counted.unreadable, counted.total
    before = _peak_rss_gb()
    started = time.perf_counter()
    loaned = space.index_id is not None and space.index_id != using.index_id
    if loaned and space.index_id is not None:
        search_space._trying.add(space.index_id)
    try:
        try:
            await search_api._embed_query(words, space)
        except EmbeddingUnavailable as err:
            raise HTTPException(409, str(err)) from None
        worded = time.perf_counter()
        hits, status = await search_api._visual_search(db, words, None, TRY_HITS, None, space)
        done = time.perf_counter()
    finally:
        if loaned and space.index_id is not None:
            search_space._trying.discard(space.index_id)
            search_space.release(space.index_id)
    if status == "indexing":
        raise HTTPException(409, NOTHING_YET)
    if status != "ready":
        raise HTTPException(409, "This server could not run that search.")
    after = _peak_rss_gb()
    raised = None if before is None or after is None else round(after - before, 2)
    return TryOut(
        name=space.name,
        words=words,
        words_seconds=round(worded - started, 3),
        search_seconds=round(done - worded, 3),
        memory_gb=raised if raised else None,
        made=made,
        frames=frames,
        hits=hits,
    )
