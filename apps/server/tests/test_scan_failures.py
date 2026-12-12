"""A scan that stops on an error is recorded as failed, never left "running".

A row left "running" held up its library (the schedule, Scan now and the scan
tool all answered that a scan was under way) until the scanner restarted.
"""

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from test_scan_schedule import _library, db  # noqa: F401

from framefound.db.models import Asset, Library, Scan
from framefound.scanner import __main__ as scanner


async def test_a_scan_that_dies_is_recorded_as_failed_and_the_next_one_still_runs(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever stops a scan part way, its row must not be left "running":
    only a restart of the scanner reset one, and until then the library's
    schedule, Scan now and the scan tool all answered that a scan was under
    way. And the scans queued behind it must still get their turn."""
    library = await _library(db, tmp_path / "gelco", reachable=True, last_scan=None)
    other = await _library(db, tmp_path / "intel", reachable=True, last_scan=None)
    for name in ("gelco", "intel"):  # at rest long enough for a scan to take them
        os.utime(tmp_path / name / "a.jpg", (time.time() - 3600,) * 2)
    now = datetime.now(UTC)
    doomed = Scan(library_id=library.id, status="pending", created_at=now - timedelta(minutes=5))
    behind = Scan(library_id=other.id, status="pending", created_at=now)
    db.add_all([doomed, behind])
    await db.commit()
    real = scanner.scan_engine._index_new_file
    # Plain values: the rollback that follows a failure leaves these rows to
    # be read again, and the stand-in below must not be what reads them.
    gelco_id, intel_id = library.id, other.id

    async def breaks_in_gelco(session: AsyncSession, lib: Library, *args: Any) -> Any:
        if lib.id == gelco_id:
            raise RuntimeError("the share answered with something nobody expected")
        return await real(session, lib, *args)

    monkeypatch.setattr(scanner.scan_engine, "_index_new_file", breaks_in_gelco)
    queued: list[Any] = []
    # A logger is fixed to the processors in force at its first use, and other
    # tests have used the scanner's by now; a fresh one can be captured.
    monkeypatch.setattr(scanner, "log", structlog.get_logger())

    with capture_logs() as logs:
        await scanner._run_pending_scans(db, queued.append)

    await db.refresh(doomed)
    await db.refresh(behind)
    assert doomed.status == "failed" and doomed.finished_at is not None
    assert "the share answered with something nobody expected" in (doomed.error or "")
    assert "Scan again" in (doomed.error or ""), "the reason, and what to do next"
    assert [entry["log_level"] for entry in logs if entry["event"] == "scan.crashed"] == ["error"]
    assert behind.status == "completed", "the scan behind it never ran"
    paths = (await db.execute(select(Asset.relative_path, Asset.library_id))).all()
    assert paths == [("a.jpg", intel_id)]
    assert len(queued) == 1


async def test_a_scan_left_running_by_a_failure_nobody_could_record_is_closed(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A scan can die of the database itself going away, and then its
    failure cannot be written down at that moment either. The loop runs one
    scan at a time and is not inside one when it comes round again, so a
    row still "running" then is that scan: it is closed, with what to do."""
    library = await _library(db, tmp_path / "gelco", reachable=True, last_scan=None)
    orphan = Scan(
        library_id=library.id,
        status="running",
        started_at=datetime.now(UTC) - timedelta(minutes=20),
        files_seen=3000,
    )
    paused = Scan(library_id=library.id, status="paused", folder="To Sort")
    db.add_all([orphan, paused])
    await db.commit()

    await scanner._run_pending_scans(db, lambda _id: None)

    await db.refresh(orphan)
    await db.refresh(paused)
    assert orphan.status == "failed" and orphan.finished_at is not None
    assert orphan.files_seen == 3000, "what it counted is kept"
    assert "Scan again" in (orphan.error or "")
    assert paused.status == "paused", "paused is the operator's word, and stays"
