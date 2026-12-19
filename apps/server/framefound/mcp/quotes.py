"""MCP tools for choosing what was said: `find_quotes`, `quote_digest`.

What these replace: `search_media` for a phrase, then `get_transcript` on
each clip that had it, reading every cue to find where the sentence
starts and stops. Each line here is a whole sentence with the in and out
to give `build_rough_cut` as they are.
"""

import uuid

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult

from framefound.mcp import compact
from framefound.mcp.auth import open_session, principal
from framefound.media import quotes

MAX_QUOTES = 40
MAX_CLIPS = 40


def quote_line(quote: quotes.Quote) -> str:
    loud = f", {quote.loudness_lufs:.0f} LUFS" if quote.loudness_lufs is not None else ""
    who = f"{quote.speaker}: " if quote.speaker else ""
    return (
        f"{compact.short_id(quote.asset_id)} {quote.filename} "
        f"{quote.in_s:.2f}-{quote.out_s:.2f}s ({quote.length_s:.1f}s{loud}) "
        f'{who}"{quote.text}"'
    )


def register(server: MCPServer) -> None:
    @server.tool()
    async def find_quotes(
        query: str | None = None,
        said_by: str | None = None,
        library: str | None = None,
        folder: str | None = None,
        min_s: float = quotes.MIN_S,
        max_s: float = quotes.MAX_S,
        limit: int = 12,
    ) -> CallToolResult:
        """Whole spoken sentences that say `query`, or that `said_by` (a
        person named on the People page) said, or both. One line each:
        the clip's id and name, the in and out in seconds to give
        build_rough_cut as they are (they sit in the gaps either side of
        the words), how long it runs, how loud it is where measured, who
        said it where somebody has put a name on the line, and the words.

        The sentences that say the most of the query's words come first,
        a better soundbite first among equals. Without a query, a
        person's sentences come in the order a rule likes them (whole,
        about six seconds, no "um" at the front), which is for skimming
        and is no judge of what is worth using. `min_s` and `max_s` bound
        the length. `said_by` finds only lines somebody named on the
        clip's page under Who is talking; most lines have no name yet.

        Use it in place of search_media followed by get_transcript when
        looking for a line to cut."""
        from framefound.mcp.server import _library_id

        principal()
        if not (query and query.strip()) and not (said_by and said_by.strip()):
            raise ToolError(
                "Give `query` (words to find), `said_by` (a named person), or both. "
                "quote_digest skims a shoot without either."
            )
        limit = max(1, min(limit, MAX_QUOTES))
        async with open_session() as db:
            library_id = await _library_id(db, library)
            found = await quotes.find(
                db,
                query,
                said_by=said_by,
                library_id=library_id,
                folder=folder,
                min_s=max(0.0, min_s),
                max_s=max(min_s, max_s),
                limit=limit,
            )
            named = bool(said_by and said_by.strip()) and bool(
                quotes.people_called(await quotes._names(db), said_by or "")
            )
        asked = " ".join(
            part
            for part in (
                f'saying "{query.strip()}"' if query and query.strip() else "",
                f"said by {said_by.strip()}" if said_by and said_by.strip() else "",
            )
            if part
        )
        if not found:
            why = ""
            if said_by and said_by.strip():
                why = (
                    " Only lines somebody has named under Who is talking are found by `said_by`."
                    if named
                    else f" Nobody on the People page is called {said_by.strip()!r}."
                )
            return compact.table(f"No sentence {asked} between {min_s:g} and {max_s:g}s.{why}", [])
        return compact.table(
            f"{len(found)} sentence(s) {asked}. In and out are seconds of the clip.",
            [quote_line(quote) for quote in found],
        )

    @server.tool()
    async def quote_digest(
        library: str | None = None,
        folder: str | None = None,
        id: str | None = None,
        best: int = 3,
        limit: int = 12,
    ) -> CallToolResult:
        """A shoot's interviews at a glance: for each clip with speech in
        it (the newest first, or the one `id`), how many sentences and
        seconds are said, who by where lines are named, and its `best`
        few sentences as find_quotes lines.

        "Best" is a rule (a whole sentence of soundbite length with no
        filler at the front), not a reading of what matters. Use it to
        decide which clips to look into with find_quotes or
        get_transcript, not to choose lines blind. Clips with fewer than
        three sentences are left out unless asked for by `id`."""
        from framefound.mcp.server import _asset, _library_id

        principal()
        best = max(1, min(best, 8))
        limit = max(1, min(limit, MAX_CLIPS))
        async with open_session() as db:
            asset_id: uuid.UUID | None = None
            if id and id.strip():
                asset_id = (await _asset(db, id)).id
            library_id = await _library_id(db, library)
            entries = await quotes.digest(
                db,
                library_id=library_id,
                folder=folder,
                asset_id=asset_id,
                best=best,
                limit=limit,
            )
        if not entries:
            return compact.table("No clip in scope has three sentences of speech in it.", [])
        lines: list[str] = []
        for entry in entries:
            who = "; ".join(f"{name} ({count})" for name, count in entry.speakers) or "nobody named"
            length = f" of {entry.duration_s:.0f}s" if entry.duration_s else ""
            lines.append(
                f"{compact.short_id(entry.asset_id)} {entry.filename}: {entry.sentences} "
                f"sentences, {entry.spoken_s:.0f}s spoken{length}. Named: {who}."
            )
            lines.extend("  " + quote_line(quote) for quote in entry.best)
        return compact.table(
            f"{len(entries)} clip(s) with speech. The lines under each are picked by rule, "
            "not by what they say.",
            lines,
        )
