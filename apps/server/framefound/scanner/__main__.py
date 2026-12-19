"""Scanner service: watches libraries, runs queued and scheduled scans.

Loop responsibilities:
1. Claim and execute pending scans (created by the API or by schedules).
2. Create scheduled scans when a library's interval has elapsed.
3. Maintain watchdog observers for watcher-enabled libraries and process
   stability-gated candidates they surface.
4. List each library's hot folders every few minutes and offer what is new
   to the same stability gate (hot.py): the watcher cannot be relied on to
   hear what another computer copies onto a network share, and the next
   scheduled scan can be hours away.
5. Confirm departures — paths a watchdog event claims are gone — and flag the
   assets behind them `missing` once a stat agrees.
6. Re-queue work that failed and was never looked at again — including
   visual stages (thumbnails, frames, vectors) an asset never got.
7. Keep table statistics fresh, so bulk inserts do not quietly cost the
   query planner its indexes.
"""

import asyncio
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import structlog
from sqlalchemy import exists, func, or_, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.config import get_settings
from framefound.db.engine import session_factory
from framefound.db.models import Asset, Derivative, Face, Frame, Job, Library, Scan, Transcript
from framefound.logging import configure_logging
from framefound.media import folders
from framefound.scanner import scan as scan_engine
from framefound.scanner.hot import HotFolders
from framefound.scanner.proxies import is_proxy_path
from framefound.scanner.proxies import reconcile as reconcile_proxies
from framefound.scanner.stability import is_file_stable
from framefound.scanner.watcher import Candidate, WatchQueue, start_observer
from framefound.storage.reachability import unreachable_reason

log = structlog.get_logger()

POLL_SECONDS = 5.0
WATCH_MIN_AGE_SECONDS = 10.0
# Departures wait far longer than arrivals. Applications that save by
# replacing a file emit delete-then-create within a second or two, and a
# network mount can blink; a minute of patience costs nothing and avoids
# flapping assets between `online` and `missing`.
DEPART_MIN_AGE_SECONDS = 60.0
# Transcription is the slowest stage by far, so the sweep hands over a
# small batch and lets the next pass carry on rather than filling the
# queue with hours of work at once.
TRANSCRIBE_BATCH = 25
# After this many queueings fail an asset is left alone. A file ffmpeg cannot
# open will never succeed, and retrying it forever starves everything else.
MAX_TRANSCRIBE_ATTEMPTS = 3
# What one queueing writes: the first try plus Celery's retries, each its own
# failed Job row. Counting rows against the queueing limit meant a single bad
# moment (the 555-job models-directory incident) used up all three turns and
# the asset was never transcribed.
TRANSCRIBE_ROWS_PER_ATTEMPT = 3
# The broker's visibility timeout (celery_app.py; a test holds the two
# equal). A run killed with its worker container — any deploy: docker stop
# SIGKILLs after 10 s, and Celery's warm shutdown waits rather than
# requeueing — leaves its message unacked, and Redis puts it back only after
# this long. Until then the clip is the broker's to redeliver. The sweep
# used to queue it again once the reaper called the row dead at six hours,
# and the broker's copy came back at twelve: the file was heard twice.
BROKER_REDELIVERY_AGE = timedelta(hours=12)
# model_name on the empty rows migration 0027 wrote for clips the old code
# heard nothing in. Many were not silent: the old filter dropped any cue
# with one doubtful signal (an auctioneer over a generator) and only audio
# stream 0 was decoded (a lav on stream 2 of an MXF). The sweep hears each
# once more; the re-run replaces the row, so it drops out after one turn.
LEGACY_NO_SPEECH_MODEL = "legacy/no-speech"
# Clustering one or two loose faces produces noise, not people. Waiting for
# a handful means the first groups the operator sees are worth naming.
MIN_FACES_TO_CLUSTER = 4
# Visual repair hands over this many assets per stage per pass.
VISUALS_BATCH = 100
# Tries per stage per asset. A file no decoder can read stays unreadable, and
# a video retry decodes off the share for a minute or more.
MAX_VISUAL_ATTEMPTS = 4
# The ordinary pipeline gets this long before an asset counts as stranded.
VISUALS_GRACE = timedelta(hours=1)
# The visual repair sweep scans the whole assets table three times and
# probes frames and derivatives per candidate. Every five minutes it was the
# largest single consumer of the database (187 million index probes in ten
# weeks, production 2026-10) for a race that VISUALS_GRACE already keeps an
# hour away; half an hour loses nothing.
VISUALS_SWEEP_EVERY_S = 1800.0
# How soon a library whose last scan failed is checked for having come back.
RECOVERY_RETRY = timedelta(minutes=5)


def _make_enqueue() -> scan_engine.Enqueue:
    try:
        from framefound.processing.tasks import extract_metadata

        def enqueue(asset_id: uuid.UUID) -> None:
            try:
                extract_metadata.delay(str(asset_id))
            except Exception:
                # Queue down: asset stays `pending`; the requeue pass retries.
                log.warning("scanner.enqueue_failed", asset_id=str(asset_id))

        return enqueue
    except Exception:  # pragma: no cover - celery not installed (dev)
        log.warning("scanner.queue_unavailable")
        return lambda asset_id: None


