"""System status endpoints (authenticated)."""

import asyncio
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from framefound import __version__
from framefound.auth.deps import CurrentUser, DbDep, SettingsDep
from framefound.celery_app import queue_keys
from framefound.config import Settings
from framefound.db.models import Asset, Derivative, Job, Library, catalogued
from framefound.local_models import availability as local_ai_availability
from framefound.local_models import jobs as local_ai_jobs
from framefound.processing import health as stage_checks
from framefound.storage import stores
from framefound.storage.reachability import unreachable_reason

log = structlog.get_logger()
router = APIRouter(prefix="/system", tags=["system"])

# The backup service writes one archive a day; a day and a half without a
# new one means it has stopped.
BACKUP_STALE_HOURS = 36

# The alerts banner asks for volumes on every page. Free space and
# reachability do not change by the second, so one answer is reused for a
# while; a share that disappears is still reported within this long.
VOLUMES_CACHE_S = 30.0
PROBE_TIMEOUT_S = 10.0
# Keyed by the exact set of targets so a library added or renamed, or a
# count that changed, is probed afresh rather than answered from memory.
_VolumesKey = tuple[tuple[str, Path, int | None], ...]
_VOLUMES_CACHE: dict[_VolumesKey, tuple[float, list["VolumeStatus"]]] = {}

# Order is the pipeline order, so the dashboard reads as a flow rather than
# an alphabetical list.  must be here or the slowest stage in the
# system would be invisible on the page built to show what is happening.
QUEUES = (
    "metadata",
    "visuals",
    "frames",
    "vision",
    "transcribe",
    "media",
    "exports",
    "default",
)


class ComponentStatus(BaseModel):
    status: str  # ok | error | unconfigured
    detail: str | None = None


class VolumeStatus(BaseModel):
    label: str
    path: str
    total_gb: float
    free_gb: float
    used_percent: float
    # ok | low | full | unreachable
    status: str
    detail: str


class BackupStatus(BaseModel):
    status: str  # ok | stale | missing
    last_backup_at: datetime | None
    detail: str


class HealthReport(BaseModel):
    version: str
    database: ComponentStatus
    queue: ComponentStatus
    data_dir_free_gb: float | None
    volumes: list[VolumeStatus]
    backup: BackupStatus


@router.get("/health", response_model=HealthReport)
async def system_health(_user: CurrentUser, db: DbDep, settings: SettingsDep) -> HealthReport:
    try:
        await db.execute(text("SELECT 1"))
        database = ComponentStatus(status="ok")
    except Exception:  # pragma: no cover - depends on infra
        log.warning("health.database_error", exc_info=True)
        database = ComponentStatus(status="error", detail="Database is not reachable")

    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(  # type: ignore[no-untyped-call, unused-ignore]
            settings.redis_url, socket_connect_timeout=2
        )
        try:
            await client.ping()
            queue = ComponentStatus(status="ok")
        finally:
            await client.aclose()
    except ModuleNotFoundError:
        queue = ComponentStatus(status="unconfigured", detail="Queue support not installed")
    except Exception:  # pragma: no cover - depends on infra
        log.warning("health.queue_error", exc_info=True)
        queue = ComponentStatus(status="error", detail="Job queue is not reachable")

    try:
        usage = shutil.disk_usage(settings.data_dir)
        free_gb: float | None = round(usage.free / 1024**3, 1)
    except OSError:
        free_gb = None

    return HealthReport(
        version=__version__,
        database=database,
        queue=queue,
        data_dir_free_gb=free_gb,
        volumes=await _volumes(db, settings),
        backup=_backup_status(settings),
    )


