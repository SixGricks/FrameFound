"""Redo transcripts with the engine and model now chosen (ADR-0027).

A library transcribed by an older model keeps those transcripts until
somebody asks for them to be made again. That is asked for on the AI models
page, in two steps: a report (how many clips, how many hours of sound, how
long it should take, what is left alone), then "Redo them overnight".

What is redone: transcripts written by anything other than what tonight's
settings would write. Left alone: transcripts that came from a subtitle
file, clips whose source is offline, libraries with transcription off, and
transcripts corrected by hand unless the owner includes them.

The job itself listens to nothing. Inside the overnight window, and only
while the transcription queue is empty, it hands the transcription worker a
few clips at a time, each marked with the model it must be written by: a
clip the worker would give to another engine (the graphics chip is busy,
local AI is paused) is left as it is and tried again later. The old
transcript is replaced only when the new one is saved, with its version
raised. A clip that fails keeps its old transcript and is not tried again
by this run.
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import speech_engine
from framefound.config import Settings
from framefound.db.models import Asset, Job, Library, LocalAiJob, Transcript, catalogued
from framefound.local_models import schedule

KIND = "speech_redo"
SUBJECT = "transcripts"
# Clips handed to the transcription worker at a time. Small on purpose: a
# new clip that arrives overnight waits behind at most this many.
BATCH = 10
# How long before the job looks again.
TICK = timedelta(minutes=5)
# A clip the worker took this many times without a new transcript is left.
MOST_TURNS = 3
# A worker's row still "running" after this long is a worker that died.
IN_FLIGHT = timedelta(hours=12)
# The history row the worker writes when it leaves a redo for another turn
# (processing/tasks.py writes the same name).
REDO_LEFT = "transcribe_asset.redo_left"


@dataclass
class Report:
    written_by: str  # what a redone transcript would carry
    engine: str
    reason: str
    clips: int = 0
    audio_seconds: float = 0.0
    # Hours it should take, from the newest try of that engine; None: no try yet.
    estimated_seconds: float | None = None
    already: int = 0  # written by this model already
    corrected: int = 0  # corrected by hand, and not included
    sidecar: int = 0  # from a subtitle file
    offline: int = 0
    libraries: Counter[str] = field(default_factory=Counter)
    ids: list[uuid.UUID] = field(default_factory=list)  # by path, the order they go

    def out(self) -> dict[str, Any]:
        return {
            "written_by": self.written_by,
            "engine": self.engine,
            "reason": self.reason,
            "clips": self.clips,
            "audio_seconds": round(self.audio_seconds, 1),
            "estimated_seconds": None
            if self.estimated_seconds is None
            else round(self.estimated_seconds, 1),
            "already": self.already,
            "corrected": self.corrected,
            "sidecar": self.sidecar,
            "offline": self.offline,
            "libraries": [
                {"name": name, "clips": clips} for name, clips in sorted(self.libraries.items())
            ],
        }


def tonight(now: datetime, budgets: schedule.Budgets) -> datetime:
    """A moment inside the next overnight window: now, when it is open or
    there is none."""
    if not schedule.has_window(budgets) or schedule.is_overnight(now, budgets):
        return now
    return schedule.next_change(now, budgets) + timedelta(minutes=1)


async def target(
    db: AsyncSession, settings: Settings, at: datetime, **where: Any
) -> speech_engine.Choice:
    """The engine a file would be given at that moment. The model server is
    not asked what it holds: nobody knows now what it will hold tonight."""
    return await speech_engine.decide(db, settings, now=at, ask_server=False, **where)


async def _speed(db: AsyncSession, written_by: str) -> float | None:
    """Seconds of sound heard per second, from the newest finished try that
    this model wrote."""
    tries = await db.execute(
        select(LocalAiJob.result)
        .where(LocalAiJob.kind.in_(("speech_test", "test")), LocalAiJob.state == "done")
        .order_by(LocalAiJob.created_at.desc())
        .limit(20)
    )
    for (result,) in tries:
        if not isinstance(result, dict) or result.get("written_by") != written_by:
            continue
        heard, took = result.get("audio_seconds"), result.get("seconds")
        if isinstance(heard, int | float) and isinstance(took, int | float) and took > 0 < heard:
            return float(heard) / float(took)
    return None


async def report(
    db: AsyncSession,
    written_by: str,
    *,
    engine: str = "",
    reason: str = "",
    library_id: uuid.UUID | None = None,
    include_corrected: bool = False,
    before: datetime | None = None,
) -> Report:
    """What a redo that writes `written_by` would do. `before`: only
    transcripts made before then (a run in progress asks what is left)."""
    name = written_by
    found = Report(written_by=name, engine=engine, reason=reason)
    rows = (
        select(
            Asset.id,
            Asset.duration_s,
            Asset.availability,
            Transcript.model_name,
            Transcript.corrected_at,
            Library.name,
        )
        .join(Transcript, Transcript.asset_id == Asset.id)
        .join(Library, Library.id == Asset.library_id)
        .where(catalogued(), Library.enabled.is_(True), Library.transcribe_enabled.is_(True))
        .order_by(Library.name, Asset.relative_path)
    )
    if library_id is not None:
        rows = rows.where(Asset.library_id == library_id)
    if before is not None:
        rows = rows.where(Transcript.processed_at < before)
    for asset_id, duration, availability, model_name, corrected_at, library in await db.execute(
        rows
    ):
        if model_name.startswith("sidecar/"):
            found.sidecar += 1
        elif model_name == name:
            found.already += 1
        elif corrected_at is not None and not include_corrected:
            found.corrected += 1
        elif availability != "online":
            found.offline += 1
        else:
            found.clips += 1
            found.audio_seconds += float(duration or 0.0)
            found.libraries[library] += 1
            found.ids.append(asset_id)
    speed = await _speed(db, name)
    if speed is not None and found.audio_seconds > 0:
        found.estimated_seconds = found.audio_seconds / speed
    return found


@dataclass(frozen=True)
class Turns:
    """What the transcription worker has done with this run's clips so far."""

    given_up: frozenset[uuid.UUID]  # failed, or taken MOST_TURNS times in vain
    in_flight: frozenset[uuid.UUID]


