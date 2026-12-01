"""Queue transcription again for audio that has no transcript.

    python -m framefound.ops.requeue_transcripts --library GELCO        # report
    python -m framefound.ops.requeue_transcripts --library GELCO \\
        --first '/Volumes/GELCO/*/2026/Interview/' --apply              # queue, that folder first

On a Mac install the same tool runs as `framefound ops requeue_transcripts …`.

The scanner's sweep (`_requeue_missing_transcripts`) re-queues audio that
was never heard, but it gives up on an asset after three queueings fail, so
one unreadable file cannot hold the queue for ever. When every run failed
for a reason that has since been fixed (the models-directory permissions in
2026-06; PyAV 19 removing an argument faster-whisper passes, 2026-12), the
whole backlog is past that limit and nothing comes back on its own. This is
the hand-run way back, and it ignores the failure count.

What it queues: assets with an audio track and no transcript row at all,
online, processed (`ready`), not a paired proxy, in an enabled library with
transcription on, and not being transcribed right now. An empty transcript
row is a clip that was heard and held no speech, so it is left alone (to
hear one again, use Reprocess on the asset).

A pattern is a folder glob with one `*` per path segment, matched without
regard to case against the file's full path, or against its path inside the
library when the pattern does not start with `/`. A file matches when it is
inside a folder the pattern names.

It will not queue while the transcribe queue still holds messages. Those
files are already waiting, and queueing them a second time is how a backlog
of duplicates starts.
"""

import argparse
import asyncio
import sys
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Job, Library, Transcript, catalogued
from framefound.scanner.__main__ import BROKER_REDELIVERY_AGE, _queue_busy

SAMPLE = 5
QUEUE = "transcribe"


@dataclass(frozen=True)
class Candidate:
    asset_id: uuid.UUID
    library: str
    path: PurePosixPath  # where the file is
    relative: PurePosixPath  # where it is inside its library


@dataclass
class Plan:
    queue: list[Candidate] = field(default_factory=list)  # in the order they go
    groups: list[tuple[str, int]] = field(default_factory=list)
    per_library: Counter[str] = field(default_factory=Counter)
    offline: int = 0
    not_ready: int = 0
    in_flight: int = 0
    over_limit: int = 0
    transcription_off: Counter[str] = field(default_factory=Counter)
    last_errors: Counter[str] = field(default_factory=Counter)


def inside(path: PurePosixPath, pattern: str) -> bool:
    """Whether `path` is in (or is) what `pattern` names, segment by segment."""
    want = PurePosixPath(pattern).parts
    have = path.parts
    return len(have) >= len(want) and all(
        fnmatchcase(h.lower(), w.lower()) for h, w in zip(have, want, strict=False)
    )


def matches(candidate: Candidate, pattern: str) -> bool:
    return inside(candidate.path if pattern.startswith("/") else candidate.relative, pattern)


def order(
    candidates: Sequence[Candidate], first: Sequence[str]
) -> tuple[list[Candidate], list[tuple[str, int]]]:
    """Matches of each `first` pattern in turn, then everything else; by path
    within each. Celery's Redis queue is first in, first out."""
    buckets: list[list[Candidate]] = [[] for _ in range(len(first) + 1)]
    for candidate in sorted(candidates, key=lambda c: str(c.path)):
        at = next((i for i, p in enumerate(first) if matches(candidate, p)), len(first))
        buckets[at].append(candidate)
    labels = [*first, "everything else"] if first else ["all"]
    groups = [(label, len(b)) for label, b in zip(labels, buckets, strict=True) if b]
    return [c for b in buckets for c in b], groups


def _summary(error: str | None) -> str:
    lines = (error or "").strip().splitlines()
    return lines[0][:120] if lines else "no error recorded"