def _backup_status(settings: SettingsDep) -> BackupStatus:
    """The newest archive the backup service wrote into the data directory.

    Added after the install went eight weeks with no backup at all: the
    backup command existed and worked, and nothing ever ran it.
    """
    folder = Path(settings.data_dir) / "backups"
    try:
        archives = [(p.stat().st_mtime, p) for p in folder.glob("framefound-*.tar.gz")]
    except OSError:
        archives = []
    if not archives:
        return BackupStatus(
            status="missing",
            last_backup_at=None,
            detail=(
                "No automatic backup exists. The catalogue — names, tags, listings, "
                "edits — lives only in the database until one does."
            ),
        )
    newest = datetime.fromtimestamp(max(archives)[0], tz=UTC)
    hours = (datetime.now(UTC) - newest).total_seconds() / 3600
    if hours > BACKUP_STALE_HOURS:
        return BackupStatus(
            status="stale",
            last_backup_at=newest,
            detail=(
                f"The newest backup is {hours / 24:.0f} days old; the backup service has stopped."
            ),
        )
    return BackupStatus(status="ok", last_backup_at=newest, detail="")


async def _volumes(db: DbDep, settings: SettingsDep) -> list[VolumeStatus]:
    """Every volume FrameFound depends on, and whether it is actually there.

    Written when the install went from one disk to two. With a single volume
    "the disk is full" was unambiguous. With derivatives on one disk, the
    database on another and originals on a pair of network shares, the same
    condition now surfaces as unrelated-looking failures — proxies pausing,
    basemap extracts dying, a slideshow render failing partway — and no page
    said which disk ran out.

    A library root that has become unreachable is the more insidious case: the
    mount is gone, the directory it was mounted on still exists and is empty,
    and a scan reports every asset as missing. Distinguishing "the share is
    down" from "somebody deleted the footage" is the entire point of listing
    them here.

    Which this function once failed to do for 39 days: `disk_usage()` on an
    empty mountpoint succeeds — it measures whatever disk the directory sits
    on — so two unmounted NAS libraries reported as healthy under the VM's
    own root disk. Reachability is now asked directly (storage/reachability.py)
    before any space is measured.
    """
    from framefound.db.models import Library

    floor = settings.min_free_gb
    # The third element is how many files the catalogue holds there — it is
    # what makes an empty library folder alarming — or None for system disks.
    targets: list[tuple[str, Path, int | None]] = [
        ("Derivatives", Path(settings.data_dir), None),
        # The database's own volume is not mounted in this container, so it
        # used to be listed as "unreachable" on every load: a permanent false
        # alarm that teaches the page to be ignored. The container root sits
        # on the Docker disk, which is where the database volume lives.
        ("System disk (database)", Path("/"), None),
    ]
    counts: dict[uuid.UUID, int] = {
        library_id: count
        for library_id, count in (
            await db.execute(select(Asset.library_id, func.count()).group_by(Asset.library_id))
        ).all()
    }
    libraries = (await db.execute(select(Library).order_by(Library.name))).scalars().all()
    for library in libraries:
        targets.append((library.name, Path(library.root_path), int(counts.get(library.id, 0))))
    # A kind of bulk storage that lives somewhere of its own
    # (storage/stores.py) is on a drive or share that can be away. Listed
    # last: on the same share as a library it is the same volume, and the
    # library's name is the more useful label for it.
    store_probes = _store_probes(settings)
    targets.extend((label, path, None) for path, (label, _probe) in store_probes.items())

    cache_key = tuple(targets)
    cached = _VOLUMES_CACHE.get(cache_key)
    if cached is not None and time.monotonic() - cached[0] < VOLUMES_CACHE_S:
        return cached[1]

    # Off the event loop, and all at once. Each probe is a directory read and
    # a statvfs on a network share; on a share that has hung they block for
    # the SMB timeout, and on 2026-10-12 one of them held the whole API for
    # 59 seconds (api.event_loop_blocked, this file) because the alerts
    # banner asks on every page. A probe that does not answer in time is
    # reported as unreachable rather than waited for.
    async def probe(path: Path, known: int | None) -> tuple[str | None, Any]:
        try:
            if path in store_probes:
                check = asyncio.to_thread(store_probes[path][1])
            else:
                check = asyncio.to_thread(_probe_volume, path, known)
            return await asyncio.wait_for(check, PROBE_TIMEOUT_S)
        except TimeoutError:
            return f"This location did not answer within {PROBE_TIMEOUT_S:.0f} seconds.", None

    probes = await asyncio.gather(*(probe(path, known) for _label, path, known in targets))

    seen: set[str] = set()
    out: list[VolumeStatus] = []
    for (label, path, _known), (reason, usage) in zip(targets, probes, strict=True):
        if reason is not None:
            out.append(
                VolumeStatus(
                    label=label,
                    path=str(path),
                    total_gb=0.0,
                    free_gb=0.0,
                    used_percent=0.0,
                    status="unreachable",
                    detail=(
                        f"{reason} The catalogue is intact — search and thumbnails still "
                        "work — and everything recovers when the share comes back."
                    ),
                )
            )
            continue

        # Two libraries on one share report the same device; showing it twice
        # would imply two problems where there is one.
        key = f"{usage.total}:{usage.free}"
        if key in seen:
            continue
        seen.add(key)

        free_gb_here = usage.free / 1024**3
        used_percent = (
            round(100 * (usage.total - usage.free) / usage.total, 1) if usage.total else 0.0
        )
        if free_gb_here < floor:
            status, detail = (
                "full",
                (
                    f"Below the {floor:.0f} GB floor, so derivative generation is paused. "
                    "The catalogue and originals are unaffected."
                ),
            )
        elif free_gb_here < floor * 3:
            status, detail = "low", "Approaching the floor at which generation pauses."
        else:
            status, detail = "ok", ""

        out.append(
            VolumeStatus(
                label=label,
                path=str(path),
                total_gb=round(usage.total / 1024**3, 1),
                free_gb=round(free_gb_here, 1),
                used_percent=used_percent,
                status=status,
                detail=detail,
            )
        )
    _VOLUMES_CACHE.clear()
    _VOLUMES_CACHE[cache_key] = (time.monotonic(), out)
    return out