# What a scan's row says when it stopped on an error (`_run_pending_scans`).
# processing_status and the Libraries page show it as it is, so the next step
# comes first and the error's own words last, where the column may cut them.
SCAN_CRASHED = (
    "The scan stopped on an error before it finished. What it had already catalogued "
    "is kept. Scan again to carry on. The error: "
)
SCAN_ABANDONED = (
    "The scan stopped before it finished, and the reason could not be saved at the "
    "time (the scanner's log has it). What it had already catalogued is kept. Scan "
    "again to carry on."
)
# How much of an error's own words go into the row.
SCAN_ERROR_CHARS = 200


def _watch_what_a_scan_leaves(
    queue: WatchQueue, library_id: uuid.UUID, root: Path
) -> scan_engine.Deferred:
    """What a scan is given for the files it finds too fresh to take in: each
    goes into the watch queue, which looks again every few seconds and
    catalogues it once it has stopped changing. A scan looks once; a folder
    scan asked for a minute after a copy used to count the newest files as
    deferred and leave them for the next scheduled scan, hours later.

    Plain values only: the function is called from a thread (`offer` stats
    and opens the file), where the session's rows must not be touched."""

    def deferred(rel: str) -> None:
        queue.offer(library_id, root, str(root / rel))

    return deferred


async def _run_pending_scans(
    db: AsyncSession,
    enqueue: scan_engine.Enqueue,
    between_batches: scan_engine.BetweenBatches | None = None,
    queue: WatchQueue | None = None,
) -> None:
    # Oldest first: more than one can wait for a library now that a folder
    # can be scanned by itself (the MCP `scan` tool, Scan now with a folder).
    waiting = (
        await db.execute(
            select(Scan.id, Scan.status)
            .where(Scan.status.in_(("pending", "running")))
            .order_by(Scan.created_at)
        )
    ).all()
    for scan_id, was in waiting:
        # Read again at its turn. The scan before it may have run for hours,
        # and this one been cancelled meanwhile; or failed and been rolled
        # back, which leaves every row the session holds to be read again.
        queued_scan = await db.get(Scan, scan_id, populate_existing=True)
        if queued_scan is None or queued_scan.status != was:
            continue
        if was == "running":
            # This loop runs every scan, one at a time, and it is not inside
            # one now. A row that said "running" before this pass began is a
            # scan that died where its failure could not be written down
            # either (the database had gone away). Nothing else would ever
            # close it, and it holds up its library as long as it stands.
            log.error("scan.abandoned", scan_id=str(scan_id), folder=queued_scan.folder)
            await scan_engine._fail(db, queued_scan, SCAN_ABANDONED)
            continue
        library = await db.get(Library, queued_scan.library_id)
        if library is None or not library.enabled:
            queued_scan.status = "cancelled"
            continue
        name, folder = library.name, queued_scan.folder
        deferred = (
            _watch_what_a_scan_leaves(queue, library.id, Path(library.root_path))
            if queue is not None
            else None
        )
        log.info("scan.starting", library=name, folder=folder)
        try:
            await scan_engine.run_scan(
                db,
                queued_scan,
                library,
                enqueue,
                between_batches=between_batches,
                deferred=deferred,
            )
        except Exception as err:
            # Whatever went wrong, the row must not be left "running". Only a
            # restart of the scanner resets one, and until then the library's
            # schedule, Scan now and the scan tool all answer that a scan is
            # under way. Batches already saved stay saved; a scan is safe to
            # run again from the top.
            log.error("scan.crashed", library=name, folder=folder, exc_info=True)
            await db.rollback()
            await db.refresh(queued_scan)
            if queued_scan.status in scan_engine.ACTIVE_STATUSES:
                detail = " ".join(f"{type(err).__name__}: {err}".split())
                await scan_engine._fail(db, queued_scan, SCAN_CRASHED + detail[:SCAN_ERROR_CHARS])
    await db.commit()


def _utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=UTC)


async def _requeue_interrupted_scans(db: AsyncSession) -> None:
    """Put scans the scanner was in the middle of when it stopped back in the queue.

    There is one scanner, so a scan still marked `running` at startup is one
    whose process died under it — a deploy, a reboot. Left as it was, it
    blocked every later scan of its library for good: scheduled scans and the
    Scan now button both refuse to start while one is "running". A scan is a
    series of restart-safe upserts, so running it again from the top is
    correct, and its counters start over with it.
    """
    result = await db.execute(
        update(Scan)
        .where(Scan.status == "running")
        .values(
            status="pending",
            started_at=None,
            files_seen=0,
            files_new=0,
            files_changed=0,
            files_moved=0,
            files_missing=0,
            files_deferred=0,
        )
    )
    await db.commit()
    count = getattr(result, "rowcount", 0) or 0
    if count:
        log.info("scanner.interrupted_scans_requeued", count=count)


