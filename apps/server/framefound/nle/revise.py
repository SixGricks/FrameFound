"""Changing a cut that is already in history: `revise_cut`.

Until now a second version meant sending `build_rough_cut` every piece
again, the fifty that were right along with the one that was wrong. A
revision names only what changes: drop a piece, trim one, swap one for
another clip, add one, move one. The pieces are read from cut history,
the changes are applied, and the result goes through the same
`build_rough_cut` as any cut, recorded as the next version beside the
one it came from. Neither replaces the other.

Pieces are numbered from 1 as the cut being revised has them, and every
change names a piece by that number, whatever the other changes do. So
"drop 3, trim 4" means the cut's own third and fourth pieces, and the
order the changes are written in does not matter, except for moves,
which are made last and in the order given.
"""

import uuid
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Cut, CutPiece
from framefound.nle.roughcut import CutIn

MAX_CHANGES = 200


class ReviseError(Exception):
    """Why the revision cannot be made, as a sentence for whoever asked."""


class ChangeIn(BaseModel):
    do: Literal["drop", "trim", "swap", "add", "move"] = Field(
        description="drop a piece; trim its in or out; swap it for another clip; "
        "add a new piece after it; move it"
    )
    piece: int = Field(
        ge=0,
        description="The piece's number in the cut being revised, from 1. "
        "For add: the piece the new one follows (0 puts it first)",
    )
    in_s: float | None = Field(default=None, ge=0, description="trim, swap, add: the new in")
    out_s: float | None = Field(default=None, ge=0, description="trim, swap, add: the new out")
    id: str | None = Field(default=None, description="swap, add: the clip's asset id")
    to: int | None = Field(
        default=None, ge=1, description="move: the place it takes in the revised cut, from 1"
    )
    note: str | None = Field(default=None, max_length=500, description="The piece's new marker")


@dataclass
class Entry:
    """One piece on its way into the revised cut."""

    number: int  # its number in the cut revised; 0 for a piece that was added
    cut: CutIn
    filename: str


@dataclass
class Revision:
    cuts: list[CutIn]
    # One sentence per kind of change made, for the answer.
    said: list[str]
    # Pieces whose clip is no longer in the catalogue: left out, by name.
    missing: list[str] = field(default_factory=list)


def _span(in_s: float, out_s: float | None) -> str:
    return f"{in_s:g}-{out_s:g}s" if out_s is not None else f"{in_s:g}s on"