# How each kind's own folder is named in the volume list and the banner.
# The model library is not here: nothing reads it yet, and a banner about a
# folder nothing depends on teaches the banner to be ignored.
_STORE_LABELS = {
    "proxies": "Proxies",
    "renders": "Slideshow videos",
    "exports": "Listing exports",
    "basemaps": "Basemaps",
    "backups": "Backup copies",
}
_Probe = Callable[[], tuple[str | None, Any]]


def _store_probes(settings: SettingsDep) -> dict[Path, tuple[str, _Probe]]:
    """A volume for every place bulk storage lives other than this machine's
    own disk: folder -> (label, how to ask whether it is there).

    The kinds that live in the bulk folder are one entry, not five. They
    are one drive, and when it is unplugged the banner should say "Bulk
    storage is unreachable" once, not name every kind in turn. A kind with a
    folder of its own somewhere else gets its own entry."""
    bulk = stores.bulk_root(settings)
    shared: dict[Path, tuple[str, _Probe]] = {}
    own: dict[Path, tuple[str, _Probe]] = {}
    for kind, label in _STORE_LABELS.items():
        if not stores.is_separate(kind, settings):
            continue
        root = stores.kind_folder(kind, settings)
        if bulk is not None and root == bulk / kind:
            shared[bulk] = ("Bulk storage", partial(_probe_marked, bulk))
        elif kind == "proxies":
            own[root] = (label, partial(_probe_proxy_store, root))
        else:
            own.setdefault(root, (label, partial(_probe_store, kind, root, settings)))
    return shared | {path: probe for path, probe in own.items() if path not in shared}


