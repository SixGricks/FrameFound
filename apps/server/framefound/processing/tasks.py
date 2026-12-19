"""Celery tasks for the processing pipeline.

Queues are segregated by latency class so bulk work never starves
user-visible work (learned in deployment when 8k metadata jobs delayed
thumbnails by hours):

  metadata  - bulk extraction sweeps (high volume, moderate cost)
  visuals   - thumbnails/posters/waveforms (fast, user-visible)
  media     - proxy transcodes (heavy, long-running)
  frames    - sampling stills out of video. Long assumed IO-bound on a
              "5.2 MB/s share"; measured otherwise — that was a single-stream
              figure, three parallel readers pull 17 MB/s from the same NAS,
              and the stage is decode-bound. Shares worker-media (FFmpeg-shaped)
  vision    - CLIP embeddings (~300 ms each, CPU-bound)
  transcribe- speech to text (minutes each)
  default   - legacy name, still consumed so pre-rename queued jobs drain

The split between frames/vision/transcribe was learned three times over: each
time two latency classes shared a worker, the slow one starved the fast one and
the catalogue silently stopped gaining searchable data.

Stage chain: extract_metadata -> generate_derivatives + generate_proxy
(+ sample_frames for video); generate_derivatives -> sample_frames for
stills, whose one frame is their thumbnail; sample_frames -> embed_frames +
detect_faces; generate_proxy -> analyze_motion (shot windows, from the
proxy). A new video with a proxy to make is read once: extract_metadata
queues only generate_derivatives + generate_proxy(chain=True), and that
proxy pass queues sample_frames and transcribe_asset when it ends, to read
the proxy and the speech track it wrote; embed_frames and analyze_motion
-> describe_shots once a video has
both windows and vectors. Anything the chain drops, the scanner's maintenance sweep
re-queues. Every task is idempotent; each execution writes a Job history row (the
processing dashboard's data source). Each task run creates and disposes its
own engine — asyncpg pools are event-loop-bound and each `asyncio.run` gets a
fresh loop. TODO(perf): persistent-loop workers if task volume demands it.
"""

import asyncio
import bisect
import contextlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import structlog
from celery.exceptions import Reject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.celery_app import celery_app, send_first
from framefound.config import get_settings
from framefound.db.models import PAIRED_PROXY_STATUS, Asset, Job, Library
from framefound.media import capture_time
from framefound.processing import derivatives as deriv
from framefound.processing import first, integrity
from framefound.processing.probe import probe_media
from framefound.scanner import relocate
from framefound.scanner.paths import PathValidationError, safe_join
from framefound.storage import stores, worker_roots
from framefound.storage.reachability import unreachable_reason
from framefound.storage.worker_roots import (
    UnmappedRoot,
    data_store_problem,
    is_remote_worker,
    local_root,
)

# Each Celery retry writes its own failed Job row; the scanner's give-up
# count is measured in queueings, so it needs to know how many rows one makes.
TRANSCRIBE_RETRIES = 2
# A file that kills the worker (an OOM on a long multi-track decode) never
# reaches a retry: the child dies, task_reject_on_worker_lost puts the message
# straight back, and Celery's retry count does not move on that path — so it
# crashed the only transcribe slot for ever. Each death leaves its Job row
# "running" (reaped to "abandoned" after six hours). As many deaths as one
# queueing is allowed tries is the redelivery loop, and the file is given up.
TRANSCRIBE_MAX_WORKER_DEATHS = TRANSCRIBE_RETRIES + 1
TRANSCRIBE_DEATH_WINDOW_S = 24 * 3600

if TYPE_CHECKING:
    from framefound.ai.transcription import TranscriptionProvider, TranscriptionResult

log = structlog.get_logger()

_ASSET_FIELDS = (
    "duration_s",
    "width",
    "height",
    "fps",
    "video_codec",
    "audio_codec",
    "sample_rate",
    "channels",
    "bitrate",
    "orientation",
    "camera_make",
    "camera_model",
    "lens",
    "focal_length_mm",
    "aperture_f",
    "shutter_speed",
    "iso",
    "gps_lat",
    "gps_lon",
    "captured_at",
    "frame_count",
)

LoadedHandler = Callable[[AsyncSession, Asset, Library, Path], Awaitable[None]]


def _worker_label() -> str:
    return get_settings().worker_name or "this worker"


async def _hand_back(job: Job, reason: str) -> NoReturn:
    """Return this job's message to its queue for another worker.

    Only a worker on another machine does this (docs/remote-workers.md). The
    things that stop it — its share not mounted, the data store not mounted,
    no root_map entry for the library — say nothing about the job, which the
    server can very likely do. Skipping instead would drain whole queues
    through a broken worker in minutes. The Job row records the hand-back so
    the processing page shows the machine struggling."""
    job.status = "skipped"
    job.error = f"Handed back by {_worker_label()}: {reason}"[:500]
    log.warning("processing.handed_back", task=job.task_name, reason=reason)
    await asyncio.sleep(worker_roots.HAND_BACK_PAUSE_S)
    raise Reject(reason, requeue=True)


# The short name callers hand to `_with_asset`, not the Celery route name.
# Named rather than repeated so the two cannot drift into a comparison that
# silently never matches.
METADATA_TASK = "extract_metadata"
# The stages that read a file's bytes to say what it is, and make nothing
# from its picture or sound. They are the ones that still run on a file
# marked damaged: the metadata stage is what looks at it again, and the hash
# is how the Duplicates page shows that two damaged copies are one file.
BYTE_ONLY_TASKS = frozenset({METADATA_TASK, "verify_content_hash"})


def _as_epoch(when: datetime | None) -> float:
    """Seconds since the epoch, treating a naive timestamp as UTC.

    Capture times arrive from EXIF, which is frequently naive. Sorting and
    bisecting need one comparable scale, and guessing local time would shift
    every window by the offset.
    """
    if when is None:
        return 0.0
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


async def _with_asset(task_name: str, asset_id: uuid.UUID, handler: LoadedHandler) -> None:
    """Common shell: fresh engine, job-history row, load asset+library,
    resolve+validate the source path, run the handler."""
    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            job = Job(task_name=task_name, asset_id=asset_id)
            db.add(job)
            await db.commit()
            try:
                asset = await db.get(Asset, asset_id)
                if asset is None:
                    log.warning("processing.asset_gone", asset_id=str(asset_id))
                    job.status = "skipped"
                    job.error = "Asset no longer exists"
                    return
                library = await db.get(Library, asset.library_id)
                if library is None:
                    job.status = "skipped"
                    job.error = "Library no longer exists"
                    return
                if asset.proxy_of_id is not None:
                    # A paired editing proxy is decoded on its original's
                    # behalf (_sample_frames) and is never a subject itself:
                    # no second transcript, embedding or tag pass. One that
                    # a failed copy has since emptied keeps saying damaged:
                    # the next pairing pass lets it go (scanner/proxies.py).
                    if asset.damaged is None:
                        asset.processing_status = PAIRED_PROXY_STATUS
                    job.status = "skipped"
                    job.error = "Editing proxy of another asset"
                    return
                if asset.damaged is not None and task_name not in BYTE_ONLY_TASKS:
                    # The metadata stage (or the scanner, for an empty file)
                    # found this file broken (processing/integrity.py). No
                    # stage that makes something from it works on it,
                    # whoever queued the job: a reprocess, an ops tool, a
                    # stage queued before the file was replaced by a bad
                    # copy. The stages that only read its bytes still run.
                    job.status = "skipped"
                    job.error = f"Damaged file, not processed: {asset.damaged}"[:500]
                    return
                # A worker on another machine (docs/remote-workers.md) writes
                # into a shared store; if that share is down it must write
                # nothing rather than fill an empty local mountpoint.
                problem = data_store_problem(get_settings().data_dir)
                if problem is not None:
                    await _hand_back(job, problem)
                try:
                    root = local_root(library.root_path)
                except UnmappedRoot as err:
                    await _hand_back(job, str(err))
                try:
                    path = safe_join(root, asset.relative_path)
                except PathValidationError:
                    asset.processing_status = "path_rejected"
                    job.status = "failed"
                    job.error = "Path escaped the library root"
                    log.error("processing.path_rejected", asset_id=str(asset_id))
                    return
                if not path.is_file():
                    job.status = "skipped"
                    # A share that is down makes every file look deleted;
                    # flagging on that evidence turns an outage into
                    # thousands of false "missing" assets.
                    reason = await asyncio.to_thread(unreachable_reason, root, 1)
                    if reason is not None:
                        if is_remote_worker():
                            # This machine's mount, most likely; the server
                            # may well see the share.
                            await _hand_back(job, reason)
                        job.error = reason[:500]
                        return
                    if is_remote_worker():
                        # Only the server's scanner may call a file missing:
                        # here it could as easily be this machine's mount.
                        # The library is reachable, so the file is probably
                        # gone and the scanner will say so: skip, no hand-back.
                        job.error = f"Original file is not reachable from {_worker_label()}"
                        return
                    # --- moved-file hook (scanner/relocate.py) ---
                    # Sorted into its folder while this job waited: the path
                    # was read from the row a moment ago, and the row still
                    # says where the file used to be. Look for the same bytes
                    # before calling it missing.
                    # "running" while it looks: a find is saved at once, this
                    # row with it, and a worker killed in the stage that
                    # follows must leave a row that says it was running.
                    job.status = "running"
                    found = await relocate.look_for(db, asset, library, root)
                    if found.path is None:
                        job.status = "skipped"
                        asset.availability = "missing"
                        job.error = found.reason[:500]
                        return
                    path = found.path
                    # --- end moved-file hook ---
                await handler(db, asset, library, path)
                job.status = "succeeded"
            except Reject:
                raise  # a hand-back: the Job row is already filled in
            except worker_roots.NotHere as err:
                # Found out inside the stage (the server keeps this kind of
                # file somewhere this machine has no setting for): the same
                # hand-back as a share that is not mounted here.
                await db.rollback()
                # The rollback expired the job's row, and `_hand_back` reads
                # it: without this it raised from inside the session instead
                # of handing anything back.
                await db.refresh(job)
                await _hand_back(job, str(err))
            except Exception as exc:
                await db.rollback()
                job.status = "failed"
                job.error = str(exc)[:500]
                # Move the asset OUT of "processing". Without this a failed
                # extraction leaves it there permanently: the status is set on
                # the way in and only cleared on success, so "processing" comes
                # to mean both "in flight" and "died and nobody noticed". On
                # this deployment that hid 230 assets behind a counter that
                # looked like work in progress for three days, when every one
                # of them had failed deterministically and been retried to
                # exhaustion.
                # `task_name` is the short form the callers pass in
                # ("extract_metadata"), not the Celery route name.
                if task_name == METADATA_TASK:
                    stale = await db.get(Asset, asset_id)
                    if stale is not None:
                        stale.processing_status = "metadata_failed"
                raise
            finally:
                job.finished_at = datetime.now(UTC)
                db.add(job)
                await db.commit()
    finally:
        await engine.dispose()