async def _schedule_due_scans(db: AsyncSession) -> None:
    libraries = (await db.execute(select(Library).where(Library.enabled.is_(True)))).scalars().all()
    now = datetime.now(UTC)
    # The schedule is about whole-library scans, and only those count here.
    # A scan of one folder (somebody asked for `To Sort` now) is neither the
    # scan the schedule is waiting for nor a reason to wait longer: counted
    # as the latest attempt, each one would push the next read of the rest
    # of the share a full interval away.
    whole_library = Scan.folder.is_(None)
    for library in libraries:
        if library.scan_interval_minutes is None:
            continue
        active = (
            await db.execute(
                select(Scan.id).where(
                    Scan.library_id == library.id,
                    Scan.status.in_(scan_engine.ACTIVE_STATUSES),
                    whole_library,
                )
            )
        ).first()
        if active is not None:
            continue
        latest = (
            await db.execute(
                select(Scan)
                .where(Scan.library_id == library.id, whole_library)
                .order_by(Scan.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        # Measured from the last attempt, not the last success. A failed scan
        # never sets last_scan_at, so a library whose share was down fell due
        # again on the very next five-second pass — a failed scan row on every
        # tick for as long as the outage lasted.
        stamps = [library.last_scan_at, latest.created_at if latest is not None else None]
        marks = [_utc(t) for t in stamps if t is not None]
        due = not marks or now - max(marks) >= timedelta(minutes=library.scan_interval_minutes)
        # A share that was down and is back gets read now rather than at the
        # end of its interval: that scan is what brings its files back online.
        # Floored so a failure of another kind cannot loop.
        if (
            not due
            and latest is not None
            and latest.status == "failed"
            and now - _utc(latest.created_at) >= RECOVERY_RETRY
        ):
            root = Path(library.root_path)
            due = await asyncio.to_thread(unreachable_reason, root, 1) is None
        if due:
            db.add(Scan(library_id=library.id, status="pending"))
    await db.commit()


async def _drain_watch_queue(
    db: AsyncSession, queue: WatchQueue, enqueue: scan_engine.Enqueue
) -> None:
    """Catalogue the candidates that have passed the stability gate: files a
    watchdog event hinted at, and files the hot-folder pass found."""
    due = queue.due(WATCH_MIN_AGE_SECONDS)
    for position, candidate in enumerate(due):
        try:
            await _catalogue_candidate(db, queue, enqueue, candidate)
        except Exception:
            # `due` took every one of these off the queue. The file that
            # failed is let go: tried again by itself it could fail every ten
            # seconds for ever, and the next hot-folder pass or scan offers
            # it again if it is still not catalogued. The others go back and
            # are taken in at the next pass. The failure is still raised:
            # what it left half-done is the caller's to roll back, and a scan
            # that lent this session has rows of its own to read again after
            # a rollback (scan.py `_give_way`).
            rest = due[position + 1 :]
            queue.put_back(rest)
            log.warning(
                "watcher.candidate_failed", path=candidate.relative_path, put_back=len(rest)
            )
            raise


async def _catalogue_candidate(
    db: AsyncSession, queue: WatchQueue, enqueue: scan_engine.Enqueue, candidate: Candidate
) -> None:
    """Take one candidate through its second look and into the catalogue."""
    library = await db.get(Library, candidate.library_id)
    if library is None or not library.enabled:
        return
    root = Path(library.root_path)
    abs_path = root / candidate.relative_path
    # Off the event loop, like every other read of the share: a hot
    # folder can offer a whole shoot at once, and each look at a file
    # over SMB is a round trip.
    later = await asyncio.to_thread(queue.observe, abs_path)
    if later is None:
        return  # vanished; reconciliation will flag it if it was indexed
    if not is_file_stable(candidate.first, later):
        queue.requeue(candidate, later)
        return
    try:
        st = await asyncio.to_thread(os.stat, abs_path)
    except OSError:
        return  # gone between the two looks; the same as vanished
    existing = (
        await db.execute(
            select(Asset).where(
                Asset.library_id == library.id,
                Asset.relative_path == candidate.relative_path,
            )
        )
    ).scalar_one_or_none()
    now = datetime.now(UTC)
    rebound: list[uuid.UUID] = []
    if existing is None:
        asset, action = await scan_engine._index_new_file(
            db, library, root, candidate.relative_path, st, now, rebound
        )
    elif not scan_engine.differs(existing.size_bytes, existing.mtime, st.st_size, st.st_mtime):
        # The catalogue already holds this file as it is: a scan took it in
        # while it waited here, or a job found it where it was moved to and
        # re-bound its row (relocate.py). Seen, and nothing else. Taken for a
        # changed file it was hashed again, reset to pending, lost its
        # content hash and went through every stage a second time.
        existing.last_verified_at = now
        if existing.availability != "online":
            existing.availability = "online"
        asset, action = None, "known"
    else:
        asset = await scan_engine._apply_change(db, root, existing, st, now)
        action = "changed" if asset else "deferred"
    if asset is not None and asset.damaged is not None:
        # A file that is now empty: marked, reported, nothing to process.
        asset, action = None, "damaged"
    queue_ids = [asset.id] if asset is not None else []
    if asset is not None and (
        asset.proxy_of_id is not None or is_proxy_path(asset.relative_path, library)
    ):
        # An editing proxy pairs now if its original is already here;
        # one that arrived first waits for the next scan to be paired,
        # and is processed meanwhile only because it may be the only copy.
        _plan, queue_ids = await reconcile_proxies(db, library, [asset])
    await db.commit()
    for asset_id in queue_ids:
        enqueue(asset_id)
    if rebound:
        # A moved file found at its new place: the stages that gave up on it
        # while the catalogue had the old one run now.
        await scan_engine.run_stages_given_up(db, rebound, enqueue)
    log.info("watcher.processed", path=candidate.relative_path, action=action)


async def _take_in_new_files(
    db: AsyncSession, queue: WatchQueue, enqueue: scan_engine.Enqueue, hot_folders: HotFolders
) -> None:
    """One turn of noticing new footage: list the hot folders if their
    interval has passed, then catalogue whatever the stability gate now lets
    through.

    Called on every turn of the loop, and by a running scan between its
    batches. The loop is one coroutine: while it is inside a scan of a large
    share, nothing else in it runs, and a file copied into `To Sort` during a
    whole-library scan would otherwise wait for the scan to finish.
    """
    await hot_folders.poll_if_due(db, queue)
    await _drain_watch_queue(db, queue, enqueue)


async def _drain_departures(db: AsyncSession, queue: WatchQueue) -> None:
    """Flag assets whose files are confirmed gone.

    The watchdog event is only the prompt to look; the stat is what decides.
    Assets are flagged `missing`, never deleted — a NAS that unmounts mid-edit
    would otherwise take the catalogue with it, and the metadata is worth
    keeping even when the file is genuinely gone for good.
    """
    for departure in queue.departures_due(DEPART_MIN_AGE_SECONDS):
        library = await db.get(Library, departure.library_id)
        if library is None or not library.enabled:
            continue
        # A share that dropped makes every file look departed.
        if await asyncio.to_thread(unreachable_reason, Path(library.root_path), 1):
            continue
        abs_path = Path(library.root_path) / departure.relative_path
        if abs_path.exists():
            continue  # spurious event, or it came back before we looked

        where = [Asset.library_id == library.id, Asset.availability == "online"]
        if departure.is_directory:
            prefix = departure.relative_path.rstrip("/")
            # Exact (`folders.under`): in a bare LIKE the `_` of `Pete_Dye`
            # matches any character, and its files' neighbours in `Pete Dye`
            # were marked missing with it.
            where.extend(folders.under(prefix))
        else:
            where.append(Asset.relative_path == departure.relative_path)

        result = await db.execute(update(Asset).where(*where).values(availability="missing"))
        await db.commit()
        flagged = cast("CursorResult[Any]", result).rowcount
        if flagged:
            log.info(
                "watcher.departed",
                path=departure.relative_path,
                directory=departure.is_directory,
                assets_flagged=flagged,
            )


async def _queue_busy(name: str) -> bool:
    """True when a queue still has messages — a backlog means workers are
    busy, not that jobs were lost, so requeueing would only create duplicates
    (learned in deployment: 32k duplicate messages)."""
    try:
        import redis.asyncio as aioredis

        from framefound.config import get_settings

        client = aioredis.from_url(  # type: ignore[no-untyped-call, unused-ignore]
            get_settings().redis_url, socket_connect_timeout=2
        )
        try:
            from framefound.celery_app import queue_keys

            for key in queue_keys(name):  # one list per priority step
                if int(await client.llen(key)) > 0:
                    return True
            return False
        finally:
            await client.aclose()
    except Exception:
        return True  # broker unknown: assume busy, never duplicate


async def _metadata_queue_busy() -> bool:
    return await _queue_busy("metadata")


async def _requeue_stuck_assets(db: AsyncSession, enqueue: scan_engine.Enqueue) -> None:
    """Assets left `pending` for >10 min with an idle queue (worker crash,
    broker restart) get re-enqueued — the metadata task is idempotent."""
    if await _metadata_queue_busy():
        return
    cutoff = datetime.now(UTC) - timedelta(minutes=10)
    stuck = (
        (
            await db.execute(
                select(Asset.id).where(
                    Asset.processing_status == "pending",
                    Asset.availability == "online",
                    Asset.first_indexed_at < cutoff,
                )
            )
        )
        .scalars()
        .all()
    )
    for asset_id in stuck:
        enqueue(asset_id)


async def _start_observer_async(
    library_id: uuid.UUID,
    root_path: str,
    queue: WatchQueue,
    observers: dict[uuid.UUID, object],
    starting: set[uuid.UUID],
) -> None:
    """Register a filesystem watch without blocking the scanner loop."""
    try:
        started = await asyncio.to_thread(start_observer, library_id, Path(root_path), queue)
        if started is not None:
            observers[library_id] = started
    except Exception:
        log.warning("scanner.observer_failed", root=root_path, exc_info=True)
    finally:
        starting.discard(library_id)


async def _cluster_new_faces(db: AsyncSession, memo: dict[str, Any] | None = None) -> None:
    """Group faces nobody has been assigned to yet.

    On the maintenance tick rather than per-asset: clustering is only
    meaningful across a batch, and running it after every detection would
    rebuild the same groups thousands of times.

    Deliberately *not* gated on the vision queue being idle. That guard exists
    elsewhere to stop duplicate requeues of expensive per-asset work; here it
    was wrong, and observably so — with 1,016 embedding jobs backlogged,
    clustering never ran and 25 detected faces sat unassigned with the People
    page empty. Clustering enqueues one cheap task that only touches faces
    with no person, so running it while other work is in flight costs nothing.

    `memo` (the loop's, kept between ticks) remembers the loose and total
    face counts the last request saw. The same counts mean nothing has been
    detected or reviewed since, and the faces that would not cluster then
    will not cluster now: production queued this 268 times a day for the
    same 828 singletons (2026-10-13).
    """
    loose = (
        await db.execute(
            select(func.count())
            .select_from(Face)
            # `detected` only: a face set aside as too small is in no group
            # on purpose and will never be put in one.
            .where(Face.person_id.is_(None), Face.source == "detected")
        )
    ).scalar_one()
    if loose < MIN_FACES_TO_CLUSTER:
        return
    total = (await db.execute(select(func.count()).select_from(Face))).scalar_one()
    if memo is not None and memo.get("clustering_seen") == (loose, total):
        return
    try:
        from framefound.processing.tasks import cluster_unassigned_faces

        cluster_unassigned_faces.delay()
    except Exception:
        log.warning("scanner.clustering_unavailable")
        return
    if memo is not None:
        memo["clustering_seen"] = (loose, total)
    log.info("scanner.face_clustering_queued", unassigned=loose)


# Once a day is plenty: finals arrive a shoot at a time, and a pass reads
# every catalogued path to find them.
TRAINING_PAIRS_EVERY_S = 24 * 3600
_last_training_pairs = 0.0


async def _collect_training_pairs(db: AsyncSession) -> None:
    """Queue the nightly collection of before/after pairs — every finished
    photo that shipped, paired with its original (training/pairs.py). The
    first pass after a restart runs at once; it only ever appends."""
    global _last_training_pairs
    if time.time() - _last_training_pairs < TRAINING_PAIRS_EVERY_S:
        return
    try:
        from framefound.processing.tasks import collect_training_pairs

        collect_training_pairs.delay()
    except Exception:
        log.warning("scanner.training_pairs_unavailable")
        return
    _last_training_pairs = time.time()
    log.info("scanner.training_pairs_queued")


async def _ensure_ingest_looks(db: AsyncSession) -> None:
    """Start the Looker on what a library's "look at new footage" switch is
    waiting for, when no job is on it (looking/runner.py `ensure_ingest`).

    The pipeline's own hook usually does this as each file arrives; this
    catches the files whose hook was lost to a database blip, or ran on a
    remote worker, where models cannot run and the hook does nothing. Where
    models cannot run at all it returns before importing anything of local
    AI. Never fails the maintenance pass."""
    try:
        from framefound.local_models import availability

        if not availability().ok:
            return
        from framefound.looking import runner

        # The wall clock, naive, as local AI reads it (L1's Deps.now).
        made = await runner.ensure_ingest(db, runner.wall_clock())
        await db.commit()
    except Exception:
        log.warning("scanner.ingest_looks_failed", exc_info=True)
        try:
            await db.rollback()
        except Exception:
            log.warning("scanner.ingest_looks_rollback_failed")
        return
    if made:
        log.info("scanner.ingest_looks_started", libraries=made)
        runner.wake_lane()


# How many times the proxy task runs before it gives up (its own retries:
# one run and two more).
PROXY_ATTEMPTS = 3


def _waiting_for_its_proxy() -> Any:
    """True for a video whose frames and transcript are still to be queued by
    its proxy pass (tasks._proxy with chain=True), on `Asset`.

    A new video is read from the share once: the metadata stage queues only
    the proxy, and the proxy pass queues frames and transcription when it
    ends. Until then the asset is `ready` with no frames and no transcript,
    which is exactly what these sweeps look for. Queued from here, each read
    the whole original for itself, and then ran again when the proxy ended.

    Held: a video its library makes proxies for, whose metadata was read in
    the last twelve hours, with no finished proxy run since and fewer failed
    ones than the task makes. Past twelve hours a lost message cannot come
    back (BROKER_REDELIVERY_AGE) and the sweeps take the file as before.
    """
    since = datetime.now(UTC) - BROKER_REDELIVERY_AGE
    chained = exists().where(
        Job.task_name == "extract_metadata",
        Job.asset_id == Asset.id,
        Job.status == "succeeded",
        Job.started_at > since,
    )
    proxy_done = exists().where(
        Job.task_name == "generate_proxy",
        Job.asset_id == Asset.id,
        Job.status == "succeeded",
        Job.started_at > since,
    )
    gave_up = (
        select(Job.asset_id)
        .where(
            Job.task_name == "generate_proxy",
            Job.asset_id == Asset.id,
            Job.status.in_(("failed", "abandoned")),
            Job.started_at > since,
        )
        .group_by(Job.asset_id)
        .having(func.count() >= PROXY_ATTEMPTS)
    )
    makes_proxies = Asset.library_id.in_(
        select(Library.id).where(Library.generate_proxies.is_(True))
    )
    return (
        (Asset.media_type == "video")
        & (Asset.extension != "braw")
        & makes_proxies
        & chained
        & ~proxy_done
        & ~gave_up.exists()
    )


async def _requeue_missing_transcripts(db: AsyncSession) -> None:
    """Re-queue audio that should have been transcribed and was not.

    Found in deployment: 555 transcription jobs failed on a models-directory
    permission problem, the retries were exhausted inside Celery, and nothing
    ever looked again. The permission issue was fixed weeks of wall-clock
    earlier and the backlog simply sat there — the catalogue reported 12 of 52
    audio assets transcribed and nothing was wrong enough to notice.

    Absence of a transcript is not enough to act on: a music bed legitimately
    produces none, and re-queueing on that basis would loop forever. A
    *succeeded* job is the real signal that an asset has had its turn,
    whatever the outcome — except a run by the old code that left only
    migration 0027's placeholder row, which gets one more listen with the
    current filter and stream mix. A run that never listened (transcription was off
    for the library) is recorded `skipped`, not succeeded, so switching
    transcription back on brings the asset back here. Assets that have failed
    repeatedly are left alone so one broken file cannot occupy the queue.
    """
    if await _queue_busy("transcribe"):
        return

    had_a_turn = select(Job.asset_id).where(
        Job.task_name == "transcribe_asset", Job.status == "succeeded"
    )
    # A succeeded run by the old code is not a turn when all it left is
    # migration 0027's placeholder (see LEGACY_NO_SPEECH_MODEL).
    heard_by_old_code = select(Transcript.asset_id).where(
        Transcript.model_name == LEGACY_NO_SPEECH_MODEL
    )
    failed_often = (
        select(Job.asset_id)
        # Abandoned counts too: a file that OOM-kills the worker must not be
        # queued afresh by this sweep for ever. Ending the broker's own
        # redelivery of it is transcribe_asset's job (its worker-death cap).
        .where(Job.task_name == "transcribe_asset", Job.status.in_(("failed", "abandoned")))
        .group_by(Job.asset_id)
        .having(func.count() >= MAX_TRANSCRIBE_ATTEMPTS * TRANSCRIBE_ROWS_PER_ATTEMPT)
    )
    # The asset being transcribed right now: with acks_late its message has
    # left the queue list, so the queue reads idle while a 3-hour recording is
    # mid-run, and with no succeeded row yet it looked like it never had a
    # turn — the sweep queued it again and the whole file was heard twice.
    # Abandoned counts as well, for as long as the broker may still redeliver
    # it (BROKER_REDELIVERY_AGE); past that a lost message cannot come back,
    # so the row no longer holds the clip.
    in_flight = select(Job.asset_id).where(
        Job.task_name == "transcribe_asset",
        Job.status.in_(("running", "abandoned")),
        Job.started_at > datetime.now(UTC) - BROKER_REDELIVERY_AGE,
    )
    candidates = (
        (
            await db.execute(
                select(Asset.id)
                .join(Library, Library.id == Asset.library_id)
                .where(
                    Library.enabled.is_(True),
                    Library.transcribe_enabled.is_(True),
                    Asset.availability == "online",
                    Asset.processing_status == "ready",
                    or_(Asset.media_type == "audio", Asset.audio_codec.is_not(None)),
                    or_(Asset.id.not_in(had_a_turn), Asset.id.in_(heard_by_old_code)),
                    Asset.id.not_in(failed_often),
                    Asset.id.not_in(in_flight),
                    ~_waiting_for_its_proxy(),
                )
                .limit(TRANSCRIBE_BATCH)
            )
        )
        .scalars()
        .all()
    )
    if not candidates:
        return

    try:
        from framefound.processing.tasks import transcribe_asset
    except Exception:
        log.warning("scanner.transcribe_unavailable")
        return
    for asset_id in candidates:
        transcribe_asset.delay(str(asset_id))
    log.info("scanner.transcripts_requeued", count=len(candidates))


async def _reachable_library_ids(db: AsyncSession) -> list[uuid.UUID]:
    libraries = (await db.execute(select(Library).where(Library.enabled.is_(True)))).scalars().all()
    reachable = []
    for library in libraries:
        if await asyncio.to_thread(unreachable_reason, Path(library.root_path), 1) is None:
            reachable.append(library.id)
    return reachable


async def _requeue_missing_visuals(db: AsyncSession) -> None:
    """Re-queue assets that are `ready` but never got their visual stages.

    Nothing looked at an asset again once metadata succeeded, so anything
    that interrupted the stages after it — a worker killed mid-task, a
    low-disk pause, a lost enqueue, and above all the race in which a still
    was sampled before its thumbnail existed — left it permanently without
    a thumbnail, frames or vectors. Found in review (2026-09): 152 photographs
    and 439 videos with no frames, invisible to visual search, to faces, and
    to the room labels that order a listing, every one with its jobs marked
    succeeded.

    Gated like the other sweeps — idle queues only, bounded batches, a cap on
    attempts — and it skips libraries whose share is down, where a retry
    would only mark the asset missing.
    """
    if await _queue_busy("visuals") or await _queue_busy("frames") or await _queue_busy("vision"):
        return
    reachable = await _reachable_library_ids(db)
    if not reachable:
        return
    cutoff = datetime.now(UTC) - VISUALS_GRACE

    def settled(task: str) -> Any:
        """Assets this stage should leave alone: tried too often, or tried
        so recently that the job may still be in flight.

        Correlated NOT EXISTS rather than NOT IN over a union of every job
        row for the task: an index probe per candidate (ix_jobs_task_asset,
        migration 0024) instead of scanning and hashing a table that gains a
        row per task run and is never pruned.
        """
        exhausted = (
            select(Job.asset_id)
            .where(Job.task_name == task, Job.asset_id == Asset.id)
            .group_by(Job.asset_id)
            .having(func.count() >= MAX_VISUAL_ATTEMPTS)
        )
        recent = select(Job.id).where(
            Job.task_name == task, Job.asset_id == Asset.id, Job.started_at > cutoff
        )
        return ~exhausted.exists() & ~recent.exists()

    eligible = (
        Asset.library_id.in_(reachable),
        Asset.availability == "online",
        Asset.processing_status == "ready",
        Asset.media_type.in_(("image", "video")),
        Asset.first_indexed_at < cutoff,
    )
    has_thumb = exists().where(
        Derivative.asset_id == Asset.id,
        Derivative.kind == "thumbnail",
        Derivative.status == "ready",
    )
    has_frames = exists().where(Frame.asset_id == Asset.id)
    unembedded = exists().where(Frame.asset_id == Asset.id, Frame.embedding.is_(None))

    async def ids(*conditions: Any) -> list[uuid.UUID]:
        return list(
            (await db.execute(select(Asset.id).where(*eligible, *conditions).limit(VISUALS_BATCH)))
            .scalars()
            .all()
        )

    # A video with sound and no picture (a voice memo saved as .mp4) never
    # gets a thumbnail: what it is owed is a waveform, and once it has one
    # it is not asked again on every pass.
    sound_only = (
        (Asset.media_type == "video")
        & Asset.video_codec.is_(None)
        & Asset.audio_codec.is_not(None)
        & (Asset.extension != "braw")
    )
    has_waveform = exists().where(
        Derivative.asset_id == Asset.id,
        Derivative.kind == "waveform",
        Derivative.status == "ready",
    )
    need_thumb = await ids(
        (~sound_only & ~has_thumb) | (sound_only & ~has_waveform),
        settled("generate_derivatives"),
    )
    # A thumbnail first: stills are sampled from it, and so is the fallback
    # frame for video no decoder here can read.
    need_frames = await ids(
        has_thumb, ~has_frames, settled("sample_frames"), ~_waiting_for_its_proxy()
    )
    need_vectors = await ids(unembedded, settled("embed_frames"))
    # Shot windows follow the proxy: a video with one and no motion track
    # (a lost enqueue, a worker restart) is analysed again.
    has_proxy = exists().where(
        Derivative.asset_id == Asset.id, Derivative.kind == "proxy", Derivative.status == "ready"
    )
    has_motion = exists().where(
        Derivative.asset_id == Asset.id, Derivative.kind == "motion", Derivative.status == "ready"
    )
    need_motion = await ids(
        Asset.media_type == "video", has_proxy, ~has_motion, settled("analyze_motion")
    )
    if not (need_thumb or need_frames or need_vectors or need_motion):
        return

    try:
        from framefound.processing.tasks import (
            analyze_motion,
            embed_frames,
            generate_derivatives,
            sample_frames,
        )
    except Exception:
        log.warning("scanner.visuals_unavailable")
        return
    for asset_id in need_thumb:
        generate_derivatives.delay(str(asset_id))
    for asset_id in need_frames:
        sample_frames.delay(str(asset_id))
    for asset_id in need_vectors:
        embed_frames.delay(str(asset_id))
    for asset_id in need_motion:
        analyze_motion.delay(str(asset_id))
    log.info(
        "scanner.visuals_requeued",
        thumbnails=len(need_thumb),
        frames=len(need_frames),
        vectors=len(need_vectors),
        motion=len(need_motion),
    )


# Jobs a worker started and never finished. Distinct from a failure: nothing
# wrote an outcome, because the process that was going to write it is gone —
# an OOM kill, a container restart, a deploy mid-task.
#
# Left alone these accumulate forever and quietly corrupt the one dashboard
# meant to show what the system is doing. This deployment reached 1,100 of
# them: 699 index_visual_batch, 229 generate_derivatives, 165 transcribe_asset,
# some three days old and all reported as "running".
#
# Generous, because the point is to catch the dead and not the slow: a proxy
# transcode is allowed four hours and long-form transcription can approach it.
# Must stay below the broker's visibility timeout (celery_app.py, 12 h): a
# job alive past that is redelivered and run twice. Dead here is not done
# there, though: a killed run's message still comes back at 12 h, so the
# transcript sweep leaves an abandoned row alone until BROKER_REDELIVERY_AGE.
ORPHAN_JOB_AGE = timedelta(hours=6)


async def _reap_orphaned_jobs(db: AsyncSession) -> None:
    """Close out job rows whose worker died without writing an outcome.

    Marked `abandoned` rather than `failed`: nobody observed a failure, and
    recording one would invent a verdict. The distinction matters when reading
    the dashboard — a failure is a thing to investigate, an abandonment is a
    thing that was interrupted and will be picked up again.

    The work itself is not re-queued here. Every task is idempotent and the
    other sweeps already find assets that need another pass; re-queueing from
    two places would double the work whenever both noticed the same asset.
    """
    cutoff = datetime.now(UTC) - ORPHAN_JOB_AGE
    result = await db.execute(
        update(Job)
        .where(Job.status == "running", Job.started_at < cutoff)
        .values(
            status="abandoned",
            finished_at=datetime.now(UTC),
            error="The worker stopped before this finished. It was not retried from here.",
        )
    )
    count = getattr(result, "rowcount", 0) or 0
    if count:
        await db.commit()
        log.info("scanner.jobs_reaped", abandoned=count, older_than_hours=6)


async def _refresh_statistics(db: AsyncSession) -> None:
    """ANALYZE the tables that grow in bulk.

    Found by the M8 benchmark: after 9,429 embeddings were inserted, vector
    search silently stopped using its HNSW index and fell back to sorting
    every row. The index was present and correct — the planner's row estimates
    were stale, so it mis-costed the index scan and chose a sort.

    That degrades linearly and invisibly: 75 ms at 9k frames, and nobody
    notices until the library is ten times larger. Autovacuum gets there
    eventually, but "eventually" is not good enough for a table that gains
    thousands of rows in one background run.

    ANALYZE samples rather than reading everything, so this stays cheap as the
    catalogue grows.
    """
    for table in ("frames", "assets", "asset_tags", "derivatives"):
        try:
            await db.execute(text(f"ANALYZE {table}"))
        except Exception:
            # SQLite in tests, or a permissions problem. Not worth failing the
            # maintenance pass over.
            log.debug("scanner.analyze_skipped", table=table)
            return
    await db.commit()


async def main() -> None:
    configure_logging()
    log.info("scanner.started")
    enqueue = _make_enqueue()
    factory = session_factory()
    queue = WatchQueue()
    hot_folders = HotFolders(get_settings().hot_folder_seconds)
    log.info("scanner.hot_folders", every_seconds=hot_folders.every_seconds)
    observers: dict[uuid.UUID, object] = {}
    # Libraries whose observer is still being set up, so the loop does not
    # start a second one for the same share on the next pass.
    starting: set[uuid.UUID] = set()
    last_requeue = 0.0
    last_visuals = 0.0
    memo: dict[str, Any] = {}

    try:
        async with factory() as db:
            await _requeue_interrupted_scans(db)
    except Exception:
        log.error("scanner.startup_recovery_failed", exc_info=True)

    while True:
        try:
            async with factory() as db:

                async def between_batches(session: AsyncSession = db) -> None:
                    await _take_in_new_files(session, queue, enqueue, hot_folders)

                await _run_pending_scans(db, enqueue, between_batches, queue)
                await _schedule_due_scans(db)

                watch_libs = (
                    (
                        await db.execute(
                            select(Library).where(
                                Library.enabled.is_(True), Library.watcher_enabled.is_(True)
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for library in watch_libs:
                    if library.id in observers or library.id in starting:
                        continue
                    # Off the event loop. watchdog registers a recursive watch
                    # by walking the whole tree, and on the 18 TB GELCO share
                    # over CIFS that never returned — the scanner sat inside
                    # this call for hours and the maintenance block below never
                    # ran once. Nothing was retried, no faces were clustered,
                    # and the only symptom was a log that stopped after two
                    # lines.
                    starting.add(library.id)
                    asyncio.create_task(
                        _start_observer_async(
                            library.id, library.root_path, queue, observers, starting
                        )
                    )

                await _take_in_new_files(db, queue, enqueue, hot_folders)
                await _drain_departures(db, queue)

                if time.time() - last_requeue > 300:
                    await _requeue_stuck_assets(db, enqueue)
                    await _requeue_missing_transcripts(db)
                    await _cluster_new_faces(db, memo)
                    await _reap_orphaned_jobs(db)
                    await _refresh_statistics(db)
                    await _collect_training_pairs(db)
                    await _ensure_ingest_looks(db)
                    last_requeue = time.time()
                if time.time() - last_visuals > VISUALS_SWEEP_EVERY_S:
                    await _requeue_missing_visuals(db)
                    last_visuals = time.time()
        except Exception:
            log.error("scanner.loop_error", exc_info=True)
        await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    asyncio.run(main())
