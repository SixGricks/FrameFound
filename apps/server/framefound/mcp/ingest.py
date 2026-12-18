"""MCP tools about getting footage in: `scan`.

New footage reaches the catalogue by itself: each library's hot folders
(`To Sort` unless changed) are listed every few minutes, and a scheduled scan
reads the whole library at its own interval. `scan` is for when that is not
soon enough or not the right place: a shoot copied straight into a course
folder, a card that was copied again. On Dec 10 Claude twice had to ask the
person at the keyboard to press Scan now, which only an admin can do in the
web app; this is that button, for one folder or the whole library.

It queues the same scan the schedule runs. Files are read and catalogued;
nothing on the share is changed. Like that button it is for admins: the
token needs the `scan` scope ("Allow starting scans" on the Security page)
and has to belong to an admin account, checked on every call. Every request
is written to the audit log with who asked.
"""

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from framefound.auth import panel_tokens
from framefound.auth import service as auth_service
from framefound.db.models import Library, Scan
from framefound.mcp import compact
from framefound.mcp.auth import Principal, open_session, principal
from framefound.scanner import scan as scan_engine

log = structlog.get_logger()


# What a caller is told while it cannot start a scan: the footage it is
# probably asking about arrives without one.
_MEANWHILE = (
    "Until then new files in a hot folder such as To Sort still arrive by themselves "
    "within a few minutes."
)
# The name `chat.tools.principal_for` gives the web chat panel's caller.
# Nobody in the panel holds a token, so advice about tokens leads nowhere there.
CHAT_PANEL = "chat panel"


def _require_scan_scope(who: Principal) -> None:
    """Refuse a caller that may not start scans, saying which of the two
    things is missing and what to do about that one. "Allow starting scans"
    is the label of the box on the Security page."""
    if who.can_scan:
        return
    admin = who.role == "admin"
    if who.token_name == CHAT_PANEL:
        raise ToolError(
            "This account cannot start a scan from this chat, because only an admin may "
            "start one. An admin can press Scan now on the Libraries page. New files in a "
            "hot folder such as To Sort still arrive by themselves within a few minutes."
        )
    if panel_tokens.SCAN not in who.scopes and admin:
        raise ToolError(
            "This token is not allowed to start scans: 'Allow starting scans' is not ticked "
            "on it. Signed in as an admin, make a new token on the Security page with "
            "'Allow starting scans' ticked and connect with that one. " + _MEANWHILE
        )
    if panel_tokens.SCAN not in who.scopes:
        raise ToolError(
            "This token is not allowed to start scans: it needs 'Allow starting scans' "
            "ticked and it has to belong to an admin account. Ask an admin to make a token "
            "on the Security page with 'Allow starting scans' ticked, or to press Scan now "
            "on the Libraries page. " + _MEANWHILE
        )
    raise ToolError(
        "This token has 'Allow starting scans' ticked but does not belong to an admin "
        "account, and only an admin may start a scan. Ask an admin to make the token on "
        "the Security page, or to press Scan now on the Libraries page. " + _MEANWHILE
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
        else, or when that is not soon enough. Needs the 'scan' scope on an
        admin's token."""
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
                # True of any folder: the scan hands a file it finds too fresh to
                # the scanner's watch queue (scanner/__main__.py
                # `_watch_what_a_scan_leaves`).
                f"{when} A file that has not changed for a minute is catalogued. One that "
                "changed more recently is looked at again every few seconds and catalogued "
                "once it has stopped changing.",
                "processing_status shows what has arrived and what is being worked on.",
            ],
        )

    @server.tool()
    async def sort_plan(library: str, folder: str | None = None, limit: int = 40) -> CallToolResult:
        """Where each file waiting in a library's hot folders (To Sort unless
        changed) belongs, from where files like it already are: the same
        course outline or place first, failing that the same camera on the
        same day. Give one `folder` to plan only that. The answer groups the
        files by the folder suggested, with the reason, then lists the ones
        nothing could be said about; `limit` caps the folders shown.

        A report only. Nothing is moved, and FrameFound never moves an
        original: somebody moves the files on the share, and the catalogue
        follows them. Counting, not a model, so check a folder marked
        "(new folder)" or "(not sure)" before acting on it."""
        from framefound.mcp.server import _libraries, _library_id
        from framefound.media import sort_plan as planner

        principal()
        limit = max(1, min(limit, 200))
        async with open_session() as db:
            library_id = await _library_id(db, library)
            if library_id is None:
                names = ", ".join(sorted(lib.name for lib in (await _libraries(db)).values()))
                raise ToolError(f"Say which library to plan. Libraries: {names or 'none'}")
            found = await db.get(Library, library_id)
            if found is None:
                raise ToolError(f"The library {library!r} is no longer there. overview lists them.")
            made = await planner.for_library(db, found, folder)
        where = ", ".join(made.hot_folders) or "no hot folder"
        if not made.moves:
            return compact.table(f"Nothing is waiting in {where} of {made.library}.", [])
        groups: dict[str, list[planner.Move]] = {}
        for move in made.moves:
            if move.to_folder is not None:
                groups.setdefault(move.to_folder, []).append(move)
        lines: list[str] = []
        for to, moves in list(groups.items())[:limit]:
            marks = "".join(
                [
                    " (new folder)" if moves[0].new_folder else "",
                    "" if all(m.sure for m in moves) else " (not sure)",
                ]
            )
            names = ", ".join(m.filename for m in moves[:4])
            more = f", and {len(moves) - 4} more" if len(moves) > 4 else ""
            lines.append(f"{to}{marks}: {len(moves)} file(s): {names}{more}. {moves[0].why}")
        if len(groups) > limit:
            lines.append(f"{len(groups) - limit} more folder(s) not shown; raise `limit`.")
        unplaced = [m for m in made.moves if m.to_folder is None]
        if unplaced:
            names = ", ".join(m.filename for m in unplaced[:6])
            more = f", and {len(unplaced) - 6} more" if len(unplaced) > 6 else ""
            lines.append(f"No suggestion for {len(unplaced)} file(s): {names}{more}.")
        header = (
            f"{made.library}, {where}: {len(made.moves)} waiting, a folder suggested for "
            f"{made.placed}. Nothing was moved."
        )
        return compact.table(header, lines)
