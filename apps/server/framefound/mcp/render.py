"""MCP tool for watching a cut: `render_cut`.

What it replaces: opening the timeline in an editing program to see
whether a cut holds together. The Mac renders one MP4 from the search
copies (media/cut_render.py); no model reads anything, so it costs no
tokens. The file plays on the Cuts page.
"""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from framefound.config import get_settings
from framefound.mcp import compact
from framefound.mcp.auth import open_session, principal
from framefound.media import cut_render
from framefound.nle import roughcut


def said(cut_id: str, status: cut_render.Status) -> str:
    """One sentence on where a cut's preview stands."""
    length = f"{status.duration_s:.0f}s"
    text = [
        part for part, on in (("captions", status.captions), ("name lines", status.names)) if on
    ]
    burned = f" with {' and '.join(text)} burned in" if text else ""
    if status.state == cut_render.DONE:
        return (
            f"The preview of cut {cut_id} is rendered: {length}, {status.pieces} piece(s)"
            f"{burned}, {status.bytes / 1_000_000:.1f} MB. It plays on the Cuts page."
        )
    if status.state == cut_render.WORKING:
        return (
            f"Cut {cut_id} is rendering{burned}: {status.pieces_done} of {status.pieces} "
            "piece(s) done. Call render_cut again to see when it finishes."
        )
    if status.state == cut_render.QUEUED:
        return (
            f"Cut {cut_id} is waiting for the worker to render it{burned}: {status.pieces} "
            f"piece(s), {length}. Call render_cut again to see how far it is."
        )
    if status.state == cut_render.FAILED:
        return f"The last render of cut {cut_id} stopped. {status.message}"
    return f"Cut {cut_id} has no preview yet."


def register(server: MCPServer) -> None:
    @server.tool()
    async def render_cut(
        cut: str,
        captions: bool = False,
        names: bool = False,
        again: bool = False,
    ) -> CallToolResult:
        """Render a cut from history into one MP4 to watch, on the Mac,
        from the search copies: 1280x720, straight cuts, each piece's
        speed and volume as the cut has them. A preview to judge the
        cut by, not an export. `captions` burns in what is said from the
        transcripts; `names` puts a person's name lower left the first
        time a line named under Who is talking is heard.

        It takes a while and this call does not wait. The first call
        starts the render; calling again with the same cut says how far
        it is, and then that it is done. The file plays on the Cuts
        page. A finished or failed preview is kept until `again` is
        true, which renders afresh (do that after changing `captions`
        or `names`).

        `cut` is an id from recent_cuts. A cut with a clip that has no
        search copy is refused with the clip named. Pieces whose speed
        was changed play silent."""
        who = principal()
        async with open_session() as db:
            try:
                found = await roughcut.find_cut(db, cut)
            except roughcut.CutError as err:
                raise ToolError(str(err)) from err
            data_dir = get_settings().data_dir
            short = compact.short_id(found.id)
            before = cut_render.read_status(data_dir, found.id)
            start = before.state == cut_render.NONE or (
                again and before.state in (cut_render.DONE, cut_render.FAILED)
            )
            if not start:
                return compact.table(said(short, before), list(_left_out(before)))
            if who.role == "readonly":
                raise ToolError(
                    "This token belongs to a read-only account, which may not start a "
                    "render. Nothing was started."
                )
            try:
                status = await cut_render.ask(db, data_dir, found, captions=captions, names=names)
            except cut_render.CannotRender as err:
                raise ToolError(f"Nothing was rendered. {err}") from err
        cut_render.wake(found.id)
        return compact.table(said(short, status), list(_left_out(status)))


def _left_out(status: cut_render.Status) -> list[str]:
    return [f"left out, no longer in the catalogue: {name}" for name in status.left_out]
