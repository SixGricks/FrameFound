"""A finished timeline, read into cut history.

Cuts made in Premiere before FrameFound kept history, or changed there
afterwards, are not in history, so `find_shots` cannot say their shots
were used. An FCP7 XML export of the sequence (what `build_rough_cut`
writes, and what Premiere exports) names every clip with its in and
out. `read` says what recording it would record; `record` records it.

Clips are matched to the library by file name, and where a name is in
two folders, by the path the timeline gives. A clip that is not in the
library is left out and named. Nothing is read from the footage and
nothing on the share is touched.

The command line has done this since phase 1 (`ops/shots.py
import-cut`); this is the same reading for the Cuts page.
"""

import uuid
import xml.etree.ElementTree as ET  # noqa: S405 - entities are refused before parsing
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Cut, CutPiece, Library

# A long feature's timeline is a few megabytes; this is ten of them.
MAX_CHARS = 20_000_000
MAX_PIECES = 2_000


class CannotImport(Exception):
    """The reason, as a sentence for whoever chose the file."""


@dataclass
class Line:
    name: str
    in_s: float
    out_s: float
    asset_id: uuid.UUID | None = None
    relative_path: str | None = None


@dataclass
class Reading:
    title: str
    lines: list[Line]
    duration_s: float
    # File names in the timeline that are not in the library, once each.
    unmatched: list[str]
    # A cut already in history with this title and these pieces.
    already: Cut | None = None
    found: list[tuple[Asset, float, float, float]] = field(default_factory=list)

    @property
    def matched(self) -> int:
        return len(self.found)


def parse(text: str) -> tuple[str, list[Line]]:
    """The sequence's name and its video pieces in timeline order."""
    from framefound.ops.shots import parse_timeline

    if len(text) > MAX_CHARS:
        raise CannotImport("That file is too large to be a timeline.")
    if "<!ENTITY" in text.upper():
        raise CannotImport("That file declares XML entities, which a timeline has no use for.")
    try:
        name, pieces = parse_timeline(text)
    except (ET.ParseError, ValueError) as err:
        raise CannotImport(
            "That file could not be read as a Final Cut Pro 7 XML timeline. In Premiere: "
            f"File, Export, Final Cut Pro XML. ({err})"
        ) from err
    lines = [
        Line(piece.name, round(piece.in_s, 3), round(piece.out_s, 3), None, piece.path or None)
        for piece in pieces
        if piece.name and piece.out_s > piece.in_s
    ]
    if not lines:
        raise CannotImport("That timeline has no video clips on it.")
    if len(lines) > MAX_PIECES:
        raise CannotImport(
            f"That timeline has {len(lines)} pieces; {MAX_PIECES} is the most one cut records."
        )
    return name, lines


async def match(
    db: AsyncSession, library: Library, lines: list[Line]
) -> list[tuple[Asset, float, float, float]]:
    """Fill each line's clip from the library and give the matched pieces
    as `record_cut` takes them. A line's `relative_path` comes in as the
    timeline's path and goes out as the library's."""
    names = sorted({line.name for line in lines})
    by_name: dict[str, list[Asset]] = {}
    for start in range(0, len(names), 400):
        rows = await db.scalars(
            select(Asset)
            .where(Asset.library_id == library.id, Asset.filename.in_(names[start : start + 400]))
            .order_by(Asset.relative_path)
        )
        for asset in rows:
            by_name.setdefault(asset.filename, []).append(asset)
    found: list[tuple[Asset, float, float, float]] = []
    for line in lines:
        candidates = by_name.get(line.name, [])
        timeline_path = line.relative_path or ""
        # Same name in two folders: the one whose path ends the timeline's wins.
        chosen = next(
            (a for a in candidates if timeline_path.endswith(a.relative_path)),
            candidates[0] if candidates else None,
        )
        line.relative_path = chosen.relative_path if chosen else None
        line.asset_id = chosen.id if chosen else None
        if chosen is not None:
            found.append((chosen, line.in_s, line.out_s, 1.0))
    return found


async def _same(
    db: AsyncSession, title: str, found: list[tuple[Asset, float, float, float]]
) -> Cut | None:
    wanted = [(a.id, int(round(i * 1000)), int(round(o * 1000))) for a, i, o, _ in found]
    cuts = await db.scalars(
        select(Cut).where(Cut.title == title[:300], Cut.piece_count == len(found))
    )
    for cut in cuts:
        pieces = await db.execute(
            select(CutPiece.asset_id, CutPiece.in_ms, CutPiece.out_ms)
            .where(CutPiece.cut_id == cut.id)
            .order_by(CutPiece.position)
        )
        if [tuple(row) for row in pieces] == wanted:
            return cut
    return None


async def read(
    db: AsyncSession, library: Library, text: str, *, title: str = "", filename: str = ""
) -> Reading:
    """What recording this timeline would record. Changes nothing."""
    name, lines = parse(text)
    stem = filename.rpartition("/")[2].rpartition(".")[0] or filename
    called = (title.strip() or name.strip() or stem.strip() or "Imported timeline")[:300]
    found = await match(db, library, lines)
    unmatched = sorted({line.name for line in lines if line.asset_id is None})
    return Reading(
        title=called,
        lines=lines,
        duration_s=round(sum(out - in_ for _, in_, out, _ in found), 3),
        unmatched=unmatched,
        already=await _same(db, called, found) if found else None,
        found=found,
    )


async def record(
    db: AsyncSession,
    reading: Reading,
    *,
    client: str | None = None,
    cut_on: datetime | None = None,
    created_by: uuid.UUID | None = None,
) -> Cut:
    """Write the reading to cut history as an imported first version."""
    from framefound.nle.shotlist import record_cut

    if not reading.found:
        raise CannotImport("No clip on that timeline is in this library, so nothing was recorded.")
    if reading.already is not None:
        raise CannotImport(
            f"This timeline is already in cut history as {reading.already.title!r}. "
            "Delete that cut first to record it again."
        )
    when = cut_on
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return await record_cut(
        db,
        reading.title,
        reading.found,
        client=client or None,
        profile=None,
        created_by=created_by,
        source="import",
        created_at=when,
    )