async def plan(
    db: AsyncSession,
    *,
    library_name: str | None = None,
    media: str = "any",
    first: Sequence[str] = (),
    only: Sequence[str] = (),
    limit: int | None = None,
) -> Plan:
    if library_name is not None:
        known = await db.execute(select(Library.id).where(Library.name == library_name))
        if known.first() is None:
            raise SystemExit(f"No library called {library_name!r}")

    unheard = (
        select(
            Asset.id,
            Asset.relative_path,
            Asset.availability,
            Asset.processing_status,
            Library.name,
            Library.root_path,
            Library.transcribe_enabled,
        )
        .join(Library, Library.id == Asset.library_id)
        .where(
            Library.enabled.is_(True),
            catalogued(),
            or_(Asset.media_type == "audio", Asset.audio_codec.is_not(None)),
            Asset.id.not_in(select(Transcript.asset_id)),
        )
    )
    if library_name is not None:
        unheard = unheard.where(Library.name == library_name)
    if media != "any":
        unheard = unheard.where(Asset.media_type == media)

    # The sweep's own test for "being transcribed now" (see BROKER_REDELIVERY_AGE).
    in_flight = set(
        (
            await db.execute(
                select(Job.asset_id).where(
                    Job.task_name == "transcribe_asset",
                    Job.status.in_(("running", "abandoned")),
                    Job.started_at > datetime.now(UTC) - BROKER_REDELIVERY_AGE,
                )
            )
        )
        .scalars()
        .all()
    )

    result = Plan()
    candidates: list[Candidate] = []
    for asset_id, rel, availability, status, lib, root, transcribe_on in await db.execute(unheard):
        relative = PurePosixPath(rel)
        candidate = Candidate(asset_id, lib, PurePosixPath(root) / relative, relative)
        if only and not any(matches(candidate, p) for p in only):
            continue
        if not transcribe_on:
            result.transcription_off[lib] += 1
        elif availability != "online":
            result.offline += 1
        elif status != "ready":
            # Still in the pipeline, which queues transcription at its end.
            result.not_ready += 1
        elif asset_id in in_flight:
            result.in_flight += 1
        else:
            candidates.append(candidate)

    queue, result.groups = order(candidates, first)
    if limit is not None and len(queue) > limit:
        result.over_limit = len(queue) - limit
        queue = queue[:limit]
    result.queue = queue
    result.per_library = Counter(c.library for c in queue)

    # Why each one failed last time: shows whether this is the backlog of a
    # fault now fixed, or files that will fail again.
    chosen = {c.asset_id for c in queue}
    latest: dict[uuid.UUID, str | None] = {}
    failures = await db.execute(
        select(Job.asset_id, Job.error)
        .where(
            Job.task_name == "transcribe_asset",
            Job.status == "failed",
            Job.asset_id.in_(unheard.with_only_columns(Asset.id)),
        )
        .order_by(Job.started_at)
    )
    for failed_id, error in failures:
        if failed_id is not None and failed_id in chosen:
            latest[failed_id] = error
    result.last_errors = Counter(_summary(e) for e in latest.values())
    never_tried = len(chosen) - len(latest)
    if never_tried:
        result.last_errors["never tried"] = never_tried
    return result


def describe(p: Plan, first: Sequence[str]) -> str:
    lines = [f"To queue: {len(p.queue)}"]
    for lib, n in sorted(p.per_library.items()):
        lines.append(f"  {lib}: {n}")
    if first and p.groups:
        lines.append("In this order:")
        for i, (label, n) in enumerate(p.groups, 1):
            lines.append(f"  {i}. {label}: {n}")
    if p.over_limit:
        lines.append(f"  (and {p.over_limit} more past --limit, left for another run)")
    left = [
        (p.offline, "offline"),
        (p.not_ready, "not processed yet (the pipeline queues these itself)"),
        (p.in_flight, "being transcribed now"),
    ]
    if any(n for n, _ in left):
        lines.append("Left alone: " + ", ".join(f"{n} {why}" for n, why in left if n))
    for lib, n in sorted(p.transcription_off.items()):
        lines.append(f"Transcription is off for {lib}: {n} file(s) not counted")
    if p.last_errors:
        lines.append("Their last failure:")
        for error, n in p.last_errors.most_common(5):
            lines.append(f"  {n:>6}  {error}")
    if p.queue:
        lines.append("First in line:")
        lines.extend(f"  {c.path}" for c in p.queue[:SAMPLE])
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m framefound.ops.requeue_transcripts")
    parser.add_argument("--library", help="Only this library (by name)")
    parser.add_argument(
        "--media", choices=("any", "video", "audio"), default="any", help="Default: any"
    )
    parser.add_argument(
        "--first",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Queue files in folders matching this first (repeatable, in order)",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="PATTERN",
        help="Only files in folders matching this (repeatable)",
    )
    parser.add_argument("--limit", type=int, help="Queue at most this many")
    parser.add_argument("--apply", action="store_true", help="Queue them (default: report)")
    args = parser.parse_args(argv)

    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            p = await plan(
                db,
                library_name=args.library,
                media=args.media,
                first=args.first,
                only=args.only,
                limit=args.limit,
            )
            print(describe(p, args.first))
            if not args.apply:
                print(f"\nDry run: {len(p.queue)} to queue. Re-run with --apply to queue them.")
                return 0
            if not p.queue:
                print("\nNothing to queue.")
                return 0
            if await _queue_busy(QUEUE):
                print(
                    "\nNot queued: the transcribe queue still holds messages, or the queue "
                    "could not be reached. Those files are already waiting; run this again "
                    "once it is empty (Manage > Processing)."
                )
                return 1
            from framefound.processing.tasks import transcribe_asset

            for candidate in p.queue:
                transcribe_asset.delay(str(candidate.asset_id))
            db.add(
                AuditLog(
                    event="transcripts.requeued",
                    detail={
                        "queued": len(p.queue),
                        "libraries": dict(p.per_library),
                        "first": list(args.first),
                        "only": list(args.only),
                    },
                )
            )
            await db.commit()
        print(f"\nQueued {len(p.queue)} file(s) for transcription.")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