def _probe_marked(path: Path, marker: str = stores.BULK_STORE_MARKER) -> tuple[str | None, Any]:
    """A store is there only if its marker is: without that test
    `disk_usage` would happily measure whatever disk an empty mountpoint
    sits on, the mistake `_volumes` describes."""
    try:
        marked = (path / marker).is_file()
    except OSError:
        marked = False
    if not marked:
        return "This drive or share is not connected.", None
    return _probe_volume(path, None)


def _probe_proxy_store(path: Path) -> tuple[str | None, Any]:
    """`_probe_marked` for the proxy store, which has a marker of its own."""
    return _probe_marked(path, stores.PROXY_STORE_MARKER)


def _probe_store(kind: str, path: Path, settings: SettingsDep) -> tuple[str | None, Any]:
    """The same for any other kind's own folder. Asked of storage/stores.py
    rather than by marker name, because one kind has an exception: a backup
    copy folder named by FRAMEFOUND_BACKUP_COPY_DIR is any folder that is
    there, as it was before there were markers."""
    if stores.kind_problem(kind, settings) is not None:
        return "This drive or share is not connected.", None
    return _probe_volume(path, None)


def _probe_volume(path: Path, known: int | None) -> tuple[str | None, Any]:
    """Reachability, then free space — in a worker thread (see `_volumes`)."""
    reason = unreachable_reason(path, known) if known is not None else None
    if reason is not None:
        return reason, None
    try:
        return None, shutil.disk_usage(path)
    except OSError:
        return "This location cannot be read.", None


class Alert(BaseModel):
    level: str  # error | warning
    title: str
    detail: str
    href: str
    # What to do about it, apart from `detail`: the bar draws commands in
    # backticks here as commands, and nowhere else. A job's error is in
    # `detail` and can hold backticks of its own (`beam_size`), which are
    # words of the error, not something to run.
    fix: str | None = None


@router.get("/alerts", response_model=list[Alert])
async def system_alerts(_user: CurrentUser, db: DbDep, settings: SettingsDep) -> list[Alert]:
    """What the operator needs to know now, shown on every page.

    The NAS outage of Aug-Sep 2026 lasted 39 days because every signal of it
    lived on pages nobody had reason to open. A problem that stops work gets
    a banner; the System page keeps the detail.
    """
    alerts: list[Alert] = []
    volumes = await _volumes(db, settings)

    down = [v.label for v in volumes if v.status == "unreachable"]
    if down:
        names = down[0] if len(down) == 1 else f"{', '.join(down[:-1])} and {down[-1]}"
        alerts.append(
            Alert(
                level="error",
                title=f"{names} {'is' if len(down) == 1 else 'are'} unreachable",
                detail=(
                    "The network share is probably not mounted. Search and thumbnails "
                    "still work; originals, edits, exports and new files wait for it."
                ),
                href="/health",
            )
        )
    full = [v.label for v in volumes if v.status == "full"]
    if full:
        alerts.append(
            Alert(
                level="error",
                title=f"{', '.join(full)} is out of space",
                detail="Previews and derivatives are paused until space is freed.",
                href="/health",
            )
        )
    # A stage that fails on everything it is given. Every transcription
    # failed for a month in 2026-11 and the only sign was the list on the
    # Processing page, which nobody had a reason to open.
    for failing in await stage_checks.stage_alerts(db):
        if full and failing.cause == stage_checks.LOW_SPACE:
            continue  # the line above says why, once; not again per stage
        alerts.append(
            Alert(
                level="error",
                # The library or kind of file is in the title where only
                # that part fails; one alert a stage, so titles stay apart.
                title=stage_checks.title(failing),
                detail=f'{stage_checks.counts(failing)}. Error: "{failing.error}".',
                fix=stage_checks.what_to_do(failing),
                href="/processing",
            )
        )
    from framefound.api.watchdog import last_stall

    stall = last_stall()
    if stall is not None and stall.seconds >= 10:
        alerts.append(
            Alert(
                level="warning",
                title=f"The server stopped responding for {stall.seconds:.0f} seconds",
                detail=(
                    f"At {stall.started_at:%H:%M} UTC, in {stall.where}. Pages will have "
                    "seemed frozen; the cause is in the server log (api.event_loop_blocked)."
                ),
                href="/health",
            )
        )
    backup = _backup_status(settings)
    if backup.status != "ok":
        alerts.append(
            Alert(
                level="warning",
                title="No recent backup" if backup.status == "stale" else "No backup yet",
                detail=backup.detail,
                href="/health",
            )
        )
    return alerts