def apply(pieces: list[Entry | None], changes: list[ChangeIn]) -> Revision:
    """The revised list of pieces. `pieces` is the cut as history has it,
    in order, None where a piece's clip has been deleted. Pure."""
    if not changes:
        raise ReviseError("No changes were given, so there is nothing to revise.")
    if len(changes) > MAX_CHANGES:
        raise ReviseError(f"{len(changes)} changes; at most {MAX_CHANGES} at a time.")
    total = len(pieces)

    def named(change: ChangeIn) -> Entry:
        if not 1 <= change.piece <= total:
            raise ReviseError(f"There is no piece {change.piece}: the cut has pieces 1 to {total}.")
        entry = pieces[change.piece - 1]
        if entry is None:
            raise ReviseError(
                f"Piece {change.piece}'s clip is no longer in the catalogue, so it is "
                "left out anyway and cannot be changed."
            )
        return entry

    dropped: set[int] = set()
    touched: dict[int, str] = {}
    added: dict[int, list[Entry]] = {}
    moves: list[ChangeIn] = []
    said: dict[str, list[str]] = {"drop": [], "trim": [], "swap": [], "add": [], "move": []}

    for change in changes:
        if change.do == "add":
            if not 0 <= change.piece <= total:
                raise ReviseError(
                    f"A piece cannot be added after piece {change.piece}: "
                    f"the cut has pieces 1 to {total} (0 puts it first)."
                )
            if not (change.id and change.id.strip()):
                raise ReviseError("add needs `id`, the clip to add.")
            new = CutIn(
                id=change.id.strip(),
                in_s=change.in_s or 0.0,
                out_s=change.out_s,
                note=change.note or "",
            )
            added.setdefault(change.piece, []).append(Entry(0, new, change.id.strip()))
            where = f"after {change.piece}" if change.piece else "first"
            said["add"].append(f"{change.id.strip()} {_span(new.in_s, new.out_s)} {where}")
            continue
        entry = named(change)
        if change.do == "move":
            if change.to is None:
                raise ReviseError(f"move needs `to`, the place piece {change.piece} takes.")
            moves.append(change)
            continue
        if change.piece in touched:
            raise ReviseError(
                f"Piece {change.piece} is changed twice ({touched[change.piece]} and "
                f"{change.do}). Give one change for a piece."
            )
        touched[change.piece] = change.do
        if change.do == "drop":
            dropped.add(change.piece)
            said["drop"].append(str(change.piece))
        elif change.do == "trim":
            if change.in_s is None and change.out_s is None:
                raise ReviseError(f"trim needs `in_s`, `out_s` or both for piece {change.piece}.")
            in_s = entry.cut.in_s if change.in_s is None else change.in_s
            out_s = entry.cut.out_s if change.out_s is None else change.out_s
            if out_s is not None and out_s <= in_s:
                raise ReviseError(
                    f"Piece {change.piece} would run from {in_s:g}s to {out_s:g}s, "
                    "which is no length at all."
                )
            entry.cut = entry.cut.model_copy(
                update={"in_s": in_s, "out_s": out_s}
                | ({"note": change.note} if change.note is not None else {})
            )
            said["trim"].append(f"{change.piece} to {_span(in_s, out_s)}")
        else:  # swap
            if not (change.id and change.id.strip()):
                raise ReviseError(
                    f"swap needs `id`, the clip to put in place of piece {change.piece}."
                )
            entry.cut = CutIn(
                id=change.id.strip(),
                in_s=change.in_s or 0.0,
                out_s=change.out_s,
                note=entry.cut.note if change.note is None else change.note,
            )
            said["swap"].append(f"{change.piece} for {change.id.strip()}")

    for change in moves:
        if change.piece in dropped:
            raise ReviseError(f"Piece {change.piece} is both dropped and moved.")

    order: list[Entry] = list(added.get(0, []))
    for number, piece in enumerate(pieces, start=1):
        if piece is not None and number not in dropped:
            order.append(piece)
        order.extend(added.get(number, []))
    for change in moves:
        index = next(i for i, entry in enumerate(order) if entry.number == change.piece)
        entry = order.pop(index)
        place = min(max((change.to or 1) - 1, 0), len(order))
        order.insert(place, entry)
        said["move"].append(f"{change.piece} to place {place + 1}")
    if not order:
        raise ReviseError("Every piece would be dropped, which leaves no cut.")

    words = {
        "drop": "Dropped piece",
        "trim": "Trimmed piece",
        "swap": "Swapped piece",
        "add": "Added",
        "move": "Moved piece",
    }
    return Revision(
        cuts=[entry.cut for entry in order],
        said=[f"{words[kind]} {'; '.join(items)}." for kind, items in said.items() if items],
    )


async def pieces_of(db: AsyncSession, cut: Cut) -> tuple[list[Entry | None], list[str]]:
    """The cut's pieces as `apply` takes them, and the names of the ones
    whose clip has been deleted."""
    rows = (
        (
            await db.execute(
                select(CutPiece).where(CutPiece.cut_id == cut.id).order_by(CutPiece.position)
            )
        )
        .scalars()
        .all()
    )
    ids = {row.asset_id for row in rows if row.asset_id is not None}
    known: set[uuid.UUID] = set()
    if ids:
        known = set((await db.execute(select(Asset.id).where(Asset.id.in_(ids)))).scalars())
    entries: list[Entry | None] = []
    missing: list[str] = []
    for number, row in enumerate(rows, start=1):
        if row.asset_id is None or row.asset_id not in known:
            entries.append(None)
            if row.filename not in missing:
                missing.append(row.filename)
            continue
        entries.append(
            Entry(
                number,
                CutIn(
                    id=str(row.asset_id),
                    in_s=row.in_ms / 1000,
                    out_s=row.out_ms / 1000,
                    note=row.note or "",
                ),
                row.filename,
            )
        )
    return entries, missing


def listing(entries: list[Entry | None]) -> list[str]:
    """The cut's pieces, numbered, one line each: what a change names."""
    lines = []
    for number, entry in enumerate(entries, start=1):
        if entry is None:
            lines.append(f"{number} (clip no longer in the catalogue; left out of a revision)")
            continue
        note = f" | {entry.cut.note}" if entry.cut.note else ""
        lines.append(
            f"{number} {entry.filename} {_span(entry.cut.in_s, entry.cut.out_s)} "
            f"{entry.cut.id[:8]}{note}"
        )
    return lines


async def revise(db: AsyncSession, cut: Cut, changes: list[ChangeIn]) -> Revision:
    """The pieces of the next version of `cut`. Records nothing: the
    caller builds them with `build_rough_cut(parent=cut.id)`."""
    entries, missing = await pieces_of(db, cut)
    if not entries:
        raise ReviseError("That cut has no pieces in history, so there is nothing to revise.")
    revision = apply(entries, changes)
    revision.missing = missing
    return revision
