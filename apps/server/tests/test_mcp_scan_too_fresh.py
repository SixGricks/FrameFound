"""What the MCP `scan` tool says about a file that has only just changed,
and that the scanner then does what the answer says."""

import os
import time
import uuid
from pathlib import Path

import pytest
import structlog
from sqlalchemy import select
from test_mcp import _text, connect, env, serving  # noqa: F401  (env is a fixture)

from framefound.db.models import Asset, Scan
from framefound.mcp import ingest
from framefound.scanner import __main__ as scanner
from framefound.scanner.watcher import WatchQueue

pytest.importorskip("mcp.server.mcpserver")

CLIP = "Coatesville/2026/Drone/DJI_0027.MP4"


async def test_what_the_scan_tool_says_about_a_file_that_has_just_changed_is_what_happens(
    env: dict,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The answer used to say a file still being copied "waits for the next
    look". For a folder that is not a hot folder there was no next look
    until the scheduled scan, hours later. The words now say what the
    scanner does, and this follows one file through it."""
    # The tool logs through its module's logger, which structlog fixes to the
    # processors in force at its first use. tests/test_mcp_scan.py captures
    # that log line and needs to be the first to use it, in whatever order
    # the files run; this test logs through a stand-in.
    monkeypatch.setattr(ingest, "log", structlog.get_logger())
    root = tmp_path / "intel"
    (root / "To Sort").mkdir(parents=True)
    (root / "Coatesville" / "2026" / "Drone").mkdir(parents=True)
    started = time.time()
    (root / "Coatesville" / "2026" / "a.jpg").write_bytes(b"a photo")
    os.utime(root / "Coatesville" / "2026" / "a.jpg", (started - 3600, started - 3600))
    (root / CLIP).write_bytes(b"drone clip " * 400)
    os.utime(root / CLIP, (started - 20, started - 20))
    resp = await env["client"].post(
        "/api/v1/auth/panel-tokens",
        json={"name": "Claude with scan", "host": "mcp", "scopes": ["read", "scan"]},
    )
    assert resp.status_code == 201, resp.text

    async with serving(env["app"]), connect(env["app"], resp.json()["token"]) as session:
        queued = await session.call_tool("scan", {"library": "Intel", "folder": "Coatesville/2026"})

    assert not queued.is_error, _text(queued)
    said = _text(queued)
    assert "waits for the next look" not in said
    assert "has not changed for a minute is catalogued" in said
    assert "looked at again every few seconds" in said and "stopped changing" in said
    assert len(said.splitlines()) == 3 and len(said.encode()) < 400

    now = [started]
    queue = WatchQueue(lambda: now[0])
    enqueued: list[uuid.UUID] = []
    async with env["factory"]() as db:
        await scanner._run_pending_scans(db, enqueued.append, None, queue)
        scan = (await db.execute(select(Scan))).scalar_one()
        assert (scan.status, scan.files_deferred) == ("completed", 1)
        paths = set((await db.execute(select(Asset.relative_path))).scalars())
        assert CLIP not in paths, "too fresh for the scan itself"
        for _ in range(3):  # the loop's next turns, five seconds apart
            now[0] += scanner.POLL_SECONDS
            await scanner._drain_watch_queue(db, queue, enqueued.append)
        asset = (await db.execute(select(Asset).where(Asset.relative_path == CLIP))).scalar_one()
    assert asset.processing_status == "pending"
    assert enqueued.count(asset.id) == 1