class FailedJob(BaseModel):
    id: uuid.UUID
    task_name: str
    asset_id: uuid.UUID | None
    error: str | None
    started_at: datetime
    worker: str | None = None  # None: the server's own containers

    model_config = {"from_attributes": True}


# How a NULL `jobs.worker` is shown: the server's own containers.
SERVER_WORKER_LABEL = "server"


class StageHealth(BaseModel):
    """One stage that is failing now (processing/health.py has the rules)."""

    stage: str  # the task name: "transcribe_asset"
    label: str  # in plain words: "Transcribing speech"
    # Which files, when the stage fails on only some: "in GELCO", "for
    # videos". "" when it fails on whatever it is given.
    where: str = ""
    failed: int  # files whose newest attempt failed, in the window looked at
    of: int  # files in that window that finished either way
    # The window is this many hours back; None: the stage's files since it
    # last worked, whatever their age.
    window_hours: int | None
    in_a_row: int  # files failed one after another, up to the newest
    more: bool  # the run reaches further back than was read
    since: datetime | None  # the first failure of that run
    error: str  # the commonest error, ids, paths and numbers taken out
    error_files: int  # how many of the failed files carry it
    fix: str | None  # what to do, where the cause is a known one


class DamagedFile(BaseModel):
    """A file found unusable at ingest (`assets.damaged`)."""

    id: uuid.UUID
    filename: str
    library: str
    path: str  # inside its library
    reason: str
    size_bytes: int
    first_indexed_at: datetime


# The Processing page lists the newest; `damaged_total` says how many there are.
DAMAGED_LISTED = 50


class ProcessingReport(BaseModel):
    queue_depths: dict[str, int]  # live broker depths; -1 = broker unreachable
    assets_by_status: dict[str, int]
    derivatives: dict[str, dict[str, int]]  # kind -> status -> count
    jobs_last_hour: dict[str, int]  # status -> count
    # worker -> status -> count over the same window; one key ("server")
    # until a worker runs on another machine (docs/remote-workers.md).
    workers_last_hour: dict[str, dict[str, int]] = {}
    recent_failures: list[FailedJob]
    # Stages failing on most of what they are given, in pipeline order.
    stage_health: list[StageHealth] = []
    # Files found unusable at ingest, newest first, at most DAMAGED_LISTED.
    damaged: list[DamagedFile] = []
    damaged_total: int = 0


async def queue_depths(db: AsyncSession, settings: Settings) -> dict[str, int]:
    """Messages waiting in each queue, as the broker counts them now; -1
    for every queue when the broker cannot be reached. A job a worker has
    already taken is not in its queue, so an idle queue can still have work
    running. Shared with the connector's `processing_status`, so the page
    and Claude are told the same numbers."""
    depths: dict[str, int] = {}
    try:
        import redis.asyncio as aioredis

        client = aioredis.from_url(  # type: ignore[no-untyped-call, unused-ignore]
            settings.redis_url, socket_connect_timeout=2
        )
        try:
            for queue_name in QUEUES:
                depths[queue_name] = 0
                for key in queue_keys(queue_name):  # one list per priority step
                    depths[queue_name] += int(await client.llen(key))
        finally:
            await client.aclose()
    except Exception:
        depths = dict.fromkeys(QUEUES, -1)
    # The local-AI lane's work is rows, not messages (its queue holds only
    # wake-ups), so its depth is counted in the table — and only where models
    # can run: the containers' page gains no tile for work that never happens.
    if local_ai_availability(settings).ok:
        depths["local_ai"] = await local_ai_jobs.depth(db)
    return depths


