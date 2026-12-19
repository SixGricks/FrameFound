"""The sort planner: where each file waiting in a hot folder belongs.

A shoot lands in **To Sort** and somebody moves each file to where it
lives: a client, a year, a kind of footage. This works out that move from
where files like it already are, and reports it. **It moves nothing.**
FrameFound does not change originals; the person does the moving, in the
Finder or Explorer, and the catalogue follows the file (scanner/relocate.py).

The evidence, strongest first:

1. **course**: the file was shot inside a course outline (media/geofences.py);
   its neighbours are the sorted files shot inside the same outline.
2. **place**: it was shot within `NEAR_KM` of files already sorted.
3. **day**: no position, but the same camera shot other files that day
   and those are sorted.

From the neighbours, the ones of its own kind (the same camera, failing
that the same media type) are kept, and the folder most of them are in is
the answer. When those neighbours are all from another year and their
folder has that year in its path, the year is swapped for the file's own:
`Coatesville/2025/Drone` becomes `Coatesville/2026/Drone`, marked as a new
folder if nothing is in it yet.

No model is asked. It is counting, so the reason can be said in a line:
"14 of 16 DJI files shot at Jacobs Creek are in Jacobs Creek/2026/Drone".
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Geofence, Library, catalogued
from framefound.media import geofences
from framefound.media.geo import haversine_km

COURSE = "course"
PLACE = "place"
DAY = "day"
NONE = "none"

# As far as Places groups by default.
NEAR_KM = 0.75
# The grid the sorted files are bucketed in, in degrees. A cell is at least
# as wide as NEAR_KM up to about 52 degrees north or south; beyond that the
# two cells either side are still looked in, which covers it to 69.
_CELL = 0.01


@dataclass(frozen=True)
class Item:
    id: uuid.UUID
    relative_path: str
    media_type: str
    camera: str | None = None
    lat: float | None = None
    lon: float | None = None
    captured: datetime | None = None

    @property
    def folder(self) -> str:
        return self.relative_path.rpartition("/")[0]

    @property
    def filename(self) -> str:
        return self.relative_path.rpartition("/")[2]

    @property
    def day(self) -> date | None:
        return self.captured.date() if self.captured else None


@dataclass(frozen=True)
class Move:
    asset_id: uuid.UUID
    filename: str
    from_folder: str
    # None: nothing to go on, or nothing agrees.
    to_folder: str | None
    basis: str
    why: str
    # Nothing sorted is in `to_folder` yet.
    new_folder: bool = False
    # Of the neighbours counted, how many are in the folder suggested (or,
    # for a swapped year, in last time's folder).
    agree: int = 0
    of: int = 0

    @property
    def sure(self) -> bool:
        """Most of the neighbours agree."""
        return self.to_folder is not None and self.agree * 2 > self.of


@dataclass
class Plan:
    library: str
    hot_folders: list[str]
    moves: list[Move] = field(default_factory=list)
    sorted_files: int = 0

    @property
    def placed(self) -> int:
        return sum(1 for move in self.moves if move.to_folder is not None)


def _kind(item: Item) -> str:
    return item.camera or item.media_type


def _kind_words(item: Item, count: int) -> str:
    what = item.camera or {"video": "video", "image": "photo", "audio": "sound"}.get(
        item.media_type, item.media_type
    )
    return f"{what} file" if count == 1 else f"{what} files"


def _swap_year(folder: str, was: int, now: int) -> str | None:
    parts = folder.split("/")
    if str(was) not in parts:
        return None
    return "/".join(str(now) if part == str(was) else part for part in parts)


class _Sorted:
    """The files already sorted, indexed three ways."""

    def __init__(self, items: list[Item], fences: list[geofences.Fence]) -> None:
        self.folders = {item.folder for item in items}
        self.fences = fences
        self.cells: dict[tuple[int, int], list[Item]] = {}
        self.days: dict[tuple[date, str], list[Item]] = {}
        self.inside: dict[str, list[Item]] = {f.id: [] for f in fences}
        for item in items:
            if item.lat is not None and item.lon is not None:
                self.cells.setdefault(self._cell(item.lat, item.lon), []).append(item)
                held = self.fence_of(item.lat, item.lon)
                if held is not None:
                    self.inside[held.id].append(item)
            if item.day is not None and item.camera:
                self.days.setdefault((item.day, item.camera), []).append(item)

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        return (int(lat // _CELL), int(lon // _CELL))

    def fence_of(self, lat: float, lon: float) -> geofences.Fence | None:
        # The first made keeps what two outlines share, as on Places.
        return next((f for f in self.fences if f.holds(lat, lon)), None)

    def near(self, lat: float, lon: float) -> list[Item]:
        row, col = self._cell(lat, lon)
        found: list[Item] = []
        for r in (row - 1, row, row + 1):
            for c in (col - 2, col - 1, col, col + 1, col + 2):
                for item in self.cells.get((r, c), ()):
                    assert item.lat is not None and item.lon is not None
                    if haversine_km(lat, lon, item.lat, item.lon) <= NEAR_KM:
                        found.append(item)
        return found

    def neighbours(self, item: Item) -> tuple[str, str, list[Item]]:
        """The basis, the words for where, and the sorted files that count."""
        if item.lat is not None and item.lon is not None:
            held = self.fence_of(item.lat, item.lon)
            if held is not None and self.inside[held.id]:
                return COURSE, f"shot at {held.name}", self.inside[held.id]
            close = self.near(item.lat, item.lon)
            if close:
                return PLACE, "shot at the same place", close
        if item.day is not None and item.camera:
            same = self.days.get((item.day, item.camera), [])
            if same:
                return DAY, f"shot on {item.day.isoformat()}", same
        return NONE, "", []


def _move(
    item: Item,
    to: str | None,
    basis: str,
    why: str,
    new_folder: bool = False,
    agree: int = 0,
    of: int = 0,
) -> Move:
    return Move(item.id, item.filename, item.folder, to, basis, why, new_folder, agree, of)


def plan_one(item: Item, placed: _Sorted, hot: list[str]) -> Move:
    basis, where, around = placed.neighbours(item)
    if not around:
        if item.lat is None and item.day is None:
            reason = "It has no position and no capture time to go by."
        else:
            reason = (
                "Nothing already sorted was shot at the same place, or that day by that camera."
            )
        return _move(item, None, NONE, reason)

    # Its own kind: the same camera where any neighbour has it, else the
    # same media type, else whatever is there.
    kin = [n for n in around if item.camera and n.camera == item.camera]
    by_camera = bool(kin)
    if not kin:
        kin = [n for n in around if n.media_type == item.media_type] or around
    label = (
        _kind_words(item, len(kin))
        if by_camera or all(n.media_type == item.media_type for n in kin)
        else ("file" if len(kin) == 1 else "files")
    )

    year = item.captured.year if item.captured else None
    this_year = [n for n in kin if year is not None and n.captured and n.captured.year == year]
    pool = this_year or kin
    folder, agree = Counter(n.folder for n in pool).most_common(1)[0]
    counted = f"{agree} of {len(pool)} {label} {where}"
    if not folder:
        return _move(
            item,
            None,
            NONE,
            f"{counted} sit at the top of the library, in no folder.",
        )

    to, new = folder, False
    if not this_year and year is not None:
        # Last time's folder, for this year.
        years = Counter(
            n.captured.year for n in pool if n.folder == folder and n.captured is not None
        )
        was = years.most_common(1)[0][0] if years else None
        swapped = _swap_year(folder, was, year) if was is not None else None
        if swapped is not None and swapped != folder:
            to, new = swapped, swapped not in placed.folders
            why = f"{counted} are in {folder}, from {was}; this is {year}."
            if agree == 1:
                why = f"{counted} is in {folder}, from {was}; this is {year}."
            return _guard(item, to, basis, why, hot, new, agree, len(pool))
    verb = "is" if agree == 1 else "are"
    return _guard(item, to, basis, f"{counted} {verb} in {folder}.", hot, new, agree, len(pool))


def _guard(
    item: Item, to: str, basis: str, why: str, hot: list[str], new: bool, agree: int, of: int
) -> Move:
    """Never send a file to a hot folder, or to where it already is."""
    lowered = to.lower()
    if any(lowered == h.lower() or lowered.startswith(h.lower() + "/") for h in hot):
        return _move(item, None, NONE, "Its neighbours are waiting to be sorted too.")
    if to == item.folder:
        return _move(item, None, NONE, "It is already where its neighbours are.")
    return _move(item, to, basis, why, new, agree, of)


def plan(
    waiting: list[Item],
    placed: list[Item],
    fences: list[geofences.Fence],
    hot: list[str],
) -> list[Move]:
    """A move for every waiting file, in folder then name order."""
    index = _Sorted(placed, fences)
    moves = [plan_one(item, index, hot) for item in waiting]
    moves.sort(key=lambda m: (m.to_folder is None, m.to_folder or "", m.from_folder, m.filename))
    return moves


# ------------------------------------------------------------- the catalogue


def hot_folders(library: Library) -> list[str]:
    from framefound.scanner.hot import _names

    return _names(library.hot_folders)


def _in(folder: str, path: str) -> bool:
    return path.lower().startswith(folder.lower() + "/")


async def for_library(db: AsyncSession, library: Library, folder: str | None = None) -> Plan:
    """The plan for one library's hot folders, or for one `folder` of it."""
    hot = hot_folders(library)
    wanted = [folder.strip("/ ")] if folder and folder.strip("/ ") else hot
    rows = (
        await db.execute(
            select(
                Asset.id,
                Asset.relative_path,
                Asset.media_type,
                Asset.camera_model,
                Asset.gps_lat,
                Asset.gps_lon,
                Asset.captured_wall,
                Asset.captured_at,
            ).where(
                Asset.library_id == library.id,
                catalogued(),
                Asset.availability != "missing",
            )
        )
    ).all()
    waiting: list[Item] = []
    placed: list[Item] = []
    for asset_id, path, media_type, camera, lat, lon, wall, at in rows:
        item = Item(asset_id, path, media_type, camera, lat, lon, wall or at)
        if any(_in(name, path) for name in wanted):
            waiting.append(item)
        elif not any(_in(name, path) for name in hot):
            placed.append(item)
    fence_rows = (
        await db.execute(select(Geofence).order_by(Geofence.created_at, Geofence.id))
    ).scalars()
    fences = [
        geofences.fence(str(row.id), row.name, [(float(p[0]), float(p[1])) for p in row.ring])
        for row in fence_rows
        if row.ring
    ]
    return Plan(
        library=library.name,
        hot_folders=wanted,
        moves=plan(waiting, placed, fences, hot),
        sorted_files=len(placed),
    )


def as_csv(found: Plan) -> str:
    """The plan as a sheet to work down: one file a line."""
    import csv
    import io

    out = io.StringIO()
    sheet = csv.writer(out)
    sheet.writerow(["file", "now in", "move to", "new folder", "why"])
    for move in found.moves:
        sheet.writerow(
            [
                move.filename,
                move.from_folder,
                move.to_folder or "",
                "yes" if move.new_folder else "",
                move.why,
            ]
        )
    return out.getvalue()
