"""A second search index, filled beside the one search reads (ADR-0028).

Vectors from two models cannot be compared, so a newer search model cannot
take over one frame at a time. Its vectors are made in a table of their own
(`frame_vectors`), in the background, for every frame search covers now.
Search goes on reading `frames.embedding` throughout: nothing here changes
what a search returns. Switching to a complete index is a later step.

- An index is one row of `search_indexes` for one installed search model.
- "Complete" is counted, never stored: every frame that has a vector in the
  column search reads has a row here. A frame whose picture cannot be read
  gets a row with no vector, so it is tried once and the index can still be
  complete; the page says how many.
- While an index is `filling`, new frames are added as they arrive: the
  processing pipeline asks for a top-up after it embeds a file (`top_up`).
  A `stopped` index is kept as it is.
- The model shares the Mac's memory with the Looker and the Editor: the
  fill is a job in the local AI lane and stops between batches when the
  budget in force no longer fits it, to go on when it does.
"""

import asyncio
import contextlib
import functools
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framefound.ai import embeddings
from framefound.config import Settings
from framefound.db.models import Frame, FrameVector, LocalAiJob, LocalModel, SearchIndex

KIND = "search_fill"
FILLING = "filling"
STOPPED = "stopped"
# Frames prepared between two looks at the budget and at Cancel.
BATCH = 64

NO_SUCH_INDEX = "That search index is not there any more."
MODEL_REMOVED = (
    "The model that fills this index has been removed. Add it again under Add a model "
    "(the same build) to go on; the vectors made so far are kept."
)
NOT_A_SEARCH_MODEL = "That is not an installed search model."
ALREADY = "A second index for this model is already there."
NOTHING_TO_FILL = (
    "No file has a frame prepared for search yet, so there is nothing to make a second index of."
)


class FillFailed(RuntimeError):
    """The fill cannot go on, as a sentence for the page."""


class _Halted(Exception):
    """The fill was stopped while a batch was being prepared."""


def name_of(index: SearchIndex) -> str:
    return f"{index.repo_id}@{index.revision[:7]}"


def subject(index_id: uuid.UUID) -> str:
    """The job's subject: one fill of one index at a time."""
    return f"search-index:{index_id}"


@dataclass(frozen=True)
class Counts:
    # Frames search covers now: those with a vector in the column it reads.
    total: int
    # Of those, the ones this index has a row for (a vector, or a mark that
    # the picture could not be read).
    tried: int
    unreadable: int

    @property
    def behind(self) -> int:
        return max(0, self.total - self.tried)

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.behind == 0


def _covered() -> Any:
    return Frame.embedding.is_not(None)


async def counts(db: AsyncSession, index_id: uuid.UUID) -> Counts:
    total = await db.scalar(select(func.count()).select_from(Frame).where(_covered())) or 0
    rows = (
        select(func.count())
        .select_from(FrameVector)
        .join(Frame, Frame.id == FrameVector.frame_id)
        .where(FrameVector.search_index_id == index_id, _covered())
    )
    tried = await db.scalar(rows) or 0
    unreadable = await db.scalar(rows.where(FrameVector.vector.is_(None))) or 0
    return Counts(total, tried, unreadable)


async def missing(
    db: AsyncSession, index_id: uuid.UUID, limit: int = BATCH
) -> list[tuple[uuid.UUID, str]]:
    """The next frames this index has no row for, in a fixed order."""
    have = exists().where(FrameVector.frame_id == Frame.id, FrameVector.search_index_id == index_id)
    rows = await db.execute(
        select(Frame.id, Frame.relative_path)
        .where(_covered(), ~have)
        .order_by(Frame.id)
        .limit(limit)
    )
    return [(row[0], row[1]) for row in rows.all()]


async def estimate(db: AsyncSession, name: str, frames: int) -> tuple[float | None, int | None]:
    """How long filling would take and how large it would be, from the
    newest comparison that measured this model; (None, None) when none did."""
    result = await db.scalar(
        select(LocalAiJob.result)
        .where(LocalAiJob.kind == "search_compare", LocalAiJob.state == "done")
        .order_by(LocalAiJob.created_at.desc())
        .limit(1)
    )
    models = result.get("models") if isinstance(result, dict) else None
    for row in models if isinstance(models, list) else []:
        if not isinstance(row, dict) or row.get("name") != name:
            continue
        each, size = row.get("per_thousand_seconds"), row.get("dimensions")
        return (
            frames / 1000 * each if isinstance(each, (int, float)) else None,
            frames * size * 4 if isinstance(size, int) else None,
        )
    return None, None