async def _extract(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    asset.processing_status = "processing"
    await db.commit()
    fields = await asyncio.to_thread(probe_media, path, asset.media_type)
    for name in _ASSET_FIELDS:
        if name in fields:
            setattr(asset, name, fields[name])
    # --- capture-time hook (media/capture_time.py) ---
    capture_time.apply(asset, library, fields)
    # --- end capture-time hook ---
    # --- integrity hook (processing/integrity.py) ---
    problem = await asyncio.to_thread(integrity.check_media, path, asset.media_type, fields)
    if problem is integrity.NOT_CHECKED:
        if asset.damaged is not None:
            # A second look at a file already marked damaged (Reprocess
            # sends it here), and this time nothing could look: a read error
            # on the share, ffprobe out of time. That says nothing new about
            # the file, so the mark stays and nothing is queued. Clearing it
            # turned one bad moment on the share into a damaged file
            # processed as a whole one.
            asset.processing_status = integrity.DAMAGED_STATUS
            await db.commit()
            log.warning(
                "metadata.damage_not_rechecked", asset_id=str(asset.id), reason=asset.damaged
            )
            return
        # A first look that could not be made: not known to be damaged, and
        # the stage that needs the file will say what it finds.
        problem = None
    if problem is not None:
        # Catalogued so it can be reported, and nothing downstream runs on
        # it: a proxy or a transcript of half a file is worse than none.
        asset.damaged = problem[:200]
        asset.processing_status = integrity.DAMAGED_STATUS
        await db.commit()
        log.warning("metadata.damaged", asset_id=str(asset.id), reason=problem)
        return
    asset.damaged = None
    # --- end integrity hook ---
    asset.processing_status = "ready"
    await db.commit()
    log.info("metadata.extracted", asset_id=str(asset.id), fields=sorted(fields.keys()))
    # Chain the downstream stages now that duration/dimensions are known.
    # A lost enqueue (a broker blip) must not relabel a successful extraction
    # "metadata_failed" — every stage is idempotent, and the scanner's
    # maintenance sweep finds any asset left without its visuals.
    try:
        if first.is_first(asset.relative_path, library.hot_folders):
            # New footage, or an interview: every stage from here goes ahead
            # of ordinary work in its queue.
            send_first()
            log.info("metadata.first_in_line", asset_id=str(asset.id))
        generate_derivatives.delay(str(asset.id))
        if reads_once(asset, library):
            # Frames and the transcript wait for the proxy and are made from
            # what it leaves on local disk (_proxy). Queued beside it, each
            # read the whole original over the share for itself.
            generate_proxy.delay(str(asset.id), chain=True)
            return
        if asset.media_type == "video" and library.generate_proxies:
            generate_proxy.delay(str(asset.id))
        _queue_frames_and_words(asset, library)
    except Exception:
        log.warning("metadata.enqueue_failed", asset_id=str(asset.id), exc_info=True)


def reads_once(asset: Asset, library: Library) -> bool:
    """Whether this file's proxy pass is the one read of the original, with
    frames and the transcript made afterwards from local files. Not for
    Blackmagic RAW, which gets no proxy."""
    return asset.media_type == "video" and library.generate_proxies and asset.extension != "braw"


def _queue_frames_and_words(asset: Asset, library: Library) -> None:
    has_audio = asset.media_type == "audio" or asset.audio_codec is not None
    if has_audio and library.transcribe_enabled:
        transcribe_asset.delay(str(asset.id))
    # Video is sampled from its proxy when there is one, else straight from
    # the file. Stills are sampled too (one frame at ts=0, so stills and
    # motion share one vector table — see docs/data-model.md §frames), but
    # from their thumbnail, so they are chained after derivatives in _visuals
    # rather than raced against them.
    if asset.media_type == "video":
        sample_frames.delay(str(asset.id))


async def _visuals(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    await deriv.generate_visuals(db, get_settings().data_dir, asset, path)
    if asset.media_type == "image":
        # Enqueued alongside derivatives, sampling often ran before the
        # thumbnail it reads existed, returned quietly, and was recorded as a
        # success: 152 photographs sat outside visual search, face detection
        # and listing room labels that way.
        sample_frames.delay(str(asset.id))


class ProcessingPaused(Exception):
    """Raised when a stage cannot run yet for an environmental reason (disk
    space). Retrying immediately would spin, so the task exits quietly and the
    work is picked up by a later scan or a manual reprocess."""


async def _proxy(
    db: AsyncSession,
    asset: Asset,
    library: Library,
    path: Path,
    requested: bool = False,
    chain: bool = False,
) -> None:
    # Re-checked at run time so disabling proxies on a library immediately
    # no-ops any jobs already sitting in the queue — unless this proxy was
    # asked for by name (the shot backfill, for a course being edited).
    if asset.media_type != "video" or not (library.generate_proxies or requested):
        if chain:  # switched off while this waited: the rest of ingest still runs
            _queue_frames_and_words(asset, library)
        return
    # `chain` is set only by the ingest of a new file (_extract): this pass
    # is then the one read of the original, and it also writes the speech
    # track. A proxy remade later must do neither, or the file would be
    # transcribed twice. If this raises, the task retries and the chain
    # waits; a file that never gets here is picked up by the scanner's sweep.
    try:
        await deriv.generate_video_proxy(
            db, get_settings().data_dir, asset, library, path, speech=chain
        )
    except deriv.OutOfSpace:
        # No room for a proxy is not retried (the task ends quietly), so the
        # rest of ingest must not wait for one.
        if chain:
            _queue_frames_and_words(asset, library)
        raise
    if chain:
        # Whether or not the proxy was made (a codec ffmpeg lacks is recorded,
        # not raised): without it these read the original, as they always could.
        try:
            _queue_frames_and_words(asset, library)
        except Exception:
            log.warning("proxy.enqueue_failed", asset_id=str(asset.id), exc_info=True)
    # The motion analysis reads only the proxy, so it follows the proxy.
    from framefound.processing import shots

    if shots.proxy_path(get_settings().data_dir, asset.id).is_file():
        try:
            analyze_motion.delay(str(asset.id))
        except Exception:
            log.warning("proxy.motion_enqueue_failed", asset_id=str(asset.id), exc_info=True)


# The history row of a redo delivery that left its clip for another turn.
REDO_LEFT = "transcribe_asset.redo_left"


class _AnotherEngine(Exception):
    """A redo asked for one model and this moment would give another."""


async def _speech_provider(
    db: AsyncSession | None, asset: Asset, only: str | None = None
) -> "TranscriptionProvider":
    """The engine this file's speech goes to (ai/speech_engine.py): the
    processor, or a graphics chip when the AI models page says so and the
    memory budgets allow it now. Anything that stops the question being
    answered is the processor's, as every file's was before."""
    from framefound.ai.transcription import get_transcription_provider
    from framefound.local_models import availability

    if only is not None and db is not None:
        # A redo: that model or nothing, and no other engine behind it. A
        # transcript written by a worse model would replace a better one.
        from framefound.ai import speech_engine

        choice = await speech_engine.decide(db)
        if speech_engine.written_by(choice) != only:
            raise _AnotherEngine(choice.reason)
        return speech_engine.provider_for(choice, fallback=False)
    if db is None or availability().mode != "ready":
        # Containers and the demo: `compute` decides, as it always has.
        return get_transcription_provider()
    from framefound.ai import speech_engine

    try:
        choice = await speech_engine.decide(db)
        if choice.engine == "mlx":
            log.info("transcript.on_graphics_chip", asset_id=str(asset.id), reason=choice.reason)
        return speech_engine.provider_for(choice)
    except Exception:
        log.warning("transcript.engine_not_chosen", asset_id=str(asset.id), exc_info=True)
        return get_transcription_provider()


async def _transcribe_audio(
    asset: Asset,
    path: Path,
    hints: str | None = None,
    db: AsyncSession | None = None,
    only: str | None = None,
) -> "TranscriptionResult":
    """Run speech recognition, mixing every audio stream first when there
    are several (Whisper alone hears stream 0 — see speech_mix_args).
    `hints` is the library's glossary as a line of names."""
    import tempfile

    from framefound.processing import ffmpeg

    provider = await _speech_provider(db, asset, only)
    # The proxy pass left this file's speech track on local disk: every
    # audio stream already mixed, and nothing to fetch from the share.
    ready = deriv.speech_path(get_settings().data_dir, asset.id)
    if ready.is_file():
        try:
            result = await asyncio.to_thread(provider.transcribe, ready, hints)
        except Exception:
            # Unreadable (a worker stopped mid-write on an older run): fall
            # through to the original, and do not meet this file again.
            log.warning("transcript.local_audio_unreadable", asset_id=str(asset.id), exc_info=True)
            ready.unlink(missing_ok=True)
        else:
            ready.unlink(missing_ok=True)
            log.info("transcript.from_local_audio", asset_id=str(asset.id))
            return result
    streams = await asyncio.to_thread(ffmpeg.audio_stream_count, path)
    if streams <= 1:
        return await asyncio.to_thread(provider.transcribe, path, hints)
    scratch = get_settings().data_dir / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        mixed = Path(work) / f"{asset.id}.wav"
        await asyncio.to_thread(ffmpeg.extract_speech_audio, path, mixed, streams)
        log.info("transcript.mixed_streams", asset_id=str(asset.id), streams=streams)
        return await asyncio.to_thread(provider.transcribe, mixed, hints)


async def _transcribe(
    db: AsyncSession,
    asset: Asset,
    library: Library,
    path: Path,
    redo: dict[str, Any] | None = None,
) -> None:
    """`redo` (ai/speech_redo.py): make an existing transcript again, by the
    model named in `written_by` or not at all; `include_corrected` lets it
    replace words somebody corrected by hand."""
    from dataclasses import replace

    from sqlalchemy import delete, select

    from framefound.db.models import Derivative, Transcript, TranscriptSegment
    from framefound.media import glossary
    from framefound.media.subtitles import build_vtt, find_sidecar, import_sidecar

    if not library.transcribe_enabled:
        return
    has_audio = asset.media_type == "audio" or asset.audio_codec is not None
    if not has_audio:
        return

    existing = (
        await db.execute(select(Transcript).where(Transcript.asset_id == asset.id))
    ).scalar_one_or_none()
    only = str(redo.get("written_by") or "") or None if redo else None
    keep_corrected = not (redo and redo.get("include_corrected"))
    if existing is not None and existing.corrected_at is not None and keep_corrected:
        # Somebody put these words right by hand. Listening again would
        # throw that away, so the transcript stays as they left it.
        log.info("transcript.kept_corrected", asset_id=str(asset.id))
        deriv.speech_path(get_settings().data_dir, asset.id).unlink(missing_ok=True)
        return

    # A hand-authored sidecar beats ASR: import it and skip transcription.
    names = glossary.entries(library.glossary)
    heard: dict[int, str] = {}
    result = None
    sidecar = await asyncio.to_thread(find_sidecar, path)
    if sidecar is not None:
        result = await asyncio.to_thread(import_sidecar, sidecar)
        if result is not None:
            log.info("transcript.sidecar_imported", asset_id=str(asset.id), file=sidecar.name)
            deriv.speech_path(get_settings().data_dir, asset.id).unlink(missing_ok=True)
    if result is None:
        try:
            result = await _transcribe_audio(asset, path, glossary.hints(names), db, only)
        except _AnotherEngine as other:
            # The old transcript stays; the redo comes back to this clip.
            log.info("transcript.redo_left", asset_id=str(asset.id), reason=str(other))
            # Said in the history, so the redo does not count this delivery
            # as one of the clip's turns (ai/speech_redo.py).
            db.add(
                Job(
                    task_name=REDO_LEFT,
                    asset_id=asset.id,
                    status="skipped",
                    error=f"Left for later: {other}"[:500],
                    finished_at=datetime.now(UTC),
                )
            )
            await db.commit()
            return
        # Known mis-hearings put right. A subtitle file somebody wrote is
        # left exactly as they wrote it.
        fixed = []
        for index, seg in enumerate(result.segments):
            text, changes = glossary.fix(seg.text, names)
            if changes:
                heard[index] = seg.text
                seg = replace(seg, text=text)
            fixed.append(seg)
        if heard:
            result = replace(result, segments=fixed)
            log.info("transcript.glossary_fixed", asset_id=str(asset.id), segments=len(heard))

    version = 1
    if existing is not None:
        version = existing.version + 1
        # Words corrected by hand are what engines are compared against:
        # they outlive the transcript they were typed into.
        from framefound.media import transcript_fixes

        if await transcript_fixes.keep_reference(db, existing):
            log.info("transcript.reference_kept", asset_id=str(asset.id))
        await db.execute(
            delete(TranscriptSegment).where(TranscriptSegment.transcript_id == existing.id)
        )
        await db.delete(existing)
        await db.flush()

    transcript = Transcript(
        asset_id=asset.id,
        language=result.language,
        language_confidence=result.language_probability,
        model_name=result.model_name,
        full_text=" ".join(seg.text for seg in result.segments),
        segment_count=len(result.segments),
        version=version,
    )
    db.add(transcript)
    await db.flush()
    for index, seg in enumerate(result.segments):
        db.add(
            TranscriptSegment(
                transcript_id=transcript.id,
                start_ms=int(seg.start_s * 1000),
                end_ms=int(seg.end_s * 1000),
                text=seg.text,
                confidence=seg.confidence,
                words=[[int(w.start_s * 1000), int(w.end_s * 1000), w.text] for w in seg.words]
                or None,
                heard=heard.get(index),
            )
        )

    if not result.segments:
        # Music beds and silent drone footage legitimately yield nothing. The
        # empty row is the record that it was listened to: without it "no
        # speech", "failed" and "not done yet" looked the same everywhere,
        # and a re-run that heard nothing left the old words in place. It
        # adds nothing to search — there are no segments to match.
        await db.execute(
            delete(Derivative).where(Derivative.asset_id == asset.id, Derivative.kind == "subtitle")
        )
        await db.commit()
        log.info("transcript.no_speech", asset_id=str(asset.id))
        return

    # Subtitle sidecar as a derivative (served with the proxy player).
    subtitle = await deriv._upsert(db, asset.id, "subtitle", "vtt")
    vtt_path = deriv._abs(get_settings().data_dir, subtitle)
    vtt_path.write_text(build_vtt(result.segments), encoding="utf-8")
    await deriv._finish(db, subtitle, vtt_path)
    await db.commit()
    log.info(
        "transcript.created",
        asset_id=str(asset.id),
        language=result.language,
        segments=len(result.segments),
    )
    # How loud each segment is, from the proxy already on local disk, so a
    # timeline can level its dialogue. The transcript above is committed: a
    # failure here costs only the measurement, which is taken again the
    # first time a cut uses this clip (nle/levels.py).
    try:
        from framefound.nle import levels

        measured = await levels.measure_transcript(db, asset.id)
        log.info("transcript.loudness", asset_id=str(asset.id), segments=measured)
    except Exception:
        await db.rollback()
        log.warning("transcript.loudness_failed", asset_id=str(asset.id), exc_info=True)


@celery_app.task(
    name="framefound.extract_metadata",
    queue="metadata",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
)
def extract_metadata(asset_id: str) -> None:
    """Extract technical + capture metadata for one asset (idempotent)."""
    try:
        asyncio.run(_with_asset("extract_metadata", uuid.UUID(asset_id), _extract))
    except Exception:
        log.error("metadata.failed", asset_id=asset_id, exc_info=True)
        raise


@celery_app.task(
    name="framefound.generate_derivatives",
    queue="visuals",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 2},
)
def generate_derivatives(asset_id: str) -> None:
    """Thumbnails, previews, posters, waveforms for one asset (idempotent)."""
    try:
        asyncio.run(_with_asset("generate_derivatives", uuid.UUID(asset_id), _visuals))
    except deriv.OutOfSpace as exc:
        log.warning("derivatives.paused_low_disk", asset_id=asset_id, reason=str(exc))
    except Exception:
        log.error("derivatives.failed", asset_id=asset_id, exc_info=True)
        raise


@celery_app.task(
    name="framefound.generate_proxy",
    queue="media",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 2},
)
def generate_proxy(asset_id: str, requested: bool = False, chain: bool = False) -> None:
    """Browser-playable H.264 proxy for one video asset (idempotent).
    `requested` makes one even where the library has proxies switched off.
    `chain` marks the ingest of a new file: the same read of the original
    also writes the speech track, and frames and transcription follow it."""
    import functools

    try:
        asyncio.run(
            _with_asset(
                "generate_proxy",
                uuid.UUID(asset_id),
                functools.partial(_proxy, requested=requested, chain=chain),
            )
        )
    except deriv.OutOfSpace as exc:  # low disk, or the proxy store is away
        log.warning("proxy.paused", asset_id=asset_id, reason=str(exc))
    except Exception:
        log.error("proxy.failed", asset_id=asset_id, exc_info=True)
        raise