async def turns(db: AsyncSession, since: datetime, now: datetime) -> Turns:
    counted = await db.execute(
        select(Job.asset_id, Job.status, func.count(), func.max(Job.started_at))
        .where(Job.task_name == "transcribe_asset", Job.started_at >= since)
        .group_by(Job.asset_id, Job.status)
    )
    # Deliveries that left the clip because another engine had the turn: the
    # worker says so in a row of its own, and those are not the clip's turns.
    deferred: Counter[uuid.UUID] = Counter()
    for asset_id, count in await db.execute(
        select(Job.asset_id, func.count())
        .where(Job.task_name == REDO_LEFT, Job.started_at >= since)
        .group_by(Job.asset_id)
    ):
        if asset_id is not None:
            deferred[asset_id] = count
    taken: Counter[uuid.UUID] = Counter()
    failed: set[uuid.UUID] = set()
    running: set[uuid.UUID] = set()
    for asset_id, status, count, newest in counted:
        if asset_id is None:
            continue
        if status == "failed":
            failed.add(asset_id)
        elif status in ("running", "abandoned"):
            started = newest if newest.tzinfo is not None else newest.replace(tzinfo=UTC)
            if started > now - IN_FLIGHT:
                running.add(asset_id)
                continue
        taken[asset_id] += count
    given_up = failed | {
        asset_id for asset_id, n in taken.items() if n - deferred[asset_id] >= MOST_TURNS
    }
    return Turns(frozenset(given_up), frozenset(running - given_up))


async def redone(
    db: AsyncSession, since: datetime, written_by: str, library_id: uuid.UUID | None
) -> int:
    """Transcripts this model has made again since the run began."""
    count = (
        select(func.count())
        .select_from(Transcript)
        .join(Asset, Asset.id == Transcript.asset_id)
        .where(
            Transcript.processed_at >= since,
            Transcript.version > 1,
            Transcript.model_name == written_by,
        )
    )
    if library_id is not None:
        count = count.where(Asset.library_id == library_id)
    return int((await db.execute(count)).scalar_one())


async def queue_busy() -> bool:
    """Does the transcription queue still hold clips? Unknown counts as yes."""
    from framefound.scanner.__main__ import _queue_busy

    return await _queue_busy("transcribe")


def hand_over(asset_id: uuid.UUID, written_by: str, include_corrected: bool) -> None:
    """Give one clip to the transcription worker, to be written by that model."""
    from framefound.processing.tasks import transcribe_asset

    transcribe_asset.apply_async(
        args=[str(asset_id)],
        kwargs={"redo": {"written_by": written_by, "include_corrected": include_corrected}},
    )