async def begin(db: AsyncSession, model: LocalModel, *, user_id: uuid.UUID | None) -> SearchIndex:
    """The index for this model, made if it is not there. Flushes; the
    caller commits."""
    taken = await db.scalar(
        select(SearchIndex).where(
            SearchIndex.repo_id == model.repo_id, SearchIndex.revision == model.revision
        )
    )
    if taken is not None:
        raise FillFailed(ALREADY)
    total = await db.scalar(select(func.count()).select_from(Frame).where(_covered())) or 0
    if total == 0:
        raise FillFailed(NOTHING_TO_FILL)
    index = SearchIndex(
        model_id=model.id,
        repo_id=model.repo_id,
        revision=model.revision,
        state=FILLING,
        requested_by=user_id,
    )
    index.estimate_seconds, index.estimate_bytes = await estimate(db, name_of(index), total)
    db.add(index)
    await db.flush()
    return index


async def model_of(db: AsyncSession, index: SearchIndex) -> LocalModel | None:
    """The installed model that fills this index, or None when it has been
    removed. A model removed and added again is a new row with a new id:
    the index knows its build (maker's name and revision), so it is joined
    to that row again here. The caller commits."""
    from framefound.local_models import registry
    from framefound.local_models.kinds import OnnxSearch

    held = None if index.model_id is None else await db.get(LocalModel, index.model_id)
    if held is not None:
        return held
    again = await db.scalar(
        select(LocalModel)
        .where(
            LocalModel.repo_id == index.repo_id,
            LocalModel.revision == index.revision,
            LocalModel.runtime == OnnxSearch.name,
            LocalModel.state == registry.INSTALLED,
        )
        .limit(1)
    )
    if again is not None:
        index.model_id = again.id
    return again


async def filling(db: AsyncSession) -> Sequence[SearchIndex]:
    """The indexes that take new frames as they arrive."""
    return (
        await db.scalars(
            select(SearchIndex).where(SearchIndex.state == FILLING).order_by(SearchIndex.created_at)
        )
    ).all()


def _prepare(
    provider: Any,
    batch: Sequence[tuple[uuid.UUID, str]],
    data_dir: Path,
    halt: threading.Event,
) -> tuple[list[tuple[uuid.UUID, list[float] | None]], float]:
    """One batch, in a thread: each frame's vector, or None for a picture
    that is gone or cannot be read. A model that refuses what it is fed
    raises: that is not one picture's fault."""
    made: list[tuple[uuid.UUID, list[float] | None]] = []
    began = time.perf_counter()
    for frame_id, relative in batch:
        if halt.is_set():
            raise _Halted
        picture = data_dir / relative
        if not picture.is_file():
            made.append((frame_id, None))
            continue
        try:
            made.append((frame_id, provider.embed_image(picture).vector))
        except embeddings.PictureUnreadable:
            made.append((frame_id, None))
    return made, time.perf_counter() - began


async def _in_thread[T](work: Callable[[], T], halt: threading.Event) -> T:
    """Run it in a thread. A thread cannot be interrupted: when this is
    cancelled the thread is told through `halt` and waited for, so the
    model is not released under it."""
    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        halt.set()
        with contextlib.suppress(BaseException):
            await running
        raise


