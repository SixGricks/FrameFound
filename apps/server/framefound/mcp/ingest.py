"""MCP tools about getting footage in: `scan`.

New footage reaches the catalogue by itself: each library's hot folders
(`To Sort` unless changed) are listed every few minutes, and a scheduled scan
reads the whole library at its own interval. `scan` is for when that is not
soon enough or not the right place: a shoot copied straight into a course
folder, a card that was copied again. On Dec 10 Claude twice had to ask the
person at the keyboard to press Scan now, which only an admin can do in the
web app; this is that button, for one folder or the whole library.

It queues the same scan the schedule runs. Files are read and catalogued;
nothing on the share is changed. It needs the `scan` scope, which a token
gets on the Security page, and every request is written to the audit log
with who asked.
"""

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from framefound.auth import service as auth_service
from framefound.db.models import Library, Scan
from framefound.mcp import compact
from framefound.mcp.auth import Principal, open_session, principal
from framefound.scanner import scan as scan_engine

log = structlog.get_logger()


def _require_scan_scope(who: Principal) -> None:
    if not who.can_scan:
        raise ToolError(
            "This token lacks the 'scan' scope, so it cannot start a scan. Create one on "
            "the Security page with 'scan' ticked (and not for a read-only account). "
            "Until then new files in a hot folder such as To Sort still arrive by "
            "themselves within a few minutes, and an admin can press Scan now."
        )


def _what(library: Library, folder: str | None) -> str:
    return f"{library.name} / {folder}" if folder else f"the whole {library.name} library"


def _already(library: Library, covering: Scan, folder: str | None) -> CallToolResult:
    state = {"pending": "is waiting to start", "paused": "is paused"}.get(
        covering.status, "is running"
    )
    return compact.table(
        f"Nothing queued: a scan of {_what(library, covering.folder)} {state}"
        + (f" and takes in {folder}." if folder and covering.folder != folder else "."),
        [
            "What it finds is catalogued as it goes; processing_status shows it arriving."
            if covering.status != "paused"
            else "It was paused on the Libraries page and goes on when resumed there."
        ],
    )


def register(server: MCPServer) -> None:
    @server.tool()
    async def scan(library: str, folder: str | None = None) -> CallToolResult:
        """Have the scanner read a library now, or one `folder` of it (a path
        from the library's top, such as "To Sort"), instead of asking someone
        to press Scan now. New and changed files are catalogued and
        processed; nothing on the share is changed. Hot folders such as To
        Sort are already listed every few minutes, so use this for anywhere
        else, or when that is not soon enough. Needs the 'scan' scope."""
        from framefound.mcp.server import _libraries, _library_id

        who = principal()
        _require_scan_scope(who)
        async with open_session() as db:
            library_id = await _library_id(db, library)  # unknown: names them
            if library_id is None:
                names = ", ".join(sorted(lib.name for lib in (await _libraries(db)).values()))
                raise ToolError(f"Say which library to scan. Libraries: {names or 'none'}")
            found = await db.get(Library, library_id)
            if found is None:  # deleted between the two reads
                raise ToolError(f"The library {library!r} is no longer there. overview lists them.")
            if not found.enabled:
                raise ToolError(
                    f"{found.name} is switched off, so nothing scans it. "
                    "An admin can switch it on on the Libraries page."
                )
            down = await scan_engine.unreachable(db, found)
            if down is not None:
                raise ToolError(
                    f"{found.name} cannot be read right now: {down} Nothing was queued. "
                    "Check that the share is mounted on the server, then ask again."
                )
            wanted: str | None = None
            if folder and folder.strip("/ "):
                try:
                    wanted = await scan_engine.folder_on_disk(found, folder)
                except scan_engine.FolderProblem as problem:
                    raise ToolError(
                        f"{problem} Nothing was queued. Give the folder's path from the top "
                        f"of {found.name}, or leave `folder` out to scan all of it."
                    ) from None
            covering = await scan_engine.active_scan_covering(db, found.id, wanted)
            if covering is not None:
                return _already(found, covering, wanted)
            # Of any library: the scanner runs one scan at a time.
            ahead = len(await scan_engine.active_scans(db))
            db.add(Scan(library_id=found.id, status="pending", folder=wanted))
            await auth_service.audit(
                db,
                "library.scan_requested",
                actor_user_id=who.user_id,
                detail={
                    "name": found.name,
                    "folder": wanted,
                    "via": "mcp",
                    "token": who.token_name,
                },
            )
            await db.commit()
        log.info("mcp.scan_queued", library=found.name, folder=wanted, by=who.token_name)
        when = (
            f"It starts when the {'scans' if ahead > 1 else 'scan'} ahead of it "
            f"{'finish' if ahead > 1 else 'finishes'}."
            if ahead
            else "The scanner starts it within a few seconds."
        )
        return compact.table(
            f"Queued a scan of {_what(found, wanted)}.",
            [
                f"{when} A file that has not changed for a minute is catalogued; "
                "one still being copied waits for the next look.",
                "processing_status shows what has arrived and what is being worked on.",
            ],
        )