async def _editing_proxy_path(db: AsyncSession, asset: Asset, library: Library) -> Path | None:
    """The paired Premiere proxy of an original, if one is on the share.

    Not registered as a derivative, deliberately: derivatives live on the data
    volume and are deleted and rebuilt at will, a proxy preset may be ProRes
    a browser cannot play, and this file belongs to the editor. It is only
    ever read, like every original."""
    from sqlalchemy import select

    proxy = (
        (
            await db.execute(
                select(Asset)
                .where(
                    Asset.proxy_of_id == asset.id,
                    Asset.availability == "online",
                    # Not a proxy that a failed copy left empty or cut: the
                    # row stays linked until the next pairing pass, and
                    # frames decoded from it would be none, or half.
                    Asset.damaged.is_(None),
                    Asset.size_bytes > 0,
                )
                .order_by(Asset.relative_path)
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if proxy is None:
        return None
    try:
        found = safe_join(local_root(library.root_path), proxy.relative_path)
    except (PathValidationError, UnmappedRoot):
        return None
    return found if found.is_file() else None


async def _sample_frames(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    from sqlalchemy import delete

    from framefound.db.models import Frame
    from framefound.media.phash import dhash
    from framefound.processing import scenes

    data_dir = get_settings().data_dir
    thumb = data_dir / deriv.derivative_relpath(asset.id, "thumbnail", "webp")
    if asset.media_type == "image" or (asset.media_type == "video" and asset.extension == "braw"):
        # A still is a one-frame asset: reuse its preview so search covers
        # photos and motion through the same table. Blackmagic RAW takes the
        # same route — ffmpeg cannot decode it, but its poster came from the
        # SDK decoder, and one frame beats the zero that 407 clips had.
        if not thumb.is_file():
            # The sweep regenerates derivatives and comes back; say so
            # rather than return in silence under a "succeeded" job.
            log.warning("frames.no_thumbnail", asset_id=str(asset.id))
            return
        plan = [(0.0, False)]
        sources = {0.0: thumb}
    else:
        if asset.media_type != "video":
            return
        duration = asset.duration_s or 0.0
        # Prefer the proxy as the decode source: it is local, 1080p, and
        # H.264, where the original may be 4K on a network share.
        from framefound.processing import shots as shot_paths

        proxy = shot_paths.proxy_path(data_dir, asset.id)
        has_proxy = proxy.is_file()
        if not has_proxy:
            # The editor's own proxy, when Premiere made one, stands in for
            # ours: a fraction of the 4K original's bytes over the share, and
            # frame-for-frame the same timeline, so the scene times hold.
            editing_proxy = await _editing_proxy_path(db, asset, library)
            if editing_proxy is not None:
                proxy, has_proxy = editing_proxy, True
                log.info("frames.from_editing_proxy", asset_id=str(asset.id))
        decode_from = proxy if has_proxy else path

        scene_times: list[float] = []
        pixels = (asset.width or 0) * (asset.height or 0)
        if scenes.should_scene_detect(duration, has_proxy, pixels):
            scene_times = await asyncio.to_thread(scenes.detect_scene_timestamps, decode_from)
        else:
            log.info(
                "frames.interval_only",
                asset_id=str(asset.id),
                reason="no proxy and full decode would be slower than it is worth",
            )
        plan = scenes.plan_samples(duration, scene_times)
        sources = {}
        path = decode_from  # extract frames from the same source we planned on

    await db.execute(delete(Frame).where(Frame.asset_id == asset.id))
    await db.flush()

    scene_counter = 0
    written = 0
    for ts, is_scene in plan:
        ts_ms = int(ts * 1000)
        rel = f"frames/{str(asset.id)[:2]}/{asset.id}/{ts_ms:09d}.jpeg"
        target = data_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if ts in sources:
            rel = str(sources[ts].relative_to(data_dir)).replace("\\", "/")
            target = sources[ts]
        else:
            # Through the stills' one way to a name: written beside it, read
            # back as a picture, then moved in. Pointing ffmpeg at the frame's
            # own name left half a JPEG there when a worker was stopped
            # mid-write, and a look that only finds stills on disk
            # (shotlist.still_path) was then handed it. 640 is the width
            # search frames have always had (extract_frame's own default).
            from framefound.processing import shots as stills

            try:
                await asyncio.to_thread(stills._grab, path, target, ts, 640)
            except Exception as exc:
                # One unreadable timestamp must not fail the whole asset.
                log.warning("frames.timestamp_skipped", ts=ts, reason=str(exc)[:120])
                continue
        if is_scene:
            scene_counter += 1
        db.add(
            Frame(
                asset_id=asset.id,
                ts_ms=ts_ms,
                scene_number=scene_counter if is_scene else None,
                is_scene_change=is_scene,
                relative_path=rel,
                phash=await asyncio.to_thread(dhash, target),
            )
        )
        written += 1
    if written == 0 and asset.media_type == "video" and thumb.is_file():
        # Nothing decoded — a damaged file, a codec ffmpeg lacks — yet a
        # poster exists. One frame keeps the clip findable by what it shows.
        db.add(
            Frame(
                asset_id=asset.id,
                ts_ms=0,
                scene_number=None,
                is_scene_change=False,
                relative_path=str(thumb.relative_to(data_dir)).replace("\\", "/"),
                phash=await asyncio.to_thread(dhash, thumb),
            )
        )
        written = 1
        log.info("frames.thumbnail_fallback", asset_id=str(asset.id))
    await db.commit()
    log.info("frames.sampled", asset_id=str(asset.id), frames=written, scenes=scene_counter)
    if written:
        embed_frames.delay(str(asset.id))
        # Face detection reads the sampled frames off local disk, so it can run
        # as soon as they exist — it does not wait on embeddings. Chained here
        # rather than after embedding because the two are independent and
        # serialising them would double the time to a usable People page.
        detect_faces.delay(str(asset.id))


@celery_app.task(
    name="framefound.sample_frames",
    # `frames`, not `vision`. Sampling decodes video off the share — 60-100 s
    # per asset at the measured 5.2 MB/s — while embedding the resulting JPEGs
    # takes ~300 ms. Sharing a queue meant 6,271 sampling jobs starved the
    # embedding work behind them and the catalogue stopped gaining searchable
    # frames entirely. Same latency-class rule, one level further down.
    queue="frames",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 2},
)
def sample_frames(asset_id: str) -> None:
    """Scene-detect and sample frames for visual search (idempotent)."""
    try:
        asyncio.run(_with_asset("sample_frames", uuid.UUID(asset_id), _sample_frames))
    except Exception:
        log.error("frames.failed", asset_id=asset_id, exc_info=True)
        raise


async def _embed_frames(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    from sqlalchemy import select

    from framefound.ai.embeddings import EmbeddingUnavailable, get_embedding_provider
    from framefound.db.models import Frame

    provider = get_embedding_provider()
    data_dir = get_settings().data_dir
    frames = (
        (
            await db.execute(
                select(Frame).where(Frame.asset_id == asset.id, Frame.embedding.is_(None))
            )
        )
        .scalars()
        .all()
    )
    embedded = 0
    for frame in frames:
        image = data_dir / frame.relative_path
        if not image.is_file():
            continue
        try:
            result = await asyncio.to_thread(provider.embed_image, image)
        except EmbeddingUnavailable as exc:
            # A single unreadable frame must not fail the asset; a missing
            # runtime should stop the task so it can be retried after a fix.
            if "not installed" in str(exc):
                raise
            continue
        frame.embedding = result.vector
        frame.embedding_model = result.model_name
        embedded += 1
    await db.commit()
    if embedded:
        log.info("embeddings.created", asset_id=str(asset.id), frames=embedded)
        # New media meets the vocabulary as soon as it is searchable: one
        # matrix product against every learned tag, suggestions only. It
        # logs and swallows its own failures — embedding has succeeded.
        from framefound.processing.tag_tasks import suggest_tags_for_asset

        await suggest_tags_for_asset(db, asset.id)
        # Shot descriptors (framing, subjects) read these vectors.
        from framefound.processing import shots

        if asset.media_type == "video" and await shots.has_windows(db, asset.id):
            describe_shots.delay(str(asset.id))
        await _nudge_looker(db, asset, library)
        await _top_up_second_index(db)


async def _top_up_second_index(db: AsyncSession) -> None:
    """New frames are searchable: a second search index that is being
    filled takes them too (ai/search_index.py). After the stage's own
    commit, and it must never fail the stage, so nothing here raises."""
    try:
        from framefound.ai import search_index

        await search_index.top_up(db, get_settings())
    except Exception:
        log.warning("search_index.top_up_unavailable", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()


async def _nudge_looker(db: AsyncSession, asset: Asset, library: Library) -> None:
    """A file the Looker could now look at: when its library looks at new
    footage, an ingest job is made sure of (looking/runner.py). After the
    stage's own work and commit; looking must never fail the stage, so
    nothing here raises — even the import."""
    try:
        from framefound.looking import runner

        await runner.nudge(db, asset, library)
    except Exception:
        log.warning("looks.nudge_unavailable", exc_info=True)


@celery_app.task(
    name="framefound.embed_frames",
    queue="vision",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 2},
)
def embed_frames(asset_id: str) -> None:
    """Compute CLIP vectors for an asset's sampled frames (idempotent)."""
    try:
        asyncio.run(_with_asset("embed_frames", uuid.UUID(asset_id), _embed_frames))
    except Exception:
        log.error("embeddings.failed", asset_id=asset_id, exc_info=True)
        raise


async def _analyze_motion(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    from framefound.processing import shots

    # The id is taken first: the pass lets a local model's looks follow the
    # new windows, and a failure there rolls back, which expires `asset`.
    asset_id = asset.id
    try:
        await shots.motion_pass(db, asset, library, path)
    except shots.NoProxy:
        # Not an error: proxies may be off for this library. The backfill
        # asks for them by name; the sweep only picks clips that have one.
        log.info("shots.no_proxy", asset_id=str(asset_id))
        return
    if await shots.has_embeddings(db, asset_id):
        describe_shots.delay(str(asset_id))


@celery_app.task(
    name="framefound.analyze_motion",
    # `frames`: decode-bound like sampling, and it reads the local proxy.
    queue="frames",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 1},
)
def analyze_motion(asset_id: str) -> None:
    """Camera and subject motion, windows and light for one video, from its
    proxy (idempotent; rebuilds the clip's windows)."""
    try:
        asyncio.run(_with_asset("analyze_motion", uuid.UUID(asset_id), _analyze_motion))
    except Exception:
        log.error("shots.motion_failed", asset_id=asset_id, exc_info=True)
        raise


async def _describe_shots(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    from framefound.processing import shots

    await shots.describe_shots(db, asset)
    await _nudge_looker(db, asset, library)


@celery_app.task(
    name="framefound.describe_shots",
    queue="vision",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 1},
)
def describe_shots(asset_id: str) -> None:
    """Framing and subjects for one video's windows, from CLIP (idempotent)."""
    try:
        asyncio.run(_with_asset("describe_shots", uuid.UUID(asset_id), _describe_shots))
    except Exception:
        log.error("shots.describe_failed", asset_id=asset_id, exc_info=True)
        raise


async def _verify_hash(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
    from framefound.scanner.identity import full_hash

    asset.content_hash = await asyncio.to_thread(full_hash, path)
    await db.commit()
    log.info("verify.content_hash", asset_id=str(asset.id))


@celery_app.task(
    name="framefound.verify_content_hash",
    queue="metadata",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 2},
)
def verify_content_hash(asset_id: str) -> None:
    """Full BLAKE3 of the whole file.

    Deliberately on demand rather than during scans: reading every byte of a
    multi-terabyte archive over SMB is not something to do routinely, but it
    is exactly what you want before deleting a suspected duplicate.
    """
    try:
        asyncio.run(_with_asset("verify_content_hash", uuid.UUID(asset_id), _verify_hash))
    except Exception:
        log.error("verify.failed", asset_id=asset_id, exc_info=True)
        raise


@celery_app.task(
    name="framefound.infer_locations",
    queue="vision",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 1},
)
def infer_locations(library_id: str) -> None:
    """Lend GPS positions from located assets to unlocated neighbours.

    Only fills gaps: an asset that already has coordinates — from EXIF or a
    person — is never touched.

    Shape matters here. The naive form (compare every unlocated asset against
    every located one) is 4k x 5k x 512 float operations on a library this
    size, which does not finish and does not fit in memory. Two things make it
    tractable, both falling out of constraints `geo` already imposes:

    - `confidence_for` scores anything beyond a two-hour gap at zero, so
      anchors are sorted by capture time and only the slice inside that window
      is ever considered. On real footage that is a handful, not thousands.
    - Embeddings are L2-normalised at write time, so cosine similarity is a
      plain dot product — one matrix multiply against the slice.
    """
    import numpy as np
    from sqlalchemy import func, select

    from framefound.db.models import Frame
    from framefound.media.geo import (
        MAX_TIME_GAP_S,
        LocationCandidate,
        best_candidate,
    )

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                lib = uuid.UUID(library_id)

                # One pass for every asset's earliest embedded frame, rather
                # than a query per asset. Expressed as a min(ts_ms) join rather
                # than DISTINCT ON so it runs on SQLite too and the logic stays
                # testable without a Postgres fixture.
                earliest = (
                    select(Frame.asset_id.label("asset_id"), func.min(Frame.ts_ms).label("ts_ms"))
                    .join(Asset, Asset.id == Frame.asset_id)
                    .where(
                        Asset.library_id == lib,
                        Frame.embedding.is_not(None),
                        Asset.captured_at.is_not(None),
                    )
                    .group_by(Frame.asset_id)
                    .subquery()
                )
                vector_rows = (
                    await db.execute(
                        select(Frame.asset_id, Frame.embedding).join(
                            earliest,
                            (Frame.asset_id == earliest.c.asset_id)
                            & (Frame.ts_ms == earliest.c.ts_ms),
                        )
                    )
                ).all()
                vectors = {row[0]: row[1] for row in vector_rows if row[1]}
                if not vectors:
                    log.info("locations.no_embeddings", library=library_id)
                    return

                # Anchors are EXIF-positioned assets only. Letting an inferred
                # position anchor another inference would chain guess onto
                # guess with no decay in confidence — a second-generation
                # result could score as highly as one standing on real data.
                # Every inference stays exactly one hop from ground truth.
                located = (
                    (
                        await db.execute(
                            select(Asset)
                            .where(
                                Asset.library_id == lib,
                                Asset.gps_lat.is_not(None),
                                Asset.gps_source.is_distinct_from("inferred"),
                                Asset.captured_at.is_not(None),
                                Asset.id.in_(vectors.keys()),
                            )
                            .order_by(Asset.captured_at)
                        )
                    )
                    .scalars()
                    .all()
                )
                unlocated = (
                    (
                        await db.execute(
                            select(Asset).where(
                                Asset.library_id == lib,
                                Asset.gps_lat.is_(None),
                                Asset.captured_at.is_not(None),
                                Asset.id.in_(vectors.keys()),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                if not located or not unlocated:
                    log.info(
                        "locations.nothing_to_infer",
                        located=len(located),
                        unlocated=len(unlocated),
                    )
                    return

                # Anchors as one float32 matrix, ordered by capture time so a
                # bisect gives the time window directly.
                anchor_matrix = np.asarray([vectors[a.id] for a in located], dtype=np.float32)
                anchor_times = [_as_epoch(a.captured_at) for a in located]

                filled = 0
                for subject in unlocated:
                    when = _as_epoch(subject.captured_at)
                    lo = bisect.bisect_left(anchor_times, when - MAX_TIME_GAP_S)
                    hi = bisect.bisect_right(anchor_times, when + MAX_TIME_GAP_S)
                    if lo >= hi:
                        continue  # nothing shot near this in time

                    window = anchor_matrix[lo:hi]
                    subject_vector = np.asarray(vectors[subject.id], dtype=np.float32)
                    # Vectors are unit length, so the dot product is cosine.
                    similarities = window @ subject_vector

                    chosen = best_candidate(
                        subject.captured_at,  # type: ignore[arg-type]
                        [
                            LocationCandidate(
                                asset_id=str(located[lo + i].id),
                                lat=located[lo + i].gps_lat or 0.0,
                                lon=located[lo + i].gps_lon or 0.0,
                                captured_at=located[lo + i].captured_at,  # type: ignore[arg-type]
                                similarity=float(similarity),
                            )
                            for i, similarity in enumerate(similarities)
                        ],
                    )
                    if chosen is None:
                        continue
                    source, confidence = chosen
                    subject.gps_lat = source.lat
                    subject.gps_lon = source.lon
                    subject.gps_source = "inferred"
                    subject.gps_confidence = confidence
                    subject.gps_inferred_from = uuid.UUID(source.asset_id)
                    filled += 1

                await db.commit()
                log.info(
                    "locations.inferred",
                    library=library_id,
                    anchors=len(located),
                    considered=len(unlocated),
                    filled=filled,
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


async def _transcribe_preflight(asset_id: uuid.UUID) -> bool:
    """Whether this delivery should transcribe at all. When it should not,
    the Job row it writes says why, and the message is acked by returning.

    Decided before `_with_asset` adds this delivery's own row, so the deaths
    counted are earlier deliveries only.
    """
    from datetime import timedelta

    from sqlalchemy import func, select

    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            since = datetime.now(UTC) - timedelta(seconds=TRANSCRIBE_DEATH_WINDOW_S)
            deaths = (
                await db.execute(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.task_name == "transcribe_asset",
                        Job.asset_id == asset_id,
                        Job.status.in_(("running", "abandoned")),
                        Job.started_at >= since,
                    )
                )
            ).scalar_one()
            status = error = None
            if deaths >= TRANSCRIBE_MAX_WORKER_DEATHS:
                status = "failed"
                error = f"The worker died {deaths} times on this file (likely out of memory)"
                log.error("transcribe.worker_lost_repeatedly", asset_id=str(asset_id), n=deaths)
            else:
                asset = await db.get(Asset, asset_id)
                library = await db.get(Library, asset.library_id) if asset is not None else None
                # A run that never listened is not a turn. Recorded as
                # succeeded, it read as "heard nothing" and the scanner's
                # sweep never came back once transcription was switched on.
                # (_transcribe re-checks, for a switch flipped mid-flight.)
                if library is not None and not library.transcribe_enabled:
                    status = "skipped"
                    error = "Transcription is off for this library"
            if status is None:
                return True
            db.add(
                Job(
                    task_name="transcribe_asset",
                    asset_id=asset_id,
                    status=status,
                    error=error,
                    finished_at=datetime.now(UTC),
                )
            )
            await db.commit()
            return False
    finally:
        await engine.dispose()


@celery_app.task(
    name="framefound.transcribe_asset",
    queue="transcribe",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": TRANSCRIBE_RETRIES},
)
def transcribe_asset(asset_id: str, redo: dict[str, Any] | None = None) -> None:
    """Speech-to-text with timestamped segments + VTT sidecar (idempotent).
    `redo`: see `_transcribe`."""
    from functools import partial

    try:
        if not asyncio.run(_transcribe_preflight(uuid.UUID(asset_id))):
            return
        handler = _transcribe if redo is None else partial(_transcribe, redo=redo)
        asyncio.run(_with_asset("transcribe_asset", uuid.UUID(asset_id), handler))
    except Reject:
        raise  # handed back to the queue by a remote worker; not a failure
    except Exception:
        log.error("transcribe.failed", asset_id=asset_id, exc_info=True)
        raise


@celery_app.task(
    name="framefound.detect_faces",
    queue="vision",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 1},
)
def detect_faces(asset_id: str) -> None:
    """Find faces in an asset's sampled frames and match them to known people.

    Runs on `vision` beside embedding: both are short CPU passes over frames
    that are already on local disk, so neither starves the other.

    Matching is against *confirmed* people only, and a face the operator has
    already rejected for a person is never offered again for that person —
    the threshold is a heuristic, the rejection record is the guarantee.
    """
    from sqlalchemy import select

    from framefound.ai import people as people_lib
    from framefound.ai.faces import FaceModelUnavailable, get_face_provider
    from framefound.db.models import Asset, Face, Frame, Person
    from framefound.media.maps_store import load_face_config

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                if not (await load_face_config(db)).active:
                    return  # switched off; do nothing and leave no trace

                aid = uuid.UUID(asset_id)
                frames = (
                    (
                        await db.execute(
                            select(Frame)
                            .where(Frame.asset_id == aid)
                            .order_by(Frame.ts_ms)
                            .limit(12)
                        )
                    )
                    .scalars()
                    .all()
                )
                if not frames:
                    return

                # Already done? Detection is idempotent but re-running it would
                # duplicate every face row.
                seen = (
                    await db.execute(select(Face.id).where(Face.asset_id == aid).limit(1))
                ).first()
                if seen is not None:
                    return

                provider = get_face_provider()
                data_dir = get_settings().data_dir
                found = 0
                for frame in frames:
                    image = data_dir / frame.relative_path
                    if not image.is_file():
                        continue
                    try:
                        detected = await asyncio.to_thread(provider.detect, image)
                    except FaceModelUnavailable:
                        log.warning("faces.model_unavailable")
                        return
                    # `hit` not `face`: the matching loop below binds `face`
                    # to a Face row, and sharing the name confuses the reader
                    # as much as it confused the type checker.
                    for hit in detected:
                        db.add(
                            Face(
                                frame_id=frame.id,
                                asset_id=aid,
                                box_x=hit.x,
                                box_y=hit.y,
                                box_w=hit.w,
                                box_h=hit.h,
                                detection_score=hit.score,
                                embedding=hit.embedding,
                                age=hit.age,
                                source="detected",
                            )
                        )
                        found += 1
                await db.commit()

                if not found:
                    log.info("faces.none_found", asset_id=asset_id)
                    return

                # Match the new faces against named people.
                named = (
                    (
                        await db.execute(
                            select(Person).where(Person.prototype.is_not(None), Person.name != "")
                        )
                    )
                    .scalars()
                    .all()
                )
                new_faces = (
                    (
                        await db.execute(
                            select(Face).where(Face.asset_id == aid, Face.person_id.is_(None))
                        )
                    )
                    .scalars()
                    .all()
                )
                # Two columns, not the rows: this set is rebuilt for every
                # asset with faces, and it grows with every review session.
                rejected = {
                    (str(person_id), _round_key(embedding))
                    for person_id, embedding in (
                        await db.execute(
                            select(Face.person_id, Face.embedding).where(
                                Face.source == "rejected",
                                Face.person_id.is_not(None),
                                Face.embedding.is_not(None),
                            )
                        )
                    ).all()
                    if embedding
                }

                # Each person's looks with their bars, or the one mean.
                use_looks = (await load_face_config(db)).looks_per_person
                compared_by = {
                    person.id: people_lib.references(
                        person.prototype, person.threshold, person.looks, use_looks
                    )
                    for person in named
                }
                taken_at = (
                    await db.execute(select(Asset.captured_at).where(Asset.id == aid))
                ).scalar_one_or_none()

                # Every (face, person) that clears the person's bar, best
                # first. A person is in a picture once, so the strongest face
                # in a frame is the one they get and the next face in that
                # frame goes to its next-best person, or to nobody. A picture
                # from before somebody was born is not them, and a child is
                # compared to how they looked that year (ai/people.py, "ages").
                candidates: list[tuple[float, int, Any, Any]] = []
                for index, face in enumerate(new_faces):
                    if not face.embedding:
                        continue
                    key = _round_key(face.embedding)
                    for person in named:
                        if (str(person.id), key) in rejected:
                            continue  # already told no for this person
                        score, bar, sure = people_lib.compare(
                            compared_by[person.id],
                            face.embedding,
                            person.born_on or person.born_estimate,
                            person.eras,
                            taken_at,
                            looks=face.age,
                            exact=person.born_on is not None,
                        )
                        if sure and score >= bar:
                            candidates.append((score, index, face, person))
                candidates.sort(key=lambda found_: (-found_[0], found_[1]))
                matched = 0
                placed: set[int] = set()
                holds: set[tuple[Any, Any]] = set()
                for score, index, face, person in candidates:
                    if index in placed or (person.id, face.frame_id) in holds:
                        continue
                    face.person_id = person.id
                    face.similarity = round(score, 4)
                    placed.add(index)
                    holds.add((person.id, face.frame_id))
                    matched += 1
                await db.commit()
                log.info(
                    "faces.detected", asset_id=asset_id, faces=found, matched_to_people=matched
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


def _round_key(embedding: list[float] | None) -> str:
    """A stable key for a face vector, so a rejection can be looked up.

    Rounded because the same face re-embedded is not bit-identical, and an
    exact key would let a rejected face slip back in on a re-run.
    """
    if not embedding:
        return ""
    return ",".join(f"{v:.3f}" for v in embedding[:16])


def _scratch_dir() -> Path:
    """Where a file is built before it goes to its store: always this
    machine's own disk, whatever the store is (storage/stores.py)."""
    scratch = get_settings().data_dir / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    return scratch


@celery_app.task(
    name="framefound.fetch_basemap",
    queue="exports",
    # No autoretry: extraction reads a lot from a remote archive and retrying
    # automatically would burn bandwidth on a loop. Failures are reported and
    # re-requested by hand.
    max_retries=0,
)
def fetch_basemap(name: str, bbox: str) -> None:
    """Pull one region out of the Protomaps planet archive.

    Extraction rather than download: the planet is 125 GB and this host has
    tens of gigabytes free. PMTiles is addressable by HTTP range request, so
    `pmtiles extract` fetches only the tiles inside the bounding box — which is
    the reason the format was chosen over an mbtiles + tileserver stack.

    Extracted to a `.part` file on this machine's own disk and moved into the
    basemap store only when whole, so neither an interrupted run nor a share
    that drops for a minute in four hours leaves something that looks like a
    usable basemap. If the store cannot take the finished file, it is kept
    on this machine (`basemaps.waiting_path`) and put in place by the next
    request for the same basemap, without extracting again.
    """
    import shutil
    import subprocess

    from framefound.api.v1.basemaps import PLANET_URL, waiting_path

    relative_path = f"basemaps/{name}.pmtiles"
    try:
        deriv.store_ready("basemaps")
    except deriv.OutOfSpace as exc:  # its store is away
        log.warning("basemap.paused", name=name, reason=str(exc))
        return
    if stores.path_for(relative_path).exists():
        return
    waiting = waiting_path(get_settings().data_dir, name)
    if waiting.is_file():
        # Extracted on an earlier run, when the store could not take it.
        try:
            stores.put_in_place(waiting, stores.path_for(relative_path))
        except OSError as exc:
            log.warning("basemap.still_waiting", name=name, reason=str(exc)[:300])
            return
        log.info("basemap.put_in_place", name=name)
        return
    if shutil.which("pmtiles") is None:
        log.error("basemap.tool_missing", name=name)
        raise RuntimeError("The pmtiles tool is not installed in this image")

    partial = _scratch_dir() / f"basemap-{name}.pmtiles.part"
    partial.unlink(missing_ok=True)
    log.info("basemap.extract_started", name=name, bbox=bbox)
    extracted = False
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            [  # noqa: S607 - resolved from PATH in our own image
                "pmtiles",
                "extract",
                PLANET_URL,
                str(partial),
                f"--bbox={bbox}",
                # Zoom 14 is the point where a basemap stops helping and starts
                # costing: street names are readable and the archive is a
                # fraction of what full zoom would be.
                "--maxzoom=14",
            ],
            capture_output=True,
            timeout=4 * 3600,
            check=False,
        )
        if completed.returncode != 0:
            tail = completed.stderr.decode("utf-8", "replace")[-400:]
            raise RuntimeError(tail or "pmtiles extract failed")
        if not partial.is_file() or partial.stat().st_size < 1024:
            raise RuntimeError("extraction produced no usable archive")
        size = partial.stat().st_size
        # Whole from here on, and under a name that says so: whatever
        # happens to the store next, this file is not made again.
        partial.replace(waiting)
        extracted = True
        # Asked again, hours later: the store may have gone, or be in the
        # last steps of a move (waited for, then the file goes where
        # basemaps now live).
        deriv.store_ready("basemaps")
        stores.put_in_place(waiting, stores.path_for(relative_path))
        log.info("basemap.extract_finished", name=name, bytes=size)
    except (deriv.OutOfSpace, OSError) as exc:
        if not extracted:
            partial.unlink(missing_ok=True)
            log.error("basemap.extract_failed", name=name, error=str(exc)[:300])
            raise
        # The store is away, being moved, or dropped during the copy. The
        # extract stays on this machine; the Basemaps page says it is
        # waiting, and asking for it again puts it in place.
        log.warning("basemap.waiting_for_store", name=name, reason=str(exc)[:300])
    except Exception as exc:
        partial.unlink(missing_ok=True)
        log.error("basemap.extract_failed", name=name, error=str(exc)[:300])
        raise


@celery_app.task(
    name="framefound.move_storage_kind",
    # With the renders and exports it may be moving, on the server's own
    # workers: the folders in the stores file are the server's paths.
    queue="exports",
    # No autoretry: a move that failed is waiting for the operator (connect
    # the drive, choose another folder), and one that starts again by itself
    # hours later is a surprise. Asked for again, it carries on from what
    # was already copied.
    max_retries=0,
)
def move_storage_kind(move_id: str) -> None:
    """Move one kind of bulk storage to another folder: the move the Storage
    page asked for and recorded under `move_id` (storage/move_job.py).

    It runs inside the worker that writes proxies and renders, so it stops
    and restarts nothing — that would be this task killing itself, and the
    queue handing it back to be run again. The kind's writers are paused
    through the stores file for the last short pass instead.
    """
    from framefound.storage import move_job

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            await move_job.run(async_sessionmaker(engine, expire_on_commit=False), move_id)
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(
    name="framefound.cluster_faces",
    queue="vision",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 1},
)
def cluster_unassigned_faces(limit: int = 2000) -> None:
    """Group faces that belong to nobody yet into people.

    Detection assigns a face to an existing *named* person when it matches.
    Everything else lands unassigned, and without this it would stay that way —
    the People page would be permanently empty no matter how many faces were
    found. (`cluster_faces` existed and nothing called it, which is the same
    shape of bug as detection never being wired.)

    A loose face is compared to the unnamed groups that exist before a new
    one is opened (ai/face_recheck.py): until 2026-12 loose faces were only
    compared to each other, so each scan could open another group for
    somebody who already had five. `limit` is kept for messages already
    queued and no longer limits anything.

    New clusters are created unnamed. That is the whole point: the operator
    supplies names, the system only proposes groupings.
    """
    from framefound.ai import face_recheck
    from framefound.media.maps_store import load_face_config

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                if not (await load_face_config(db)).active:
                    return
                found = await face_recheck.regroup(db, get_settings().data_dir)
                log.info(
                    "faces.clustered",
                    considered=found.considered,
                    joined_groups=len(found.grows),
                    groups_created=len(found.new_groups),
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(name="framefound.render_cut_preview", queue="exports", max_retries=0)
def render_cut_preview(cut_id: str) -> None:
    """Render one cut to a preview MP4 from its proxies (media/cut_render.py).

    No autoretry, as with a slideshow: the failures worth having are plain
    (a clip with no proxy yet) and are written where the Cuts page reads
    them; asking again is the retry.
    """
    from framefound.media import cut_render

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                await cut_render.run(db, get_settings().data_dir, uuid.UUID(cut_id))
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(name="framefound.recheck_faces", queue="vision")
def recheck_faces(run_id: str | None = None, trigger: str = "button") -> None:
    """Carry what was learned about people back to the faces already in the
    catalogue (ai/face_recheck.py). A wake-up: the run's row says what to do.

    No autoretry: a pass that failed says so on its row, and the next one
    (the button, a review session, the night) starts from the catalogue as
    it is.
    """
    from framefound.ai import face_recheck

    async def run() -> None:
        engine = create_async_engine(get_settings().db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await face_recheck.run(
                factory,
                get_settings().data_dir,
                run_id=uuid.UUID(run_id) if run_id else None,
                trigger=trigger,
            )
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(
    name="framefound.render_slideshow",
    queue="exports",
    # No autoretry: a render is minutes of CPU, and the failures worth having
    # are deterministic (a missing preview, pacing that cannot fit its
    # transitions). Retrying automatically would burn the media queue on a loop.
    max_retries=0,
)
def render_slideshow(slideshow_id: str) -> None:
    """Render one stored slideshow to an MP4 in the data directory.

    Driven piece by piece rather than in one call so `segments_done` advances
    while it runs: a forty-photograph render is minutes of work, and "is it
    doing anything?" has to be answerable without reading the logs.
    """
    import shutil

    from framefound.db.models import Slideshow
    from framefound.media import pipeline
    from framefound.processing.derivatives import ensure_space

    async def run() -> None:
        settings = get_settings()
        engine = create_async_engine(settings.db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                show = await db.get(Slideshow, uuid.UUID(slideshow_id))
                if show is None:
                    log.warning("slideshow.gone", slideshow_id=slideshow_id)
                    return

                show.status = "rendering"
                show.error = None
                show.segments_done = 0
                await db.commit()

                # The pieces are made on this machine's own disk whatever store
                # the finished video is bound for (storage/stores.py).
                workdir = settings.data_dir / "renders" / "work" / str(show.id)
                relative_path = f"renders/{show.id}.mp4"
                try:
                    await asyncio.to_thread(deriv.store_ready, "renders")
                    ensure_space(settings.data_dir)
                    if stores.is_separate("renders"):
                        ensure_space(stores.kind_folder("renders"))
                    spec = await _slideshow_spec(db, show)
                    pipeline.check_sources(spec)
                    await asyncio.to_thread(pipeline.choose_encoder, spec)

                    workdir.mkdir(parents=True, exist_ok=True)
                    pieces = pipeline.plan_pieces(spec, workdir)
                    for piece in pieces:
                        await asyncio.to_thread(pipeline.run_piece, piece)
                        if piece.kind == "body":
                            show.segments_done = piece.index + 1
                            await db.commit()

                    result = await asyncio.to_thread(pipeline.assemble, spec, pieces, workdir)
                    # Asked again, minutes later and with the video whole:
                    # the store may have gone, or be in the last steps of a
                    # move (waited for; the video then goes where renders
                    # now live).
                    await asyncio.to_thread(deriv.store_ready, "renders")
                    await asyncio.to_thread(
                        stores.put_in_place, result.path, stores.path_for(relative_path)
                    )
                except deriv.OutOfSpace as exc:
                    # Nothing wrong with the slideshow: its store is away or
                    # being moved, or a disk is full. "Failed" is the status
                    # the page shows a reason for and offers Render again on.
                    await db.rollback()
                    show.status = "failed"
                    show.error = str(exc)[:500]
                    await db.commit()
                    log.warning("slideshow.paused", slideshow_id=slideshow_id, reason=str(exc))
                except Exception as exc:
                    await db.rollback()
                    show.status = "failed"
                    show.error = str(exc)[:500]
                    await db.commit()
                    # The working directory is deliberately left in place: after
                    # a failure the pieces that did render are the evidence for
                    # which one broke and how.
                    log.error("slideshow.failed", slideshow_id=slideshow_id, error=str(exc)[:300])
                    raise
                else:
                    show.status = "ready"
                    show.relative_path = relative_path
                    show.duration_seconds = result.seconds
                    show.size_bytes = result.size_bytes
                    show.error = None
                    await db.commit()
                    shutil.rmtree(workdir, ignore_errors=True)
                    log.info(
                        "slideshow.rendered",
                        slideshow_id=slideshow_id,
                        slides=len(spec.slides),
                        seconds=result.seconds,
                        megabytes=round(result.size_bytes / 1024**2, 1),
                    )
        finally:
            await engine.dispose()

    asyncio.run(run())


async def _slideshow_spec(db: AsyncSession, show: Any) -> Any:
    """Build the render parameters from the stored selection and theme.

    Previews are resolved in the order the selection was saved. A photograph
    without one is left out of the list rather than substituted, so
    `check_sources` can report how many are missing instead of silently
    rendering a shorter slideshow than was asked for.
    """
    from sqlalchemy import select

    from framefound.db.models import Derivative
    from framefound.media.render import RenderSpec, Slide, alternate_directions
    from framefound.media.theming import get_theme
    from framefound.scanner.paths import PathValidationError, safe_join

    settings = get_settings()
    theme = get_theme(show.theme)
    options = dict(show.settings or {})

    asset_ids = [uuid.UUID(a) for a in show.asset_ids]
    rows = (
        await db.execute(
            select(Derivative.asset_id, Derivative.relative_path).where(
                Derivative.asset_id.in_(asset_ids),
                Derivative.kind == "preview",
                Derivative.status == "ready",
            )
        )
    ).all()
    by_asset = {row[0]: row[1] for row in rows}
    # Order follows the stored selection, not the database's, and a photograph
    # without a preview keeps its *place* as an empty path rather than being
    # dropped or shuffled to the end. `check_sources` then refuses the whole
    # render and says how many are missing, which is the honest outcome: the
    # operator asked for these photographs in this order.
    paths = [str(settings.data_dir / by_asset[a]) if a in by_asset else "" for a in asset_ids]

    hold = float(options.get("hold_seconds", theme.hold_seconds))
    transition = float(options.get("transition_seconds", theme.transition_seconds))
    directions = alternate_directions(len(paths))

    audio_path = ""
    audio_rel = str(options.get("audio_relpath", "") or "")
    if audio_rel:
        try:
            # The operator supplies their own licensed tracks; the path is
            # theirs, so it is validated against the data directory rather than
            # trusted.
            audio_path = str(safe_join(settings.data_dir, audio_rel))
        except PathValidationError:
            log.warning("slideshow.audio_rejected", slideshow_id=str(show.id), path=audio_rel)

    return RenderSpec(
        width=int(options.get("width", 1920)),
        height=int(options.get("height", 1080)),
        fps=int(options.get("fps", 30)),
        transition_seconds=transition,
        saturation=theme.saturation,
        contrast=theme.contrast,
        brightness=theme.brightness,
        audio_path=audio_path,
        slides=[
            Slide(path=path, seconds=hold, direction=directions[i]) for i, path in enumerate(paths)
        ],
    )


# (asset id, the asset's relative path, its library's root): plain values, so
# the file half can run in a thread, which must never read an ORM object.
RenderPlace = tuple[uuid.UUID, str, str]


async def plan_render_sources(
    db: AsyncSession, rows: Any
) -> tuple[list[RenderPlace], dict[uuid.UUID, str]]:
    """The database half of `_render_sources`: where each photograph lives,
    and the newest finished object-removal result of those that have one
    (asset id → path under the data folder). Touches no file. `rows` are
    (item, asset, library)."""
    from sqlalchemy import select

    from framefound.db.models import AssetInpaint

    ids = [asset.id for _item, asset, _library in rows]
    newest: dict[uuid.UUID, str] = {}
    if ids:
        removals = await db.execute(
            select(AssetInpaint.asset_id, AssetInpaint.relative_path)
            .where(AssetInpaint.asset_id.in_(ids), AssetInpaint.status == "ready")
            .order_by(AssetInpaint.asset_id, AssetInpaint.version)
        )
        for asset_id, relpath in removals.all():  # ascending: the newest version wins
            if relpath:
                newest[asset_id] = relpath
    places = [
        (asset.id, str(asset.relative_path), str(library.root_path))
        for _item, asset, library in rows
    ]
    return places, newest


def locate_render_sources(
    data_dir: Path, places: list[RenderPlace], removed: dict[uuid.UUID, str]
) -> dict[uuid.UUID, tuple[Path, bool]]:
    """The file half of `_render_sources`: every look at the data folder and
    at a library's share happens here (`safe_join` resolves the path, which
    stats each part of it). Blocking, so a caller on a server's event loop
    runs it in a thread with a time limit (`colour_jobs.render_sources`)."""
    sources: dict[uuid.UUID, tuple[Path, bool]] = {}
    for asset_id, relative_path, root_path in places:
        relpath = removed.get(asset_id)
        if relpath and (data_dir / relpath).is_file():
            sources[asset_id] = (data_dir / relpath, True)
            continue
        try:
            sources[asset_id] = (safe_join(local_root(root_path), relative_path), False)
        except (PathValidationError, UnmappedRoot):
            continue
    return sources


async def _render_sources(
    db: AsyncSession, data_dir: Path, rows: Any
) -> dict[uuid.UUID, tuple[Path, bool]]:
    """Where each photograph's render starts: its newest object-removal
    result if it has one, else the original. The bool is True for a removal
    result, which is already upright sRGB.

    Shared by export and auto-edit, so auto-edit judges exactly the pixels the
    zip will carry. It used to judge the original — the photograph with the
    removed trash can still in it. A source that fails path validation is
    left out; callers treat a missing entry as an unreadable photograph.

    The local model and the listing preview use the same two halves
    (`colour_jobs.render_sources`), so they judge the pixels Apply and the zip
    use. Here both halves run in turn: a worker owns its event loop, so a
    stat that waits on a share holds nothing else.
    """
    places, removed = await plan_render_sources(db, rows)
    return locate_render_sources(data_dir, places, removed)


@celery_app.task(
    name="framefound.export_listing_zip",
    queue="exports",
    # Deterministic work on local files: a failure will fail the same way
    # again, so retrying automatically would only burn the media queue.
    max_retries=0,
)
def export_listing_zip(
    listing_id: str,
    max_edge: int = 3840,
    quality: int = 85,
    naming: str = "seo",
    include_index: bool = True,
) -> None:
    """Write a listing's images as a numbered, named zip — the delivery
    package.

    The filenames are the product: MLS galleries display in upload order, so
    `01-front-exterior-…` sorting first *is* the feature, and the words after
    the number are what portals and search engines read. Numbering is
    contiguous over the images that actually export — a gallery with a hole
    in its sequence reads as a mistake, so an unreadable file is skipped,
    named in `export_error`, and the rest close ranks.

    With include_index, `_index/` carries the Photo Index (Markdown and CSV)
    and contact sheets. It is a folder so that selecting every JPEG at the
    top of the zip for an MLS upload never picks up a contact sheet.
    """
    import io
    import zipfile

    from PIL import Image

    from framefound.db.models import AssetEdit, Listing, ListingItem
    from framefound.media import contact_sheet, photo_index
    from framefound.media import develop as develop_lib
    from framefound.media.export_state import listing_fingerprint

    def _load_sky(name: str) -> Any:
        from PIL import Image

        sky_path = get_settings().data_dir / "skies" / name
        if "/" in name or "\\" in name or ".." in name or not sky_path.is_file():
            log.warning("listing.export_sky_missing", name=name)
            return None
        return Image.open(sky_path)

    def _mask_for(image: Any) -> Any:
        from framefound.ai.embeddings import EmbeddingUnavailable

        try:
            from framefound.ai import skyseg

            return skyseg.sky_mask(image)
        except EmbeddingUnavailable:
            # Degrade to colour-only rather than fail the export.
            log.warning("listing.export_no_segmentation")
            return None

    def to_jpeg(
        path: Path, recipe: dict[str, Any] | None, is_inpaint: bool = False
    ) -> tuple[bytes, Any]:
        # Upright (a sideways kitchen is not a feature) and flattened to sRGB
        # (MLS portals assume it; a ProPhoto JPEG goes dull the moment they
        # do) — by the same loader the editor preview uses, so the colours
        # the operator judged are the colours that ship.
        image = develop_lib.open_for_render(path, already_normalized=is_inpaint)
        width, height = image.size
        longest = max(width, height)
        if longest > max_edge:
            scale = max_edge / longest
            image = image.resize(
                (round(width * scale), round(height * scale)), Image.Resampling.LANCZOS
            )
        # The develop recipe, applied after the resize because every
        # adjustment is per-pixel and scale-free — same maths, quarter the
        # pixels. This is the moment "what you saw in the editor" becomes
        # "what the zip contains". Sky replacement rides along: same
        # segmentation, same compositor, same feathering as the preview the
        # operator approved.
        if recipe:
            image = develop_lib.render(image, recipe, load_sky=_load_sky, mask_for=_mask_for)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality, optimize=True)
        # The contact-sheet tile comes from this render, so the sheets show
        # the edits — and nothing is decoded twice.
        return out.getvalue(), contact_sheet.thumbnail(image) if include_index else None

    def sheet_jpeg(tiles: list[tuple[str, Any]], title: str) -> bytes:
        out = io.BytesIO()
        contact_sheet.compose(tiles, title).save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue()

    async def run() -> None:
        from sqlalchemy import select

        from framefound.ai.rooms import ROOM_LABELS

        settings = get_settings()
        engine = create_async_engine(settings.db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                listing = await db.get(Listing, uuid.UUID(listing_id))
                if listing is None:
                    log.warning("listing.gone", listing_id=listing_id)
                    return
                listing.export_status = "exporting"
                await db.commit()
                title = listing.name
                notes = listing.notes
                by_place = listing.file_naming == "place"
                suffix = listing.file_suffix or photo_index.default_suffix(listing.name)
                # Digested before the inputs are read, so a change made while
                # this runs leaves the finished zip stale — the safe direction.
                fingerprint = await listing_fingerprint(db, listing.id)

                rows = (
                    await db.execute(
                        select(ListingItem, Asset, Library)
                        .join(Asset, Asset.id == ListingItem.asset_id)
                        .join(Library, Library.id == Asset.library_id)
                        .where(
                            ListingItem.listing_id == listing.id,
                            Asset.media_type == "image",
                        )
                        .order_by(ListingItem.position, ListingItem.created_at)
                    )
                ).all()

                # Latest develop recipe per asset, one query for the set.
                edit_rows = (
                    await db.execute(
                        select(AssetEdit)
                        .where(AssetEdit.asset_id.in_([a.id for _, a, _l in rows]))
                        .order_by(AssetEdit.asset_id, AssetEdit.version)
                    )
                ).scalars()
                recipes: dict[uuid.UUID, dict[str, Any]] = {}
                for edit in edit_rows:  # ascending versions: last write wins
                    recipes[edit.asset_id] = develop_lib.clean_recipe(edit.recipe)

                # Object-removal results replace the original as the source.
                sources = await _render_sources(db, settings.data_dir, rows)

                # Built on this machine's own disk and moved to the export
                # store whole (storage/stores.py): a share that drops while
                # the zip is being written must not leave half of one under
                # the name the download serves.
                relative_path = f"exports/listings/{listing.id}.zip"
                zip_path = _scratch_dir() / f"export-{listing.id}.zip"
                megabytes = 0.0
                skipped: list[str] = []
                written = 0
                index_rows: list[photo_index.IndexRow] = []
                tiles: list[tuple[str, Any]] = []
                sheets: list[bytes] = []
                try:
                    await asyncio.to_thread(deriv.store_ready, "exports")
                    # JPEGs do not compress again; ZIP_STORED skips the wasted CPU.
                    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as archive:
                        for item, asset, _library in rows:
                            try:
                                source = sources.get(asset.id)
                                if source is None:
                                    raise PathValidationError("unresolvable source")
                                path, from_inpaint = source
                                data, tile = await asyncio.to_thread(
                                    to_jpeg, path, recipes.get(asset.id), from_inpaint
                                )
                            except Exception:
                                skipped.append(asset.filename)
                                log.warning(
                                    "listing.export_skip",
                                    listing_id=listing_id,
                                    filename=asset.filename,
                                )
                                continue
                            written += 1
                            room = item.room if item.room in ROOM_LABELS else ""
                            name = photo_index.export_filename(
                                written,
                                len(rows),
                                slug=item.slug,
                                room=room,
                                suffix=suffix,
                                naming=naming,
                                by_place=by_place,
                            )
                            archive.writestr(name, data)
                            if not include_index:
                                continue
                            index_rows.append(
                                photo_index.IndexRow(
                                    number=written,
                                    filename=name,
                                    caption=item.caption,
                                    room_label=ROOM_LABELS.get(room, ""),
                                    original=asset.filename,
                                    edited=asset.id in recipes,
                                )
                            )
                            # Flushed a sheet at a time: a 400-photo listing
                            # holds twenty thumbnails, not four hundred.
                            tiles.append((name.removesuffix(".jpg"), tile))
                            if len(tiles) == contact_sheet.PER_SHEET:
                                sheets.append(await asyncio.to_thread(sheet_jpeg, tiles, title))
                                tiles = []
                        if not written:
                            raise RuntimeError("No image in this listing could be read")
                        if include_index:
                            if tiles:
                                sheets.append(await asyncio.to_thread(sheet_jpeg, tiles, title))
                            for number, sheet in enumerate(sheets, start=1):
                                archive.writestr(f"_index/sheet{number:02d}.jpg", sheet)
                            archive.writestr(
                                "_index/Photo Index.md",
                                photo_index.index_markdown(title, notes, index_rows),
                            )
                            archive.writestr(
                                "_index/photo-index.csv", photo_index.index_csv(index_rows)
                            )
                    megabytes = round(zip_path.stat().st_size / 1024**2, 1)
                    # Asked again with the zip whole: the store may have
                    # gone while it was made, or be in the last steps of a
                    # move (waited for; the zip then goes where exports now
                    # live).
                    await asyncio.to_thread(deriv.store_ready, "exports")
                    await asyncio.to_thread(
                        stores.put_in_place, zip_path, stores.path_for(relative_path)
                    )
                except deriv.OutOfSpace as exc:
                    # Nothing wrong with the listing: the export store is
                    # away or being moved. "Failed" is the status the page
                    # shows a reason for and offers Export again on.
                    await db.rollback()
                    zip_path.unlink(missing_ok=True)
                    listing.export_status = "failed"
                    listing.export_error = str(exc)[:500]
                    await db.commit()
                    log.warning("listing.export_paused", listing_id=listing_id, reason=str(exc))
                except Exception as exc:
                    await db.rollback()
                    zip_path.unlink(missing_ok=True)
                    listing.export_status = "failed"
                    listing.export_error = str(exc)[:500]
                    await db.commit()
                    log.error("listing.export_failed", listing_id=listing_id, error=str(exc)[:300])
                    raise
                else:
                    listing.export_status = "ready"
                    listing.export_relpath = relative_path
                    listing.export_fingerprint = fingerprint
                    listing.exported_at = datetime.now(UTC)
                    listing.export_error = (
                        (
                            f"{len(skipped)} could not be read and were left out: "
                            + ", ".join(skipped[:5])
                        )[:500]
                        if skipped
                        else None
                    )
                    await db.commit()
                    log.info(
                        "listing.exported",
                        listing_id=listing_id,
                        images=written,
                        skipped=len(skipped),
                        megabytes=megabytes,
                    )
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(
    name="framefound.inpaint_asset",
    queue="exports",
    # Deterministic per input; retrying an 18-second model run on the same
    # pixels produces the same result or the same failure.
    max_retries=0,
)
def inpaint_asset(inpaint_id: str) -> None:
    """Run one queued object removal.

    The base is the previous inpaint result when there is one, otherwise the
    original — orientation-applied and flattened to sRGB exactly once, on
    first entry into the chain, so every later round and every render reads
    pixels that already agree about which way is up.
    """
    import base64
    import io as io_module

    from PIL import Image

    from framefound.ai.inpaint import remove_region
    from framefound.db.models import AssetInpaint
    from framefound.media import develop as develop_lib

    async def run() -> None:
        import numpy as np

        settings = get_settings()
        engine = create_async_engine(settings.db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                from sqlalchemy import select

                row = await db.get(AssetInpaint, uuid.UUID(inpaint_id))
                if row is None:
                    log.warning("inpaint.gone", inpaint_id=inpaint_id)
                    return
                row.status = "running"
                await db.commit()

                try:
                    asset = await db.get(Asset, row.asset_id)
                    if asset is None:
                        raise RuntimeError("Asset no longer exists")

                    previous = (
                        await db.execute(
                            select(AssetInpaint)
                            .where(
                                AssetInpaint.asset_id == row.asset_id,
                                AssetInpaint.status == "ready",
                                AssetInpaint.version < row.version,
                            )
                            .order_by(AssetInpaint.version.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()

                    # Resolve the base path on the loop, decode off it.
                    if previous is not None and previous.relative_path:
                        base_path = settings.data_dir / previous.relative_path
                        first_round = False
                    else:
                        library = await db.get(Library, asset.library_id)
                        if library is None:
                            raise RuntimeError("Library no longer exists")
                        base_path = safe_join(local_root(library.root_path), asset.relative_path)
                        first_round = True

                    def work() -> str:
                        # The first round makes the original upright and sRGB,
                        # once; later rounds read results that already are.
                        image = develop_lib.open_for_render(
                            base_path, already_normalized=not first_round
                        )
                        png = base64.b64decode(row.mask_meta["png_base64"])
                        with Image.open(io_module.BytesIO(png)) as m:
                            mask_img = m.convert("L").resize(image.size, Image.Resampling.BILINEAR)
                        mask = np.asarray(mask_img, dtype=np.float32) / 255.0

                        result = remove_region(image, mask)
                        out_dir = settings.data_dir / "inpaint" / str(asset.id)
                        out_dir.mkdir(parents=True, exist_ok=True)
                        relpath = f"inpaint/{asset.id}/v{row.version}.jpg"
                        result.save(settings.data_dir / relpath, "JPEG", quality=95)
                        return relpath

                    row.relative_path = await asyncio.to_thread(work)
                except Exception as exc:
                    await db.rollback()
                    row.status = "failed"
                    row.error = str(exc)[:500]
                    await db.commit()
                    log.error("inpaint.failed", inpaint_id=inpaint_id, error=str(exc)[:300])
                    raise
                else:
                    row.status = "ready"
                    row.error = None
                    await db.commit()
                    log.info(
                        "inpaint.done",
                        asset_id=str(row.asset_id),
                        version=row.version,
                    )
        finally:
            await engine.dispose()

    asyncio.run(run())


def proposal_as_seen(made: datetime | None, seen: datetime) -> bool:
    """Whether a stored proposal is still the one the operator was shown.

    `seen` is the `made_at` the page read (`api/v1/listing_suggestions.py`
    gives it to the second, in UTC), so the stored moment is compared at the
    same precision. Asking again rewrites the row with a new moment; a row
    rewritten within the same second as the one shown would pass, which no
    operator can do by hand.
    """
    if made is None:
        return False
    stored = made.replace(tzinfo=UTC) if made.tzinfo is None else made.astimezone(UTC)
    shown = seen.replace(tzinfo=UTC) if seen.tzinfo is None else seen.astimezone(UTC)
    return stored.replace(microsecond=0) == shown.replace(microsecond=0)


def left_for_newer_proposals(count: int) -> str:
    """The one sentence Apply gives for photographs it left because the local
    model suggested something new for them after the operator looked."""
    if count == 1:
        return (
            "1 photograph was left because the local model made a new suggestion "
            "for it after you looked."
        )
    return (
        f"{count} photographs were left because the local model made new suggestions "
        "for them after you looked."
    )


@celery_app.task(
    name="framefound.ai_edit_listing",
    # media rather than metadata: sky compositing needs the segmentation
    # model, and worker-media mounts the models cache.
    queue="exports",
    # Network-bound and idempotent-ish (a rerun writes new recipe versions,
    # which is the operator pressing the button again). No auto-retry: a
    # failing API fails the same way, and the per-photo loop already
    # continues past individual failures.
    max_retries=0,
)
def ai_edit_listing(
    listing_id: str,
    sky_name: str | None = None,
    mode: str = "ai",
    options: dict[str, Any] | None = None,
) -> None:
    """Auto-edit a listing's photographs.

    mode "ai": the recipe-picker judges each photograph, and names it in the
    same call (caption and file-name slug). mode "preset": the tuned listing
    preset, no network at all. Either way, when the operator chose a sky it
    is composited wherever segmentation finds enough sky — interiors pass
    through untouched, which is what makes one choice safe across a whole
    shoot.

    mode "describe": name the photographs without editing them — for a shoot
    whose editing still happens elsewhere. Photographs whose names the
    operator confirmed are skipped: nothing would change, and each one is a
    paid API call.

    mode "local": apply what the local model already proposed
    (`listing_edit_suggestions` rows still `proposed`; asking it is a job on
    the local-AI lane, `processing/colour_jobs.py`). Nothing here talks to a
    model or reads a key: the tone is the learned look's, or the preset's;
    the straightening and the name are the stored proposal's. `options`
    (read only in this mode): `item_ids` (the photographs the operator
    ticked; None = every proposal), `straighten`, `names`, `sky`
    ("suggested": only where the model would replace it; "all": wherever
    segmentation finds sky), `user_id` (who pressed Apply) and `made_at`
    (item id → when the proposal the operator saw was made; absent from older
    clients, and then nothing is compared). Each applied proposal becomes
    `applied` with the version it wrote, in the same commit; one the model
    replaced after the operator looked, or while this ran, is left waiting,
    and the run's message says how many and why.

    Sequential by design: the point is per-photo judgment, not throughput,
    and one preview in flight at a time keeps the operator's API bill and
    rate limits boring. Failures on individual photos are logged and
    skipped - 40 edited and 2 skipped beats 0 edited and an exception.
    """
    from PIL import Image
    from sqlalchemy.exc import IntegrityError

    from framefound.ai import recipe_picker
    from framefound.db.models import AssetEdit, Listing, ListingEditSuggestion, ListingItem
    from framefound.media import develop as develop_lib
    from framefound.media import photo_judge
    from framefound.media.maps_store import load_ai_edit_config

    local = mode == "local"
    chosen = options or {}
    # Absent for every message queued before the local mode existed, and
    # unread by the other modes.
    straighten = bool(chosen.get("straighten", True))
    rename = bool(chosen.get("names", True))
    sky_everywhere = chosen.get("sky") == "all"
    ticked = chosen.get("item_ids")
    decided_by = uuid.UUID(chosen["user_id"]) if chosen.get("user_id") else None
    # What the operator saw when they pressed Apply. Asking again between the
    # press and this read rewrites a row in place; applying it would edit a
    # photograph with values nobody looked at (L4-web2's race).
    seen: dict[uuid.UUID, datetime] = {
        uuid.UUID(str(item)): datetime.fromisoformat(str(moment))
        for item, moment in (chosen.get("made_at") or {}).items()
    }

    def _sky_fraction_for(source: Path, normalized: bool) -> float:
        """How much sky a photograph has, or 0.0 when segmentation is not
        installed — the sky is then simply not added, and the colour edit
        still lands."""
        try:
            from framefound.ai import skyseg

            small = develop_lib.open_for_render(source, already_normalized=normalized)
            small.thumbnail((768, 768), Image.Resampling.BILINEAR)
            return skyseg.sky_fraction(small)
        except Exception:
            return 0.0

    def build_preview(source: Path, normalized: bool) -> bytes:
        return recipe_picker.preview_bytes(
            develop_lib.open_for_render(source, already_normalized=normalized)
        )

    def analyse(source: Path, normalized: bool, look: Any) -> tuple[bytes, dict[str, float]]:
        """One decode for both jobs: the preview the model sees, and the
        learned look's tone for this photograph."""
        from framefound.media import looks

        image = develop_lib.open_for_render(source, already_normalized=normalized)
        image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        return recipe_picker.preview_bytes(image), looks.predict(look, image)

    def tone_of(source: Path, normalized: bool, look: Any) -> dict[str, float]:
        """The learned look's tone alone, decoded at the size the proposal's
        preview predicts it at, so what lands is what the operator saw."""
        from framefound.media import looks

        image = develop_lib.open_for_render(source, already_normalized=normalized, max_edge=1024)
        image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        return looks.predict(look, image)

    async def run() -> None:
        from sqlalchemy import String, cast, func, select, update

        # Imported here, not at the top: colour_jobs imports this module.
        from framefound.processing import colour_jobs

        # When a proposal was made, as the database's own text. Asking again
        # rewrites the same row with a new `created_at`, so this tells Apply
        # whether the row is still the proposal it read. Text, not a datetime:
        # SQLite keeps a stamp it made itself without the microseconds a bound
        # datetime carries, so the two would never compare equal.
        proposal_stamp = cast(ListingEditSuggestion.created_at, String)

        settings = get_settings()
        engine = create_async_engine(settings.db_url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                listing = await db.get(Listing, uuid.UUID(listing_id))
                if listing is None:
                    log.warning("ai_edit.listing_gone", listing_id=listing_id)
                    return
                listing_uuid = listing.id

                async def set_state(state: str, message: str = "") -> None:
                    # A bulk UPDATE: nothing loaded can be expired by it, and
                    # the page reads the state on its next poll.
                    await db.execute(
                        update(Listing)
                        .where(Listing.id == listing_uuid)
                        .values(ai_edit_state=state, ai_edit_message=message[:300])
                    )
                    await db.commit()

                await set_state("running")
                config = await load_ai_edit_config(db)
                describe_only = mode == "describe"
                use_ai = mode in ("ai", "describe") and config.ready
                if describe_only and not use_ai:
                    # The endpoint refuses this; a key removed between the
                    # request and this worker picking it up lands here.
                    log.warning("ai_edit.describe_without_key", listing_id=listing_id)
                    await set_state("failed", "No Anthropic key is configured (Security page)")
                    return
                api_key = config.api_key() if use_ai else ""
                model = config.model
                # The operator's learned look sets the tone when installed
                # (media/looks.py); the model keeps straightening and naming.
                from framefound.media import looks

                look = None if describe_only else looks.load(settings.data_dir)

                async def save_naming(item_id: uuid.UUID, naming: dict[str, str]) -> None:
                    if not (naming["caption"] or naming["slug"]):
                        return
                    # A bulk UPDATE rather than an ORM write: nothing here is
                    # loaded that a rollback could expire, and the WHERE is
                    # the confirmed-never-overwritten rule in one place.
                    await db.execute(
                        update(ListingItem)
                        .where(
                            ListingItem.id == item_id,
                            ListingItem.naming_source != "confirmed",
                        )
                        .values(
                            caption=naming["caption"],
                            slug=naming["slug"],
                            naming_source="suggested",
                            named_at=datetime.now(UTC),
                        )
                    )
                    await db.commit()

                rows = (
                    await db.execute(
                        select(ListingItem, Asset, Library)
                        .join(Asset, Asset.id == ListingItem.asset_id)
                        .join(Library, Library.id == Asset.library_id)
                        .where(
                            ListingItem.listing_id == listing.id,
                            Asset.media_type == "image",
                        )
                        .order_by(ListingItem.position)
                    )
                ).all()
                # The local mode's proposals, as plain values for the same
                # reason as `photos` below: only those still waiting, and only
                # the photographs the operator ticked.
                proposals: dict[uuid.UUID, Any] = {}
                newer: list[uuid.UUID] = []
                if local:
                    wanted = select(
                        ListingEditSuggestion.item_id,
                        ListingEditSuggestion.id,
                        ListingEditSuggestion.rotate,
                        ListingEditSuggestion.keystone,
                        ListingEditSuggestion.sky_worth_replacing,
                        ListingEditSuggestion.caption,
                        ListingEditSuggestion.slug,
                        ListingEditSuggestion.created_at,
                        proposal_stamp.label("stamp"),
                    ).where(
                        ListingEditSuggestion.listing_id == listing_uuid,
                        ListingEditSuggestion.state == colour_jobs.PROPOSED,
                    )
                    if ticked is not None:
                        wanted = wanted.where(
                            ListingEditSuggestion.item_id.in_([uuid.UUID(str(i)) for i in ticked])
                        )
                    proposals = {row.item_id: row for row in (await db.execute(wanted)).all()}
                    # A proposal made after the operator looked is not the one
                    # they ticked: left waiting for them to look again. From
                    # here to the commit, the stamp below keeps it so.
                    newer = [
                        item
                        for item, row in proposals.items()
                        if item in seen and not proposal_as_seen(row.created_at, seen[item])
                    ]
                    for item in newer:
                        del proposals[item]
                    rows = [row for row in rows if row[0].id in proposals]
                sources = await _render_sources(db, settings.data_dir, rows)
                # Plain values, taken before the loop: a failed photograph
                # rolls the session back, which expires every ORM object in
                # it, and touching an expired attribute from async code raises
                # — so the first failure used to end the whole run, not skip
                # one photograph.
                photos = [
                    (item.id, asset.id, asset.filename, sources.get(asset.id))
                    for item, asset, _lib in rows
                    if not (describe_only and item.naming_source == "confirmed")
                ]

                edited = skipped = 0
                first_problem = ""  # the first skip's reason, for the page
                stopped = ""  # set when the API says no further call can work
                # What the API says each call cost, summed per run: the cost
                # of an auto-edit is measured, not estimated from a price
                # sheet and a guess at the prompt size.
                tokens: dict[str, int] = {}

                def count(usage: dict[str, int] | None) -> None:
                    for key, value in (usage or {}).items():
                        tokens[key] = tokens.get(key, 0) + int(value)

                from framefound.ai import spend

                for item_id, asset_id, filename, source in photos:
                    if use_ai:
                        # The monthly cap is checked before the call that
                        # would cross it, from the ledger of what every
                        # call so far actually cost.
                        try:
                            await spend.check_budget(
                                db, config.monthly_budget_usd, spend.estimate_call(model)
                            )
                        except spend.BudgetExceeded as exc:
                            stopped = str(exc)[:200]
                            break
                    try:
                        if source is None:
                            raise PathValidationError("unresolvable source")
                        path, normalized = source
                        if describe_only:
                            preview = await asyncio.to_thread(build_preview, path, normalized)
                            described = await asyncio.to_thread(
                                recipe_picker.describe_photo, preview, api_key, model
                            )
                            count(described.get("usage"))
                            await spend.record(
                                db,
                                purpose=spend.DESCRIBE,
                                model=model,
                                usage=described.get("usage"),
                                asset_id=asset_id,
                            )
                            await db.commit()
                            await save_naming(item_id, described)
                            edited += 1
                            continue
                        naming: dict[str, str] | None = None
                        learned: dict[str, float] | None = None
                        proposal = proposals.get(item_id)
                        if proposal is not None:
                            # The local mode: the model was asked on its own
                            # lane, and the operator ticked what it said. The
                            # tone is decided exactly as the other modes decide
                            # it (photo_judge.proposed_recipe).
                            tone = (
                                await asyncio.to_thread(tone_of, path, normalized, look)
                                if look is not None
                                else None
                            )
                            recipe = photo_judge.proposed_recipe(
                                tone,
                                float(proposal.rotate or 0.0),
                                float(proposal.keystone or 0.0),
                                straighten=straighten,
                            )
                            if rename:
                                naming = {
                                    "caption": proposal.caption or "",
                                    "slug": proposal.slug or "",
                                }
                        elif look is not None:
                            preview, learned = await asyncio.to_thread(
                                analyse, path, normalized, look
                            )
                        elif use_ai:
                            preview = await asyncio.to_thread(build_preview, path, normalized)
                        if use_ai:
                            picked = await asyncio.to_thread(
                                recipe_picker.pick_recipe, preview, api_key, model
                            )
                            recipe = dict(picked["recipe"])
                            count(picked.get("usage"))
                            await spend.record(
                                db,
                                purpose=spend.RECIPE,
                                model=model,
                                usage=picked.get("usage"),
                                asset_id=asset_id,
                            )
                            await db.commit()
                            naming = {
                                "caption": picked.get("caption", ""),
                                "slug": picked.get("slug", ""),
                            }
                        elif proposal is None:
                            recipe = dict(develop_lib.LISTING_PRESET)
                        if learned is not None:
                            recipe = looks.combine(learned, recipe)

                        # The model's sky verdict narrows the operator's pick
                        # and never makes one: no sky chosen, no sky added.
                        if sky_name and (
                            proposal is None or sky_everywhere or proposal.sky_worth_replacing
                        ):
                            fraction = await asyncio.to_thread(_sky_fraction_for, path, normalized)
                            if fraction >= 0.04:
                                recipe["sky"] = {"name": sky_name}
                        cleaned = develop_lib.clean_recipe(recipe)
                        for _attempt in range(3):
                            version = (
                                await db.execute(
                                    select(func.coalesce(func.max(AssetEdit.version), 0)).where(
                                        AssetEdit.asset_id == asset_id
                                    )
                                )
                            ).scalar_one() + 1
                            db.add(AssetEdit(asset_id=asset_id, version=version, recipe=cleaned))
                            try:
                                if proposal is not None:
                                    # In the edit's own commit: a proposal is
                                    # never marked applied without the version
                                    # it wrote, nor a version left unrecorded.
                                    # Only the proposal that was read: asking
                                    # again (redo) on the other lane can
                                    # replace the row while this photograph
                                    # renders, and marking the new one would
                                    # record values this edit never used and
                                    # take it off the waiting list. A row
                                    # dismissed meanwhile is still marked: the
                                    # edit is made, and its row must say so.
                                    marked: Any = await db.execute(
                                        update(ListingEditSuggestion)
                                        .where(
                                            ListingEditSuggestion.id == proposal.id,
                                            proposal_stamp == proposal.stamp,
                                        )
                                        .values(
                                            state=colour_jobs.APPLIED,
                                            applied_version=version,
                                            decided_at=datetime.now(UTC),
                                            decided_by=decided_by,
                                        )
                                        .execution_options(synchronize_session=False)
                                    )
                                    if not marked.rowcount:
                                        # The outer handler rolls this
                                        # photograph's version back and counts
                                        # it skipped; the new proposal waits.
                                        raise RuntimeError(
                                            "its suggestion changed while applying — apply it again"
                                        )
                                await db.commit()
                                break
                            except IntegrityError:
                                # Another run (a second tab, a double press)
                                # took this version first; take the next one
                                # rather than lose this edit in silence.
                                await db.rollback()
                        else:
                            raise RuntimeError("Could not allocate a recipe version")
                        if naming:
                            await save_naming(item_id, naming)
                        edited += 1
                    except Exception as exc:
                        await db.rollback()
                        skipped += 1
                        first_problem = first_problem or f"{filename}: {str(exc)[:160]}"
                        log.warning(
                            "ai_edit.photo_skipped",
                            filename=filename,
                            error=str(exc)[:200],
                        )
                        if isinstance(exc, recipe_picker.RecipePickUnavailable) and exc.fatal:
                            # No credit, a bad key, a model the key cannot
                            # use: every remaining call fails the same way.
                            stopped = str(exc)[:200]
                            break
                verb = "named" if describe_only else "edited"
                if stopped:
                    await set_state(
                        "failed", f"Stopped after {edited} of {len(photos)} {verb}: {stopped}"
                    )
                else:
                    summary = f"{edited} {verb}"
                    if skipped:
                        summary += f", {skipped} skipped — first: {first_problem}"
                    if newer:
                        summary += f". {left_for_newer_proposals(len(newer))}"
                    await set_state("done" if edited or not photos else "failed", summary)
                log.info(
                    "ai_edit.finished",
                    listing_id=listing_id,
                    mode=mode,
                    model=model if use_ai else "",
                    look_examples=len(look.recipes) if look is not None else 0,
                    edited=edited,
                    skipped=skipped,
                    stopped=stopped,
                    **{f"tokens_{key}": value for key, value in tokens.items()},
                )
        finally:
            await engine.dispose()

    asyncio.run(run())


@celery_app.task(
    name="framefound.collect_training_pairs",
    queue="exports",
    # Idempotent and nightly: a failed pass is simply the next night's work.
    max_retries=0,
)
def collect_training_pairs() -> None:
    """Pair every finished photo that shipped with its original, for
    training FrameFound's own editing (training/pairs.py). Finals on the
    NAS are read from the catalogue; finals on Google Drive are downloaded
    when the Drive integration is configured with folders to watch."""
    from sqlalchemy import select

    from framefound.db.models import Derivative
    from framefound.integrations.gdrive import GdriveClient
    from framefound.media.maps_store import load_gdrive_config
    from framefound.training import pairs as pairs_lib

    async def run() -> None:
        settings = get_settings()
        engine = create_async_engine(settings.db_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                rows: list[tuple[str, str, str | None]] = [
                    (str(asset_id), relative_path, thumbnail)
                    for asset_id, relative_path, thumbnail in (
                        await db.execute(
                            select(Asset.id, Asset.relative_path, Derivative.relative_path)
                            .join(Derivative, Derivative.asset_id == Asset.id)
                            .where(Asset.media_type == "image", Derivative.kind == "thumbnail")
                        )
                    ).all()
                ]
                config = await load_gdrive_config(db)
        finally:
            await engine.dispose()
        client = None
        if config.ready and config.training_folder_ids:
            client = GdriveClient(config.service_account())
        try:
            await asyncio.to_thread(
                pairs_lib.collect, rows, settings.data_dir, client, config.training_folder_ids
            )
        finally:
            if client is not None:
                client.close()

    asyncio.run(run())