async def fill(
    factory: async_sessionmaker[AsyncSession],
    index_id: uuid.UUID,
    provider: Any,
    settings: Settings,
    *,
    now: Callable[[], datetime],
    said: Callable[[int, int, str], Coroutine[Any, Any, None]] | None = None,
    between: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Make a vector for every frame the index lacks, a batch at a time,
    saving after each: stopping loses at most one batch. `between` is
    awaited before every batch and raises to stop the fill (the budget no
    longer fits, something more urgent is waiting); so does `said`
    (Cancel). `FillFailed` when the model will not run."""
    halt = threading.Event()
    made_now = 0
    try:
        try:
            await _in_thread(provider.load, halt)
        except embeddings.EmbeddingUnavailable as err:
            raise FillFailed(str(err)) from None
        while True:
            async with factory() as db:
                index = await db.get(SearchIndex, index_id)
                if index is None:
                    raise FillFailed(NO_SUCH_INDEX)
                if index.state != FILLING:
                    break
                found = await counts(db, index_id)
                batch = await missing(db, index_id, BATCH)
                name = name_of(index)
            if said is not None:
                await said(found.tried, found.total, f"{name}: {found.tried:,} of {found.total:,}")
            if not batch:
                break
            if between is not None:
                await between()
            try:
                made, seconds = await _in_thread(
                    functools.partial(_prepare, provider, batch, settings.data_dir, halt), halt
                )
            except embeddings.EmbeddingUnavailable as err:
                raise FillFailed(str(err)) from None
            await _keep(factory, index_id, made, seconds)
            made_now += len(made)
        async with factory() as db:
            found = await counts(db, index_id)
            index = await db.get(SearchIndex, index_id)
            dimensions = None if index is None else index.dimensions
            if found.complete:
                await db.execute(
                    update(SearchIndex).where(SearchIndex.id == index_id).values(complete_at=now())
                )
                await db.commit()
        if found.complete and dimensions:
            # What makes it quick to search (PostgreSQL). Made once, here,
            # so that switching search to this index is instant.
            from framefound.ai import search_space

            async with factory() as db:
                wanted = not await search_space.ann_ready(db, index_id)
            if wanted:
                if said is not None:
                    await said(found.tried, found.total, "Making it quick to search")
                try:
                    await search_space.build_ann(factory, index_id, dimensions)
                except Exception as err:
                    raise FillFailed(
                        "Every frame has a vector, but the index that makes them quick to "
                        f"search could not be made: {str(err).splitlines()[0][:200]}"
                    ) from err
    finally:
        halt.set()
        if hasattr(provider, "release"):
            provider.release()
    return {
        "kind": KIND,
        "index_id": str(index_id),
        "frames": found.total,
        "made": found.tried - found.unreadable,
        "unreadable": found.unreadable,
        "made_now": made_now,
        "complete": found.complete,
    }


async def _keep(
    factory: async_sessionmaker[AsyncSession],
    index_id: uuid.UUID,
    made: Sequence[tuple[uuid.UUID, list[float] | None]],
    seconds: float,
) -> None:
    """Save one batch. A frame deleted while it was being prepared is left
    out; so is one that somehow has a row already."""
    if not made:
        return
    ids = [frame_id for frame_id, _vector in made]
    async with factory() as db:
        index = await db.get(SearchIndex, index_id)
        if index is None:
            return
        there = set((await db.scalars(select(Frame.id).where(Frame.id.in_(ids)))).all())
        have = set(
            (
                await db.scalars(
                    select(FrameVector.frame_id).where(
                        FrameVector.search_index_id == index_id, FrameVector.frame_id.in_(ids)
                    )
                )
            ).all()
        )
        for frame_id, vector in made:
            if frame_id not in there or frame_id in have:
                continue
            if vector is not None:
                if index.dimensions is None:
                    index.dimensions = len(vector)
                elif len(vector) != index.dimensions:
                    raise FillFailed(
                        "The model's vectors changed length part way through, so this index "
                        "cannot be gone on with."
                    )
            db.add(FrameVector(search_index_id=index_id, frame_id=frame_id, vector=vector))
        index.seconds_spent = (index.seconds_spent or 0.0) + seconds
        await db.commit()


PRIORITY = 8  # behind everything a person is waiting for


async def top_up(db: AsyncSession, settings: Settings) -> int:
    """New frames have a vector in the column search reads: make sure a
    fill is waiting for every index that takes new frames. Called by the
    processing pipeline after it embeds a file. It commits and wakes the
    lane; it returns how many fills it asked for."""
    # Imported here: the handlers register the job kind, and the pipeline's
    # worker has no other reason to load them.
    from framefound.local_models import handlers as _handlers  # noqa: F401
    from framefound.local_models import jobs
    from framefound.processing import local_ai_tasks

    asked = 0
    for index in await filling(db):
        model = await model_of(db, index)
        if model is None:
            continue
        ahead = set(
            (
                await db.scalars(
                    select(LocalAiJob.state).where(
                        LocalAiJob.kind == KIND,
                        LocalAiJob.subject == subject(index.id),
                        LocalAiJob.state.in_(jobs.ACTIVE),
                    )
                )
            ).all()
        )
        if ahead - {"running"}:
            continue  # one has not started yet: it will find the new frames
        # None, or one that is running. A running fill may already have
        # looked for frames for the last time, so it is not relied on: one
        # more is queued behind it. At most one runs and one waits.
        await jobs.create(
            db,
            KIND,
            subject=subject(index.id),
            model_id=model.id,
            payload={"index_id": str(index.id)},
            priority=PRIORITY,
            unique=False,
        )
        asked += 1
    # Also when nothing was asked for: an index may have been joined to its
    # model again above.
    await db.commit()
    if asked:
        await asyncio.to_thread(local_ai_tasks.wake, settings)
    return asked
