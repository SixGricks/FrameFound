"""What the System page can start or ask for, in place of a Terminal:
updating FrameFound, and how long ingest took on a batch of files."""

import asyncio
from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from framefound.auth import service as auth_service
from framefound.auth.deps import CurrentUser, DbDep, client_ip, require_admin
from framefound.native import updater
from framefound.native.layout import Layout
from framefound.ops import ingest_times

router = APIRouter(prefix="/system", tags=["system"])


class UpdateStanding(BaseModel):
    can_update: bool
    why_not: str
    version: str
    commit: str
    behind: int
    changes: list[str]
    in_the_way: list[str]
    checked_at: str | None
    check_failed: str


class UpdateRun(BaseModel):
    state: str
    started_at: str | None
    finished_at: str | None
    from_commit: str
    to_commit: str
    log: str


class UpdateReport(BaseModel):
    standing: UpdateStanding
    run: UpdateRun
    # Whether this account may check for a release and start the update.
    may_update: bool


def _layout() -> Layout:
    return Layout.default()


async def _report(user: CurrentUser, *, fetch: bool = False) -> UpdateReport:
    layout = _layout()
    # git, and for a check the release's server: neither on the event loop.
    standing = await asyncio.to_thread(updater.standing, layout, fetch=fetch)
    run = await asyncio.to_thread(updater.last_run, layout)
    return UpdateReport(
        standing=UpdateStanding(**asdict(standing)),
        run=UpdateRun(**asdict(run)),
        may_update=user.role == "admin",
    )


@router.get("/update", response_model=UpdateReport)
async def update_standing(user: CurrentUser) -> UpdateReport:
    """Which release is running, how far behind the newest it was at the
    last check, and how the newest update started from the page went."""
    return await _report(user)


@router.post("/update/check", response_model=UpdateReport, dependencies=[require_admin])
async def check_for_update(user: CurrentUser) -> UpdateReport:
    """Ask the release's server what is new. Changes nothing that runs."""
    return await _report(user, fetch=True)


@router.post("/update", response_model=UpdateReport, dependencies=[require_admin])
async def start_update(request: Request, user: CurrentUser, db: DbDep) -> UpdateReport:
    """What `framefound update` does: back the catalogue up, pull the latest
    release, rebuild and restart every service, this one included. Answers
    as soon as it has started; the page follows it through `GET /update`."""
    layout = _layout()
    try:
        await asyncio.to_thread(updater.start, layout)
    except updater.CannotUpdate as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    await auth_service.audit(
        db, "system.update_started", actor_user_id=user.id, ip=client_ip(request), detail={}
    )
    await db.commit()
    return await _report(user)


class StageTimes(BaseModel):
    stage: str
    label: str
    files: int
    median_s: float
    p95_s: float
    max_s: float
    total_s: float
    times_real_time: float | None
    failed_attempts: int
    skipped_attempts: int
    slowest: list[tuple[str, float]]


class KindTimes(BaseModel):
    kind: str
    files: int
    footage_s: float
    size_bytes: int
    stages: list[StageTimes]
    to_done_median_s: float | None
    to_done_p95_s: float | None


class IngestTimes(BaseModel):
    library: str
    chosen: str
    files: int
    first_start: datetime | None
    last_finish: datetime | None
    workers: list[str]
    kinds: list[KindTimes]
    not_found: list[str]
    still_running: int


@router.get("/ingest-times", response_model=IngestTimes)
async def ingest_times_report(
    _user: CurrentUser,
    db: DbDep,
    library: str = Query(min_length=1, max_length=200),
    folder: str | None = Query(default=None, max_length=1024),
    captured_on: str | None = Query(default=None, max_length=40),
    captured_after: str | None = Query(default=None, max_length=40),
    captured_before: str | None = Query(default=None, max_length=40),
    indexed_after: str | None = Query(default=None, max_length=40),
    indexed_before: str | None = Query(default=None, max_length=40),
    slowest: int = Query(default=0, ge=0, le=20),
) -> IngestTimes:
    """How long each ingest stage took on a batch of files: what `framefound
    ops ingest_times` prints. Reads the record of jobs already run; opens no
    file and queues nothing."""
    try:
        report = await ingest_times.measure(
            db,
            library_name=library,
            folder=folder or None,
            captured_on=captured_on or None,
            captured_after=captured_after or None,
            captured_before=captured_before or None,
            indexed_after=indexed_after or None,
            indexed_before=indexed_before or None,
            slowest=slowest,
        )
    except ingest_times.CannotReport as err:
        raise HTTPException(status_code=422, detail=_for_the_page(str(err))) from None
    return IngestTimes(**asdict(report))


def _for_the_page(message: str) -> str:
    """The report's sentences name the command's flags; the page has fields."""
    return (
        message.replace("--captured-on", "The day")
        .replace("--captured-after", "From")
        .replace("--captured-before", "Before")
        .replace("--indexed-after", "Catalogued from")
        .replace("--indexed-before", "Catalogued before")
    )