async def damaged_files(
    db: AsyncSession, limit: int = DAMAGED_LISTED
) -> tuple[list[DamagedFile], int]:
    """Catalogued files marked damaged, newest first, and how many there
    are in all.

    Not a file that has since been deleted or moved away: a scan marks its
    row missing and leaves the reason on it, and "copy the file again" would
    stay on the page for good. The reason is kept, so the same file put
    back is listed again. A file whose share is away is still listed."""
    damaged = (Asset.damaged.is_not(None), Asset.availability != "missing", catalogued())
    total = int(
        (await db.execute(select(func.count()).select_from(Asset).where(*damaged))).scalar_one()
    )
    if not total:
        return [], 0
    rows = (
        await db.execute(
            select(Asset, Library.name)
            .join(Library, Library.id == Asset.library_id)
            .where(*damaged)
            .order_by(Asset.first_indexed_at.desc(), Asset.id)
            .limit(limit)
        )
    ).all()
    return [
        DamagedFile(
            id=asset.id,
            filename=asset.filename,
            library=library_name,
            path=asset.relative_path,
            reason=asset.damaged or "",
            size_bytes=asset.size_bytes,
            first_indexed_at=asset.first_indexed_at,
        )
        for asset, library_name in rows
    ], total


@router.get("/processing", response_model=ProcessingReport)
async def processing_report(
    _user: CurrentUser, db: DbDep, settings: SettingsDep
) -> ProcessingReport:
    depths = await queue_depths(db, settings)

    assets_by_status = {
        status: count
        for status, count in (
            await db.execute(
                select(Asset.processing_status, func.count()).group_by(Asset.processing_status)
            )
        ).all()
    }
    derivatives: dict[str, dict[str, int]] = {}
    for kind, status, count in (
        await db.execute(
            select(Derivative.kind, Derivative.status, func.count()).group_by(
                Derivative.kind, Derivative.status
            )
        )
    ).all():
        derivatives.setdefault(kind, {})[status] = count

    hour_ago = text("now() - interval '1 hour'")
    by_worker = select(Job.worker, Job.status, func.count()).group_by(Job.worker, Job.status)
    try:
        counted = (await db.execute(by_worker.where(Job.started_at > hour_ago))).all()
    except Exception:  # SQLite in tests has no now()-interval; report all-time
        await db.rollback()
        counted = (await db.execute(by_worker)).all()
    jobs_last_hour: dict[str, int] = {}
    workers_last_hour: dict[str, dict[str, int]] = {}
    for worker, status, count in counted:
        jobs_last_hour[status] = jobs_last_hour.get(status, 0) + count
        workers_last_hour.setdefault(worker or SERVER_WORKER_LABEL, {})[status] = count

    failures = (
        (
            await db.execute(
                select(Job).where(Job.status == "failed").order_by(Job.started_at.desc()).limit(20)
            )
        )
        .scalars()
        .all()
    )
    damaged, damaged_total = await damaged_files(db)
    return ProcessingReport(
        queue_depths=depths,
        assets_by_status=assets_by_status,
        derivatives=derivatives,
        jobs_last_hour=jobs_last_hour,
        workers_last_hour=workers_last_hour,
        recent_failures=[FailedJob.model_validate(j) for j in failures],
        stage_health=[
            StageHealth(
                stage=alert.stage,
                label=alert.label,
                where=alert.where,
                failed=alert.failed,
                of=alert.of,
                window_hours=alert.window_hours,
                in_a_row=alert.in_a_row,
                more=alert.more,
                since=alert.since,
                error=alert.error,
                error_files=alert.error_files,
                fix=alert.fix,
            )
            for alert in await stage_checks.stage_alerts(db)
        ],
        damaged=damaged,
        damaged_total=damaged_total,
    )
