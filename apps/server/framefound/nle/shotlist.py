"""What an edit needs to know about a shot: what it is, was it used, where
its still is, and how it is written down.

Three kinds of rule, each kept in one place because more than one part of
the app asks:

- **"Used in a cut."** A shot was used when a piece of a cut overlaps it by
  a second, or by half the piece if the piece is shorter than two. The
  connector's `find_shots` flags such shots; anything that compares a
  model's taste with what an editor actually chose reads the same rule, so
  the two can never disagree about what "used" means.
- **"This shot's still."** The picture already on disk for a moment of a
  clip. Finding one never makes one: nothing here starts ffmpeg or waits on
  the proxy store, so it is safe behind a page that is only looking.
- **"Which shots, and how each reads."** The shot search behind
  `find_shots` (`ShotFilter`, `select_shots`), which moment a capture date
  means in a library's time zone (`capture_bounds`), why a search listed
  nothing (`why_empty`), the one-line description of a shot Claude reads
  (`shot_line`, `window_line`) and the short words in it (`short_id`,
  `clip_name`, `score`), and writing a cut into history (`record_cut`). A
  local model drafting a cut is shown the same lines, and its cut is
  recorded the same way, so what it reads is what Claude reads.

This module imports nothing from `framefound.mcp`. That package imports the
optional `mcp` SDK at the top of its files, so API and job code cannot
import it; these rules used to live there and were out of their reach.
`mcp/shots.py` and `mcp/compact.py` keep every name they had, bound to the
ones here, and turn a `ShotError` into the connector's own error with the
same words.
"""

import asyncio
import re
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.config import Settings, get_settings
from framefound.db.models import (
    Asset,
    Cut,
    CutPiece,
    Frame,
    Library,
    Look,
    ShotWindow,
    catalogued,
)
from framefound.media import black, capture_time, folders, motion

# A piece counts as having used a window when they overlap by a second, or
# by half the piece if it is shorter than two.
USED_OVERLAP_S = 1.0
# A sampled frame this close to the moment asked for shows the same picture.
STILL_NEAR_MS = 600
# Clip ids asked about in one query: a library's worth in a single IN list
# is more bound values than SQLite takes.
PIECES_CHUNK = 500
# Cut sources that count as footage that went somewhere the moment they are
# written: Claude's cuts and imported timelines. A local draft ("local")
# counts once it has been sent.
FINISHED_SOURCES = ("mcp", "import")
# A piece's reason as kept in history (`cut_pieces.note`); a CutIn note is
# at most this long already.
NOTE_CHARS = 500
# The provenance names a cut records a build by, and each column's length:
# a value cut to fit is better than a cut that is not recorded at all.
PROVENANCE = {
    "model": 200,
    "model_revision": 64,
    "variant": 100,
    "runtime": 30,
    "runtime_version": 40,
    "prompt_version": 40,
}

Piece = tuple[int, int, str]  # in_ms, out_ms, the cut's title


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def used_by(window: ShotWindow, pieces: Sequence[Piece]) -> list[str]:
    """The titles of the cuts that used this shot, each once, in the order
    their pieces were given."""
    titles: list[str] = []
    w0, w1 = window.start_ms / 1000, window.end_ms / 1000
    for in_ms, out_ms, title in pieces:
        p0, p1 = in_ms / 1000, out_ms / 1000
        need = min(USED_OVERLAP_S, 0.5 * (p1 - p0))
        if _overlap(w0, w1, p0, p1) >= max(need, 0.05) and title not in titles:
            titles.append(title)
    return titles


def counts_as_used() -> Any:
    """The SQL condition for "this cut is footage that went somewhere": one
    the connector built, one imported from a finished timeline, or a local
    model's draft whose Premiere file has been downloaded.

    Cut history also holds drafts a local model wrote. Three drafts of one
    folder must not mark half of it used (and the Editor, told to prefer
    unused shots, would then avoid its own last attempt), and a draft nobody
    sent to Premiere must not become the truth a model is measured against.
    So every reader that means "used" or "finished" applies this, and this
    is the only place that says which cuts those are. Cuts written before
    drafts existed are all `mcp` or `import`, so they count as they did.

    Written as a list of the sources that count rather than "not local":
    the same rows for every source FrameFound writes, and a source nobody
    expected is not quietly taken for finished work."""
    return or_(Cut.source.in_(FINISHED_SOURCES), Cut.sent_at.is_not(None))


async def pieces_by_asset(
    db: AsyncSession,
    asset_ids: Sequence[uuid.UUID],
    *,
    cut_ids: Collection[uuid.UUID] | None = None,
) -> dict[uuid.UUID, list[Piece]]:
    """The pieces cut from each of these clips, by clip.

    Without `cut_ids`, the pieces of every cut that `counts_as_used` (what
    `find_shots` flags as used). With `cut_ids`, only the pieces of those
    cuts, and the rule is not applied again: the caller chose them (Compare
    only offers cuts that already pass it). An empty collection means no
    cut counts, which is not the same as not having said."""
    out: dict[uuid.UUID, list[Piece]] = {}
    only = None if cut_ids is None else list(cut_ids)
    if not asset_ids or only == []:
        return out
    for chunk_start in range(0, len(asset_ids), PIECES_CHUNK):
        chunk = asset_ids[chunk_start : chunk_start + PIECES_CHUNK]
        query = (
            select(CutPiece.asset_id, CutPiece.in_ms, CutPiece.out_ms, Cut.title)
            .join(Cut, Cut.id == CutPiece.cut_id)
            .where(CutPiece.asset_id.in_(chunk))
        )
        if only is not None:
            query = query.where(CutPiece.cut_id.in_(only))
        else:
            query = query.where(counts_as_used())
        rows = (await db.execute(query)).all()
        for asset_id, in_ms, out_ms, title in rows:
            out.setdefault(uuid.UUID(str(asset_id)), []).append(
                (int(in_ms), int(out_ms), str(title))
            )
    return out


async def still_path(
    db: AsyncSession,
    asset_id: uuid.UUID,
    ts_ms: int,
    settings: Settings | None = None,
    *,
    nearest: bool = True,
) -> Path | None:
    """The picture already on disk for `ts_ms` of a clip, or None.

    In order: the still the shot analysis saved at exactly that moment; the
    clip's closest sampled frame when it is within 0.6 s; and, only when
    `nearest`, that closest frame however far off it is (better than a blank
    tile on a contact sheet, wrong for showing a model "this shot").

    Reads only. It never grabs a frame from the proxy, so a shot without a
    picture stays without one here; the file checks run in a thread because
    the data folder may be a slow disk."""
    found = await still_found(
        db, asset_id, ts_ms, (settings or get_settings()).data_dir, nearest=nearest
    )
    return found[0] if found is not None else None


async def still_found(
    db: AsyncSession,
    asset_id: uuid.UUID,
    ts_ms: int,
    data_dir: Path,
    *,
    nearest: bool = True,
    skip: Collection[Path] = (),
) -> tuple[Path, int] | None:
    """`still_path`, with the moment the picture actually shows: `ts_ms` for
    the saved still, the frame's own moment for a sampled frame.

    The moment comes from the frame's row, never from the file's name. A
    photograph's frame row points at a picture made for something else, and
    a clip nothing could be decoded from has one row at 0 pointing at its
    thumbnail, so the name does not always say when. Whoever labels a tile
    or tells a model "this is 0:07" needs the row's answer.

    `skip` is files to step past: ones the caller found here, opened, and
    could not read as a picture. This lookup only asks whether a file is
    there, so half a JPEG left by an ffmpeg that was stopped looks like a
    still to it; and because the saved still is tried first, that one file
    would otherwise stand in front of every sampled frame the clip has.
    Handed back in `skip`, it is treated as not there and the answer is the
    next file in the same order.

    This is the lookup itself; `still_path` is it without the moment. It
    takes the data folder rather than the settings because the one caller
    that goes on to grab a missing still (`processing.shots.still_at`) is
    handed a folder."""
    # Imported here, as everywhere else: processing.shots brings numpy and
    # the decode path with it, and most callers of this module never ask
    # for a still.
    from framefound.processing import shots

    saved = data_dir / shots.still_relpath(asset_id, ts_ms)
    if saved not in skip and await asyncio.to_thread(saved.is_file):
        return saved, ts_ms
    by_closeness = (
        select(Frame.ts_ms, Frame.relative_path)
        .where(Frame.asset_id == asset_id)
        .order_by(func.abs(Frame.ts_ms - ts_ms), Frame.ts_ms)
    )
    # One row is all that is ever needed unless files are being stepped
    # past. Then the clip's rows are read in order and matched by the path
    # they resolve to, since that is what the caller was given; it happens
    # only after a file has failed to read, which is rare.
    rows: Any = (await db.execute(by_closeness if skip else by_closeness.limit(1))).all()
    for frame_ms, relative in rows:
        path = data_dir / str(relative)
        if path in skip:
            continue
        shown_ms = int(frame_ms)
        if not nearest and abs(shown_ms - ts_ms) > STILL_NEAR_MS:
            return None
        return (path, shown_ms) if await asyncio.to_thread(path.is_file) else None
    return None


# --- the short words of a line (moved from mcp/compact.py) ---------------------

# Ids are the first eight hex characters of the asset's UUID; every
# connector tool that takes an asset id accepts one.
SHORT = 8
_DJI = re.compile(r"^DJI_\d{14}_(\d{4})_\w+$", re.IGNORECASE)


def short_id(value: uuid.UUID | str) -> str:
    return str(value).replace("-", "")[:SHORT]


def clip_name(filename: str, width: int = 24) -> str:
    """A name short enough for a table: DJI_20261103051509_0639_D.MP4 is
    DJI_0639 (the counter is what the operator says out loud); anything
    else loses its extension and is cut to `width`."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    found = _DJI.match(stem)
    if found:
        return f"DJI_{found.group(1)}"
    stem = stem.replace(" ", "_")
    return stem if len(stem) <= width else stem[: width - 1] + "…"


def score(value: float | None) -> str:
    """.91 rather than 0.91: two characters saved on every line."""
    if value is None:
        return ""
    text = f"{value:.2f}"
    return text[1:] if text.startswith("0") else text


LIGHT_SHORT = {
    "golden hour": "golden",
    "blue hour": "blue",
    "low sun": "low-sun",
    "mid sun": "mid-sun",
    "high sun": "high-sun",
}


# --- reading a shot filter (moved from mcp/shots.py) ---------------------------

# How many windows one search reads before its Python filters. The
# connector's own SCAN_LIMIT is passed in by `find_shots`, so a test that
# lowers that one still reaches the query.
SCAN_LIMIT = 20000

MOVE_ALIASES = {
    "glide": "lateral glide",
    "lateral": "lateral glide",
    "truck": "lateral glide",
    "drift": "top-down drift",
    "top down": "top-down drift",
    "topdown": "top-down drift",
    "push": "push-in",
    "push in": "push-in",
    "pushin": "push-in",
    "dolly in": "push-in",
    "forward": "push-in",
    "pull": "pull-out",
    "pull out": "pull-out",
    "pullout": "pull-out",
    "dolly out": "pull-out",
    "reveal": "pull-out",
    "still": "static",
    "locked off": "static",
    "ascend": "rise",
    "climb": "rise",
    "boom up": "rise",
    "sink": "descend",
    "boom down": "descend",
}
LIGHT_ALIASES = {
    "golden": "golden hour",
    "sunset": "golden hour",
    "sunrise": "golden hour",
    "blue": "blue hour",
    "dusk": "blue hour",
    "low": "low sun",
    "mid": "mid sun",
    "midday": "high sun",
    "high": "high sun",
    "noon": "high sun",
}
SKY_WORDS = {"overcast": "overcast", "cloudy": "overcast", "direct": "direct", "sunny": "direct"}
SPEED_CHOICES = tuple(int(s * 100) for s in motion.SPEEDS)


class ShotError(ValueError):
    """A filter that cannot be read; the message names the choices.

    The connector turns it into its own error with the same words, so what
    Claude is told did not change when this moved out of it."""


def normalise_move(value: str) -> str:
    key = value.strip().lower().replace("_", " ")
    key = MOVE_ALIASES.get(key, key)
    if key not in motion.MOVES and key.endswith("s") and key[:-1] in motion.MOVES:
        key = key[:-1]
    if key not in motion.MOVES:
        raise ShotError(f"No move called {value!r}. Moves: {', '.join(motion.MOVES)}")
    return key


def normalise_light(value: str) -> tuple[str, str]:
    """('light', class) or ('sky', overcast|direct)."""
    key = value.strip().lower().replace("_", " ")
    if key in SKY_WORDS:
        return "sky", SKY_WORDS[key]
    key = LIGHT_ALIASES.get(key, key)
    from framefound.media.sun import LIGHT_CLASSES

    if key not in LIGHT_CLASSES:
        raise ShotError(
            f"No light called {value!r}. Light: {', '.join(LIGHT_CLASSES)}, overcast, direct"
        )
    return "light", key


def speed_of(at_speed: int) -> float:
    if at_speed not in SPEED_CHOICES:
        raise ShotError(f"at_speed is a percentage, one of {', '.join(map(str, SPEED_CHOICES))}")
    return at_speed / 100


def smooth_at(window: ShotWindow, at_speed: int) -> float:
    by = window.smooth_by_speed or {}
    value = by.get(str(at_speed))
    return float(value) if value is not None else float(window.smooth or 0.0)


# --- capture bounds: which moment a date or time means -------------------------
#
# "After 3 pm on the 10th" was read as 15:00 UTC, which in Pennsylvania is
# ten in the morning: the search answered about a different part of the day
# from the one asked for, and when that left nothing it blamed the shot
# analysis (2026-12-10). A bound that states no offset is now the time on the
# wall where the library's cameras are, the zone `media/capture_time.py`
# already places their clocks in.


def parse_when(text: str, zone: str | None = None) -> datetime:
    """A capture bound from ISO text, as a moment in UTC.

    An offset or Z in the text is honoured as given. A date or time without
    one is local time in `zone` (an IANA name), daylight saving included;
    with no zone it is UTC, which is how every such bound was read before
    libraries had zones.

    A bare date is the start of that day, for `captured_before` as for
    `captured_after`: that is what it has always meant to callers that
    window by day (after the 9th, before the 10th: the 9th), and an
    existing call must keep its answer. The whole of the 10th is after
    2026-12-10 and before 2026-12-11, and an answer whose window ends on
    a bare date says so (`CaptureBounds.note`)."""
    return _moment(text, zone)[0]


def _day(text: str) -> date | None:
    """The date a bound is, when it is a date and nothing more."""
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        return None


def _nth(day: int) -> str:
    """10 as "10th", 22 as "22nd"."""
    ending = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{ending}"


def _moment(text: str, zone: str | None) -> tuple[datetime, bool]:
    """`parse_when`, and whether the zone decided the answer: the text gave
    no offset of its own."""
    cleaned = text.strip()
    try:
        day = _day(cleaned)
        if day is not None:
            return _in_zone(datetime.combine(day, time.min), zone), True
        when = datetime.fromisoformat(cleaned)
        if when.tzinfo is not None:
            return when.astimezone(UTC), False
        return _in_zone(when, zone), True
    except (ValueError, OverflowError):
        raise ShotError(
            f"{text!r} is not an ISO date; give one like 2026-12-10 or 2026-12-10T15:00:00"
        ) from None


def _in_zone(wall: datetime, zone: str | None) -> datetime:
    return capture_time.in_zone(wall, zone) if zone else wall.replace(tzinfo=UTC)


def _names(names: Sequence[str], most: int = 3) -> str:
    """A few names in a row: "GELCO, Intel", or "GELCO, Intel, Church +2"."""
    shown = ", ".join(names[:most])
    return shown + (f" +{len(names) - most}" if len(names) > most else "")


@dataclass(frozen=True)
class ZoneBounds:
    """The capture bounds as moments, for the libraries that keep one zone."""

    zone: str | None  # an IANA name; None where no zone is set, read as UTC
    library_ids: tuple[uuid.UUID, ...]
    library_names: tuple[str, ...]
    after: datetime | None
    before: datetime | None


@dataclass(frozen=True)
class CaptureBounds:
    """`captured_after` and `captured_before` as the caller wrote them, read
    for the libraries a search covers (`capture_bounds`).

    A bound with no offset is local time, and local to where depends on the
    library. So there is one reading per zone among the libraries, and each
    library's footage is held to its own: with no library named, "after 3
    pm" means 3 pm where each library's cameras were. Nearly always that is
    a single reading."""

    after_text: str
    before_text: str
    # Whether a zone decided anything: some bound came without an offset.
    local: bool
    zones: tuple[ZoneBounds, ...]

    def after_where(self) -> list[Any]:
        """The SQL condition on `Asset` for `captured_after`; none if not given."""
        return self._where([(zone, zone.after) for zone in self.zones], late=False)

    def before_where(self) -> list[Any]:
        """The SQL condition on `Asset` for `captured_before`; none if not given."""
        return self._where([(zone, zone.before) for zone in self.zones], late=True)

    def _where(self, sides: list[tuple[ZoneBounds, datetime | None]], *, late: bool) -> list[Any]:
        given = [(zone, when) for zone, when in sides if when is not None]
        if not given:
            return []

        def held(when: datetime) -> Any:
            return Asset.captured_at <= when if late else Asset.captured_at >= when

        if len({when for _, when in given}) == 1:
            return [held(given[0][1])]
        return [
            or_(*(and_(Asset.library_id.in_(zone.library_ids), held(when)) for zone, when in given))
        ]

    def backwards(self) -> bool:
        """Whether the window ends before it starts, in every zone it was
        read in: the two bounds were probably given the wrong way round."""
        return all(
            zone.after is not None and zone.before is not None and zone.after > zone.before
            for zone in self.zones
        )

    def _day_after(self) -> tuple[date, date] | None:
        """The day `captured_before` names when it is a bare date, and the
        day after it: the date to pass to take that day in. None for a
        bound with a time, and for the last day a date can be."""
        day = _day(self.before_text) if self.before_text else None
        if day is None or day == date.max:
            return None
        return day, day + timedelta(days=1)

    def no_room(self) -> str:
        """What to say when the window has no length because it ends on a
        bare date that is not after the day it starts on: the same date
        given twice to mean "that day", most often. "" otherwise."""
        ends = self._day_after()
        if ends is None or not self.after_text:
            return ""
        try:
            starts = _day(self.after_text) or datetime.fromisoformat(self.after_text).date()
        except ValueError:
            return ""
        if ends[0] > starts or starts == date.max:
            return ""
        return (
            f"captured_before {self.before_text} stops at the start of that day, which is "
            f"not after captured_after {self.after_text}. For the whole of the "
            f"{_nth(starts.day)} pass captured_after {starts.isoformat()} and "
            f"captured_before {(starts + timedelta(days=1)).isoformat()}."
        )

    def note(self) -> str:
        """How a bound without an offset was read, for the answer to carry;
        "" when every bound stated its own. When `captured_before` is a bare
        date it also says where that stops, since "before the 10th" reads to
        many as taking the 10th in."""
        if not self.local:
            return ""
        said = self._read_as()
        ends = self._day_after()
        if ends is not None:
            said += (
                f" captured_before {self.before_text} stops at the start of that day; "
                f"pass {ends[1].isoformat()} to take in the {_nth(ends[0].day)}."
            )
        return said

    def _read_as(self) -> str:
        lead = "Capture dates without an offset were read "
        if len(self.zones) > 1:
            each = "; ".join(
                f"{_names(zone.library_names)} {zone.zone or 'UTC (no time zone set)'}"
                for zone in self.zones
            )
            return f"{lead}in each library's own time zone: {each}."
        only = self.zones[0]
        if only.zone:
            return f"{lead}as {only.zone} time."
        if len(only.library_names) == 1:
            who = f"{only.library_names[0]} has"
        elif only.library_names:
            who = f"{_names(only.library_names)} have"
        else:
            # Nothing to set a zone on, so that advice is left out.
            return (
                f"{lead}as UTC: there is no library to take a time zone from. "
                "Give an offset (2026-12-10T15:00:00-05:00)."
            )
        return (
            f"{lead}as UTC: {who} no time zone set. Give an offset "
            "(2026-12-10T15:00:00-05:00), or set the library's time zone in its settings."
        )


def library_zone(library: Library) -> str | None:
    """The zone a library's cameras' clocks are set to, or None when none
    is set (or the one set cannot be loaded on this machine)."""
    found = capture_time.zone_for("", library.time_zone, {})
    return found[0] if found is not None else None


def capture_bounds(
    after: str | None, before: str | None, libraries: Sequence[Library]
) -> CaptureBounds | None:
    """`find_shots`' and `find_media`'s two capture bounds, read for the
    libraries the search covers: the one named, or all of them. None when
    neither bound was given; ShotError for text that is not an ISO date.

    A bound without an offset is read once per zone among `libraries`
    (`parse_when`); one that states its offset means the same moment
    everywhere."""
    after_text, before_text = (after or "").strip(), (before or "").strip()
    if not after_text and not before_text:
        return None
    by_zone: dict[str | None, list[Library]] = {}
    for library in sorted(libraries, key=lambda found: found.name.lower()):
        by_zone.setdefault(library_zone(library), []).append(library)
    if not by_zone:
        by_zone[None] = []
    local = False
    zones: list[ZoneBounds] = []
    # Libraries with a zone first, by name; those without one last.
    for zone, members in sorted(by_zone.items(), key=lambda item: (item[0] is None, item[0] or "")):
        starts = _moment(after_text, zone) if after_text else None
        ends = _moment(before_text, zone) if before_text else None
        local = local or bool(starts and starts[1]) or bool(ends and ends[1])
        zones.append(
            ZoneBounds(
                zone=zone,
                library_ids=tuple(library.id for library in members),
                library_names=tuple(library.name for library in members),
                after=starts[0] if starts else None,
                before=ends[0] if ends else None,
            )
        )
    if not local:
        # Every bound stated its offset: one moment, whatever the library.
        zones = [ZoneBounds(None, (), (), zones[0].after, zones[0].before)]
    return CaptureBounds(after_text, before_text, local, tuple(zones))


# --- a local model's opinion of a shot (moved from mcp/shots.py; L3) -----------


async def shot_looks(
    db: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[tuple[uuid.UUID, int, int], Look]:
    """The current looks of these clips' shots, by (asset, start, end).

    Joined on the shot's times, never on a window id: windows are rebuilt on
    every re-analysis, and looking/store.py keeps a look current only while
    its times are still a window's.
    """
    out: dict[tuple[uuid.UUID, int, int], Look] = {}
    if not asset_ids:
        return out
    rows = (
        await db.execute(
            select(Look).where(
                Look.asset_id.in_(asset_ids),
                Look.current.is_(True),
                Look.ok.is_(True),
                Look.start_ms.is_not(None),
                Look.end_ms.is_not(None),
            )
        )
    ).scalars()
    for look in rows:
        if look.start_ms is not None and look.end_ms is not None:
            out[(uuid.UUID(str(look.asset_id)), look.start_ms, look.end_ms)] = look
    return out


def window_score() -> Any:
    """The score of the current, successful look at a window's times, as a
    column of a query over `ShotWindow` (NULL when no model looked)."""
    return (
        select(Look.score)
        .where(
            Look.asset_id == ShotWindow.asset_id,
            Look.start_ms == ShotWindow.start_ms,
            Look.end_ms == ShotWindow.end_ms,
            Look.current.is_(True),
            Look.ok.is_(True),
        )
        .limit(1)
        .scalar_subquery()
    )


def score_word(look: Look | None) -> str:
    """The words a shot's line ends with: "" when no model looked at it, so
    the line is exactly what it was before scores existed."""
    if look is None or look.score is None:
        return ""
    return f" score {look.score}" + (" made-up" if look.demo else "")


# --- one shot, written down (moved from mcp/shots.py) --------------------------


def window_line(
    window: ShotWindow,
    at_speed: int = 100,
    *,
    sequence_fps: float = 29.97,
    used: bool = False,
    with_subjects: bool = True,
) -> str:
    """The compact description of one window, without the clip: times,
    move, smoothness, energy, light, subjects, and flags."""
    start, end = window.start_ms / 1000, window.end_ms / 1000
    # ASCII dashes and two subjects: twenty lines must stay near 2 KB.
    parts = [f"{start:.1f}-{end:.1f}s", window.move.replace(" ", "-")]
    if window.direction and window.move != "static":
        parts.append(window.direction)
    if at_speed == 100:
        parts.append(f"smooth {score(window.smooth)}")
    else:
        parts.append(f"smooth@{at_speed}% {score(smooth_at(window, at_speed))}")
    parts.append(f"energy {window.energy}")
    if window.light:
        parts.append(LIGHT_SHORT.get(window.light, window.light))
    sky = (window.look or {}).get("sky")
    if sky == "overcast":
        parts.append("overcast")
    if with_subjects and window.subjects:
        parts.append(",".join(list(window.subjects)[:2]))
    if at_speed != 100:
        length = (end - start) / (at_speed / 100)
        parts.append(f"->{length:.1f}s")
        if (
            at_speed < 100
            and window.source_fps
            and window.source_fps * at_speed / 100 < sequence_fps * 0.97
        ):
            parts.append("dup")
    if used:
        parts.append("used")
    return " ".join(parts)


def shot_line(
    asset: Asset,
    window: ShotWindow,
    at_speed: int = 100,
    *,
    sequence_fps: float = 29.97,
    used: bool = False,
) -> str:
    """A `find_shots` line without its score or local path: the clip's
    short id and name, then `window_line`. `parse_shot` reads it back, so
    anything added to a line goes after it, never into it."""
    return f"{short_id(asset.id)} {clip_name(asset.filename)} " + window_line(
        window, at_speed, sequence_fps=sequence_fps, used=used
    )


def shot_snapshot(window: ShotWindow | None, speed: float = 1.0) -> dict[str, Any]:
    """What a piece's window was, for cut history."""
    if window is None:
        return {}
    key = motion.speed_key(speed)
    return {
        "idx": window.idx,
        "start_ms": window.start_ms,
        "end_ms": window.end_ms,
        "move": window.move,
        "direction": window.direction,
        "smooth": (window.smooth_by_speed or {}).get(key, window.smooth),
        "energy": window.energy,
        "light": window.light,
        "sky": (window.look or {}).get("sky"),
        "subjects": list((window.subjects or {}).keys())[:4],
    }


def best_window(windows: list[ShotWindow], in_s: float, out_s: float) -> ShotWindow | None:
    best, overlap = None, 0.0
    for window in windows:
        found = _overlap(window.start_ms / 1000, window.end_ms / 1000, in_s, out_s)
        if found > overlap:
            best, overlap = window, found
    return best


async def pieces_on_black(
    db: AsyncSession, pieces: Sequence[tuple[uuid.UUID, str, float, float]]
) -> list[str]:
    """The pieces (clip id, name, in, out) of which half or more lies on a
    black shot window, each as "name in-out s". A capped lens or a fade
    is nothing to cut with (media/black.py); the caller says so and lets
    the editor decide."""
    windows = await windows_for(db, list({asset_id for asset_id, *_ in pieces}))
    found: list[str] = []
    for asset_id, name, in_s, out_s in pieces:
        dark = [
            (window.start_ms / 1000, window.end_ms / 1000)
            for window in windows.get(asset_id, [])
            if black.of_window(window.look)
        ]
        if dark and black.share(dark, in_s, out_s) >= 0.5:
            found.append(f"{name} {in_s:.1f}-{out_s:.1f}s")
    return found


async def windows_for(
    db: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[ShotWindow]]:
    out: dict[uuid.UUID, list[ShotWindow]] = {}
    if not asset_ids:
        return out
    rows = (
        (
            await db.execute(
                select(ShotWindow)
                .where(ShotWindow.asset_id.in_(asset_ids))
                .order_by(ShotWindow.asset_id, ShotWindow.idx)
            )
        )
        .scalars()
        .all()
    )
    for window in rows:
        out.setdefault(uuid.UUID(str(window.asset_id)), []).append(window)
    return out


async def record_cut(
    db: AsyncSession,
    title: str,
    pieces: list[tuple[Asset, float, float, float]],
    *,
    client: str | None,
    profile: str | None,
    created_by: uuid.UUID | None,
    source: str = "mcp",
    created_at: datetime | None = None,
    notes: Sequence[str] | None = None,
    parent: Cut | None = None,
    provenance: Mapping[str, str] | None = None,
    gains: Sequence[float | None] | None = None,
    narration_id: uuid.UUID | None = None,
    music_asset_id: uuid.UUID | None = None,
    music_gain_db: float | None = None,
) -> Cut:
    """Write a cut and its pieces, each with a snapshot of its window, and
    commit.

    `notes` is one reason per piece (kept, cut to the column, on the piece).
    `parent`, loaded in this session, makes the cut the next version of the
    parent's family: same root, `version` one above the highest in it. A
    cut with no parent is version 1 of a family of its own. `provenance`
    names the build that drafted it under its column names
    (`Answer.provenance()`, plus `variant` when there is one); a name that
    is not a provenance column is refused rather than dropped.
    """
    if gains is not None and len(gains) != len(pieces):
        raise ValueError(f"{len(gains)} gains for {len(pieces)} pieces")
    if notes is not None and len(notes) != len(pieces):
        raise ValueError(f"{len(notes)} notes for {len(pieces)} pieces")
    unknown = sorted(set(provenance or {}) - set(PROVENANCE))
    if unknown:
        raise ValueError(f"not provenance: {', '.join(unknown)}")
    libraries = {lib.id: lib for lib in (await db.execute(select(Library))).scalars()}
    counts: dict[uuid.UUID, int] = {}
    for asset, *_ in pieces:
        counts[asset.library_id] = counts.get(asset.library_id, 0) + 1
    library_id = max(counts, key=lambda k: counts[k]) if counts else None
    library = libraries.get(library_id) if library_id else None
    windows = await windows_for(db, list({asset.id for asset, *_ in pieces}))
    cut = Cut(
        title=title[:300],
        client=(client or (library.name if library else ""))[:200],
        library_id=library_id,
        source=source,
        profile=profile,
        duration_s=round(sum((out - in_) / speed for _, in_, out, speed in pieces), 3),
        piece_count=len(pieces),
        created_by=created_by,
        version=1,
        narration_id=narration_id,
        music_asset_id=music_asset_id,
        music_gain_db=music_gain_db if music_asset_id is not None else None,
    )
    if parent is not None:
        root = parent.root_id or parent.id
        highest = (
            await db.execute(
                select(func.max(Cut.version)).where(or_(Cut.id == root, Cut.root_id == root))
            )
        ).scalar_one_or_none()
        cut.root_id, cut.parent_id = root, parent.id
        cut.version = max(int(highest or 0), parent.version or 1) + 1
    for name, value in (provenance or {}).items():
        setattr(cut, name, value[: PROVENANCE[name]])
    if created_at is not None:
        cut.created_at = created_at
    db.add(cut)
    await db.flush()
    for position, (asset, in_s, out_s, speed) in enumerate(pieces):
        window = best_window(windows.get(asset.id, []), in_s, out_s)
        db.add(
            CutPiece(
                cut_id=cut.id,
                position=position,
                asset_id=asset.id,
                filename=asset.filename,
                in_ms=int(round(in_s * 1000)),
                out_ms=int(round(out_s * 1000)),
                speed=speed,
                shot=shot_snapshot(window, speed),
                note=(notes[position] if notes is not None else "")[:NOTE_CHARS],
                gain_db=gains[position] if gains is not None else None,
            )
        )
    await db.commit()
    return cut


async def family(db: AsyncSession, cut: Cut) -> list[Cut]:
    """Every version of `cut`'s family, `cut` included, oldest first.

    The family is everything sharing `coalesce(root_id, id)`. It survives
    its first version being deleted (no foreign key), and two versions
    written at the same instant may share a number, so the order is the
    version and then when each was written.
    """
    root = cut.root_id or cut.id
    rows = await db.execute(
        select(Cut)
        .where(or_(Cut.id == root, Cut.root_id == root))
        .order_by(Cut.version, Cut.created_at, Cut.id)
    )
    return list(rows.scalars().all())


# --- which shots (the body of find_shots, moved from mcp/shots.py) -------------

Order = Literal["smooth", "length", "time", "score"]
Shot = tuple[ShotWindow, Asset, list[str]]  # window, its clip, titles of cuts that used it


@dataclass
class ShotFilter:
    """What `find_shots` can ask for, already read: moves, light classes and
    skies are the normalised words (`normalise_move`, `normalise_light`),
    capture bounds are datetimes. A field left at its default asks nothing.
    """

    library_id: uuid.UUID | None = None
    # find_shots' meaning: these letters anywhere in the path, any case.
    folder: str = ""
    # This folder and everything beneath it, and nothing beside it with a
    # longer name: media.folders.under, the one definition of that.
    folder_prefix: str = ""
    asset_ids: Sequence[uuid.UUID] = ()
    captured_after: datetime | None = None
    captured_before: datetime | None = None
    # The connector's two bounds, read per library zone (`capture_bounds`).
    # Held as well as the two moments above, which a caller that already
    # has a moment keeps using.
    capture: CaptureBounds | None = None
    moves: Sequence[str] = ()
    energy: Sequence[str] = ()
    light: Sequence[str] = ()
    skies: Sequence[str] = ()
    subjects: Sequence[str] = ()
    min_smooth: float = 0.0
    at_speed: int = 100
    min_length_s: float = 0.0
    exclude_used: bool = False
    real_frames_only: bool = False
    sequence_fps: float = 29.97
    # A local model's score (L3): keep only shots scored at least this.
    min_score: int = 0
    order: Order = "smooth"


Reached = list[tuple[ShotWindow, Asset]]


@dataclass
class Dropped:
    """Which of the filters applied after the database's left no shot, and
    what reached it. Worked out only when a search that read rows matched
    none of them."""

    by: str  # the filter's name, as `find_shots` takes it ("sky" for overcast/direct)
    passed: tuple[str, ...]  # the filters of this kind the shots had already passed
    reached: Reached


@dataclass
class ShotScan:
    """What one search found, and what `find_shots` needs to say why when
    it found nothing."""

    shots: list[Shot]  # every match, in the filter's order; not limited
    # Rows the database returned before the Python filters (moves and light
    # are in SQL; smoothness, length, subjects, sky and "used" are not).
    scanned: int
    looks: dict[tuple[uuid.UUID, int, int], Look]
    # Asked only when a min_score search scanned nothing: whether the scope
    # has any window at all, and whether any of them is scored.
    any_window: bool = False
    any_scored: bool = False
    # Set only when rows were read and none matched (`why_empty` reads it).
    dropped: Dropped | None = None
    # The rows read stopped at the scan limit, so there may be more.
    cut_short: bool = False
    # Windows with no picture (lens cap, a fade to black) that were left
    # out before any filter was applied (media/black.py).
    black: int = 0

    def look_of(self, window: ShotWindow, asset: Asset) -> Look | None:
        return self.looks.get((asset.id, window.start_ms, window.end_ms))


def _aware(when: datetime | None) -> datetime | None:
    if when is None or when.tzinfo is not None:
        return when
    return when.replace(tzinfo=UTC)


_ONLINE = Asset.availability == "online"


def _scope(f: ShotFilter) -> list[Any]:
    """Where a search looks before any filter, apart from the clip being
    online: catalogued video in the library, folder or list of clips asked
    for. ShotError for a folder prefix that is not a folder."""
    where: list[Any] = [Asset.media_type == "video", catalogued()]
    if f.library_id is not None:
        where.append(Asset.library_id == f.library_id)
    if f.folder and f.folder.strip():
        where.append(
            func.lower(Asset.relative_path).contains(f.folder.strip().lower(), autoescape=True)
        )
    if f.folder_prefix:
        try:
            where.extend(folders.under(f.folder_prefix))
        except folders.FolderError as err:
            raise ShotError(str(err)) from None
    if f.asset_ids:
        where.append(Asset.id.in_(list(f.asset_ids)))
    return where


def _database_filters(f: ShotFilter) -> list[tuple[str, list[Any]]]:
    """The filters the database applies, in the order it applies them, each
    under the name `find_shots` takes it by. One list for the search and
    for the count of what each filter left (`why_empty`), so the two cannot
    come to disagree about what a filter is."""
    found: list[tuple[str, list[Any]]] = []
    after: list[Any] = []
    before: list[Any] = []
    starts, ends = _aware(f.captured_after), _aware(f.captured_before)
    if starts is not None:
        after.append(Asset.captured_at >= starts)
    if ends is not None:
        before.append(Asset.captured_at <= ends)
    if f.capture is not None:
        after.extend(f.capture.after_where())
        before.extend(f.capture.before_where())
    if after:
        found.append(("captured_after", after))
    if before:
        found.append(("captured_before", before))
    if f.moves:
        found.append(("moves", [ShotWindow.move.in_(list(f.moves))]))
    if f.energy:
        found.append(("energy", [ShotWindow.energy.in_(list(f.energy))]))
    if f.light:
        found.append(("light", [ShotWindow.light.in_(list(f.light))]))
    return found


async def scan_shots(db: AsyncSession, f: ShotFilter, *, scan_limit: int | None = None) -> ShotScan:
    """The shot windows that match `f`: online, catalogued video only, the
    SQL and Python filters exactly as `find_shots` has always applied them,
    sorted by `f.order`. ShotError for a speed or score out of range, or a
    folder prefix that is not a folder."""
    speed = speed_of(f.at_speed)
    if not 0 <= f.min_score <= 100:
        raise ShotError("min_score is a local model's 0-100 opinion; give 0 to 100")
    query = (
        select(ShotWindow, Asset)
        .join(Asset, Asset.id == ShotWindow.asset_id)
        .where(_ONLINE, *_scope(f))
    )
    for _name, conditions in _database_filters(f):
        query = query.where(*conditions)
    # The score filter and order go into SQL, before the cut to
    # SCAN_LIMIT: scored shots are few, and an unordered first 20 000
    # rows of a large archive could hold none of them.
    scored_by = window_score()
    scanned = query
    if f.min_score:
        scanned = scanned.where(scored_by >= f.min_score)
    if f.order == "score":
        scanned = scanned.order_by(
            scored_by.desc().nullslast(), ShotWindow.asset_id, ShotWindow.start_ms
        )
    limit = SCAN_LIMIT if scan_limit is None else scan_limit
    rows = (await db.execute(scanned.limit(limit))).all()
    # Why min_score found nothing: no shot in scope scored at all, or
    # none scored that high. Asked of the whole scope, not of a sample.
    any_window = any_scored = False
    if f.min_score and not rows:
        any_window = (await db.execute(query.limit(1))).first() is not None
        any_scored = (
            any_window
            and (await db.execute(query.where(scored_by.is_not(None)).limit(1))).first() is not None
        )
    # Black is not a shot: left out before the filters, so it is never
    # counted as a match, never blamed on a filter, and never used.
    read = len(rows)
    rows = [row for row in rows if not black.of_window(row[0].look)]
    on_black = read - len(rows)
    pieces = await pieces_by_asset(db, list({a.id for _, a in rows}))
    looks = await shot_looks(db, list({a.id for _, a in rows}))

    def look_of(window: ShotWindow, asset: Asset) -> Look | None:
        return looks.get((asset.id, window.start_ms, window.end_ms))

    wanted_subjects = [s.strip().lower() for s in f.subjects if s.strip()]

    def smooth_enough(window: ShotWindow, _asset: Asset) -> bool:
        return smooth_at(window, f.at_speed) >= f.min_smooth

    def scored_enough(window: ShotWindow, asset: Asset) -> bool:
        seen = look_of(window, asset)
        return seen is not None and seen.score is not None and seen.score >= f.min_score

    def long_enough(window: ShotWindow, _asset: Asset) -> bool:
        return (window.end_ms - window.start_ms) / 1000 / speed >= f.min_length_s

    def under_that_sky(window: ShotWindow, _asset: Asset) -> bool:
        return (window.look or {}).get("sky") in f.skies

    def shows_a_subject(window: ShotWindow, _asset: Asset) -> bool:
        have = [s.lower() for s in (window.subjects or {})]
        return any(any(w == h or w in h for h in have) for w in wanted_subjects)

    def real_frames(window: ShotWindow, _asset: Asset) -> bool:
        if not window.source_fps:
            return False
        return window.source_fps * speed >= f.sequence_fps * 0.97

    # The filters applied to the rows read, in order, under the names
    # `find_shots` takes them by. Only the ones asked for: a search that
    # asks for none of them calls nothing per row.
    checks: list[tuple[str, Callable[[ShotWindow, Asset], bool]]] = []
    if f.min_smooth > 0:
        checks.append(("min_smooth", smooth_enough))
    if f.min_score:
        checks.append(("min_score", scored_enough))
    if f.min_length_s > 0:
        checks.append(("min_length_s", long_enough))
    if f.skies:
        checks.append(("sky", under_that_sky))
    if wanted_subjects:
        checks.append(("subjects", shows_a_subject))
    if f.real_frames_only and speed < 1.0:
        checks.append(("real_frames_only", real_frames))

    matched: list[Shot] = []
    for window, asset in rows:
        for _name, keeps in checks:
            if not keeps(window, asset):
                break
        else:
            used = used_by(window, pieces.get(asset.id, []))
            if f.exclude_used and used:
                continue
            matched.append((window, asset, used))

    # Which filter left nothing, asked only when nothing is left: the rows
    # are gone through again one filter at a time, in the same order.
    dropped: Dropped | None = None
    if rows and not matched:
        reached: Reached = [(window, asset) for window, asset in rows]
        passed: list[str] = []
        for name, keeps in checks:
            kept = [pair for pair in reached if keeps(*pair)]
            if not kept:
                dropped = Dropped(name, tuple(passed), reached)
                break
            reached = kept
            passed.append(name)
        else:
            # Every one got this far, so each was dropped for being used.
            dropped = Dropped("exclude_used", tuple(passed), reached)

    def key(item: Shot) -> tuple[Any, ...]:
        window, asset, _ = item
        length = window.end_ms - window.start_ms
        when = asset.captured_at.timestamp() if asset.captured_at else 0.0
        if f.order == "length":
            return (-length, asset.filename, window.idx)
        if f.order == "time":
            return (when, asset.filename, window.start_ms)
        smooth = -round(smooth_at(window, f.at_speed), 2)
        if f.order == "score":
            seen = look_of(window, asset)
            scored = seen.score if seen is not None else None
            return (scored is None, -(scored or 0), smooth, -length, asset.filename, window.idx)
        return (smooth, -length, asset.filename, window.idx)

    matched.sort(key=key)
    return ShotScan(
        shots=matched,
        scanned=len(rows),
        looks=looks,
        any_window=any_window,
        any_scored=any_scored,
        dropped=dropped,
        cut_short=read > 0 and read >= limit,
        black=on_black,
    )


async def select_shots(
    db: AsyncSession, f: ShotFilter, *, scan_limit: int | None = None
) -> list[Shot]:
    """The shots `find_shots` would list for `f`, all of them, in its order.
    The caller slices."""
    return (await scan_shots(db, f, scan_limit=scan_limit)).shots


# --- why a search listed nothing -----------------------------------------------
#
# An empty answer used to end "shot analysis needs a proxy (... backfill)"
# whatever had emptied it: a capture window an hour out, a move the folder
# does not have, a misspelt folder. The folder had 121 analysed shots and
# the advice sent the reader to re-run an analysis that had already run
# (2026-12-10). Now the count is followed down the filters in the order
# they are applied, and the first one to leave nothing is named, with how
# many shots reached it and what those shots do offer. That advice is kept
# for the one case it is true of: nothing in scope has been analysed.
#
# All of it is asked only once a search has come back empty. A search that
# finds something pays nothing for it.

# How many of a thing ("static 80, pan 30, ...") a sentence lists.
PRESENT_MOST = 6


@dataclass(frozen=True)
class Emptied:
    """Why a search listed nothing."""

    # The filter's name as `find_shots` takes it ("sky" for overcast or
    # direct), or what was wrong before any filter: "no_video" (nothing
    # here to analyse), "offline" (it is there, but not reachable now),
    # "not_analysed".
    by: str
    # One line for whoever asked: how many shots reached that filter, and
    # what they offer instead or what to do next.
    said: str


def _count(number: int, word: str) -> str:
    return f"{number:,} {word}" if number == 1 else f"{number:,} {word}s"


def _tally(values: Sequence[str]) -> str:
    """How often each value occurs, the most frequent first: "static 80,
    pan 30, push-in 11"."""
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    listed = ", ".join(f"{value} {count}" for value, count in ranked[:PRESENT_MOST])
    more = len(ranked) - PRESENT_MOST
    return listed + (f", +{more} more" if more > 0 else "")


def _left_none(what: str, reached: int, earlier: Sequence[str], sample: bool = False) -> str:
    """The sentence that names a filter: `moves=orbit left 0 of the 37 shots
    that passed captured_after.` `sample` when the search stopped reading
    at its limit, so the count is of what was read and not of all there is."""
    passed = f" that passed {', '.join(earlier)}" if earlier else ""
    if sample:
        return f"{what} left 0 of the first {_count(reached, 'analysed shot')} read{passed}."
    if not earlier:
        return f"{what} left 0 of {_count(reached, 'analysed shot')} in scope."
    return f"{what} left 0 of the {_count(reached, 'shot')}{passed}."


def _span(first: datetime, last: datetime, zone: str | None) -> str:
    """A stretch of time in a zone: "2026-12-10 09:00:10 to 16:30:00
    America/New_York". To the second, because a bound copied from a time
    rounded to the minute would miss the very shot it was copied from."""
    here = ZoneInfo(zone) if zone else UTC
    start, end = first.astimezone(here), last.astimezone(here)
    until = f"{end:%H:%M:%S}" if start.date() == end.date() else f"{end:%Y-%m-%d %H:%M:%S}"
    return f"{start:%Y-%m-%d %H:%M:%S} to {until} {zone or 'UTC'}"


def _windows(*columns: Any) -> Any:
    return select(*columns).select_from(ShotWindow).join(Asset, Asset.id == ShotWindow.asset_id)


async def _captured(db: AsyncSession, where: Sequence[Any]) -> str:
    """When the shots under `where` were captured, in each library's own
    zone: what a capture window has to overlap to find any of them."""
    libraries = {library.id: library for library in (await db.execute(select(Library))).scalars()}
    rows = (
        await db.execute(
            _windows(
                Asset.library_id,
                func.min(Asset.captured_at),
                func.max(Asset.captured_at),
                func.count(),
                func.count(Asset.captured_at),
            )
            .where(*where)
            .group_by(Asset.library_id)
        )
    ).all()
    spans: list[tuple[str, str]] = []
    untimed = 0
    for library_id, first, last, shots, timed in rows:
        untimed += int(shots) - int(timed)
        earliest, latest = _aware(first), _aware(last)
        if earliest is None or latest is None:
            continue
        library = libraries.get(uuid.UUID(str(library_id)))
        zone = library_zone(library) if library is not None else None
        spans.append((library.name if library is not None else "", _span(earliest, latest, zone)))
    if not spans:
        return "None of them has a capture time, so no capture window finds them."
    spans.sort()
    if len(spans) == 1:
        said = f"They were captured {spans[0][1]}."
    else:
        said = "They were captured " + "; ".join(f"{name}: {span}" for name, span in spans) + "."
    if untimed:
        said += (
            f" {_count(untimed, 'shot')} here {'has' if untimed == 1 else 'have'} no capture time."
        )
    return said


async def _present(db: AsyncSession, column: Any, where: Sequence[Any]) -> str:
    """The values of `column` among the shots under `where`, with counts."""
    rows = (await db.execute(_windows(column, func.count()).where(*where).group_by(column))).all()
    values: list[str] = []
    for value, count in rows:
        values.extend([str(value) if value else "unknown"] * int(count))
    return _tally(values)


def _place(f: ShotFilter, library: Library | None) -> str:
    """Where a search looked, as the end of a sentence: ` in GELCO with
    "lehigh" in its path`. "" for everywhere."""
    parts = []
    if f.asset_ids:
        parts.append(f" among the {_count(len(f.asset_ids), 'clip')} named")
    if library is not None:
        parts.append(f" in {library.name}")
    if f.folder_prefix:
        parts.append(f' under "{f.folder_prefix}"')
    if f.folder and f.folder.strip():
        parts.append(f' with "{f.folder.strip()}" in its path')
    return "".join(parts)


async def _nothing_analysed(db: AsyncSession, f: ShotFilter, scope: Sequence[Any]) -> Emptied:
    """No shot window in scope at all: is the footage waiting to be
    analysed, away, or not there?"""
    clips = int(await db.scalar(select(func.count(Asset.id)).where(_ONLINE, *scope)) or 0)
    if clips:
        return Emptied(
            "not_analysed",
            f"No analysed shots match: none of the {_count(clips, 'video clip')} in scope has "
            "been analysed. Shot analysis needs a proxy (python -m framefound.ops.shots "
            "backfill); processing_status shows what is still waiting.",
        )
    library = await db.get(Library, f.library_id) if f.library_id is not None else None
    place = _place(f, library)
    away = int(await db.scalar(select(func.count(Asset.id)).where(~_ONLINE, *scope)) or 0)
    if away:
        return Emptied(
            "offline",
            f"No shots: the {_count(away, 'video clip')}{place} "
            f"{'is' if away == 1 else 'are'} offline (missing, or the share is away), and only "
            "footage that is online is listed. It comes back once the share is mounted and "
            "the library scanned.",
        )
    if f.folder and f.folder.strip():
        advice = (
            " Check the spelling: `folder` matches those letters anywhere in a clip's path, "
            "in any case."
        )
    elif place:
        advice = " overview lists the libraries."
    else:
        advice = ""
    return Emptied("no_video", f"No video is catalogued{place}.{advice}")


def _asked(f: ShotFilter, name: str) -> str:
    """A filter as the caller gave it, to open the sentence about it."""
    if name in ("captured_after", "captured_before"):
        late = name == "captured_before"
        text = ""
        if f.capture is not None:
            text = f.capture.before_text if late else f.capture.after_text
        moment = f.captured_before if late else f.captured_after
        return f"{name} {text or (moment.isoformat() if moment is not None else '')}"
    if name == "moves":
        return "moves=" + ",".join(f.moves)
    if name == "energy":
        return "energy=" + ",".join(f.energy)
    if name == "light":
        return "light=" + ",".join(f.light)
    if name == "sky":
        return "light=" + ",".join(f.skies)
    if name == "subjects":
        return "subjects=" + ",".join(f.subjects)
    if name == "min_smooth":
        return f"min_smooth {f.min_smooth:g} at {f.at_speed}%"
    if name == "min_length_s":
        return f"min_length_s {f.min_length_s:g} at {f.at_speed}%"
    if name == "min_score":
        return f"min_score {f.min_score}"
    if name == "real_frames_only":
        return f"real_frames_only at {f.at_speed}%"
    return name


def _offered(f: ShotFilter, dropped: Dropped) -> str:
    """What the shots that reached a filter do have, so the next question
    can be one they answer."""
    windows = [window for window, _asset in dropped.reached]
    if dropped.by == "min_smooth":
        best = max(smooth_at(window, f.at_speed) for window in windows)
        return f"The smoothest of them is {score(best)} at {f.at_speed}%."
    if dropped.by == "min_length_s":
        longest = max(window.end_ms - window.start_ms for window in windows) / 1000
        return f"The longest of them fills {longest / (f.at_speed / 100):.1f}s at {f.at_speed}%."
    if dropped.by == "sky":
        skies = [str((window.look or {}).get("sky") or "not measured") for window in windows]
        return f"Sky among them: {_tally(skies)}."
    if dropped.by == "subjects":
        seen = [name for window in windows for name in (window.subjects or {})]
        if not seen:
            return "None of them has subjects yet (the descriptor pass has not reached them)."
        return f"Subjects among them: {_tally(seen)}."
    if dropped.by == "real_frames_only":
        rates = sorted({window.source_fps for window in windows if window.source_fps})
        sources = ", ".join(f"{rate:g}" for rate in rates[:PRESENT_MOST])
        return (
            f"None of them has real frames for a {f.sequence_fps:g} timeline at that speed"
            + (f" (sources: {sources} fps)" if sources else "")
            + ". Without it they are listed and flagged dup."
        )
    if dropped.by == "exclude_used":
        return "Every one was used in an earlier cut. Without it they are listed and flagged used."
    if dropped.by == "min_score":
        return "Lower min_score, or ask without it for the measured shots."
    return ""


async def why_empty(db: AsyncSession, f: ShotFilter, scan: ShotScan) -> Emptied:
    """Why `scan`, the search for `f`, listed nothing: the first filter, in
    the order they are applied, that left no shot.

    Call it only for an empty search: it asks the database a few more
    questions, and a search that found something needs none of them."""
    sql = _database_filters(f)
    names = [name for name, _conditions in sql]
    if scan.dropped is not None:
        earlier = [*names, *(["min_score"] if f.min_score else []), *scan.dropped.passed]
        # A row can only fail min_score here if the database let it through,
        # and it applies the same bound: so the name is not said twice.
        earlier = [name for name in dict.fromkeys(earlier) if name != scan.dropped.by]
        lead = _left_none(
            _asked(f, scan.dropped.by), len(scan.dropped.reached), earlier, scan.cut_short
        )
        return Emptied(scan.dropped.by, f"{lead} {_offered(f, scan.dropped)}")
    if f.min_score and scan.any_window:
        # Everything before min_score left something (`scan_shots` looked).
        if scan.any_scored:
            said = (
                f"No shot here was scored {f.min_score} or more by a local model. "
                "Lower min_score, or ask without it for the measured shots."
            )
        else:
            said = (
                "No shot here has a local model's score yet, so min_score left out every one. "
                "Ask without min_score for the measured shots."
            )
        return Emptied("min_score", said)

    scope = _scope(f)
    # One pass over the scope: how many shots it holds, then how many are
    # left after each of the database's filters, each added to the last.
    held: list[Any] = []
    counted: list[Any] = [func.count()]
    for _name, conditions in sql:
        held = [*held, *conditions]
        counted.append(func.coalesce(func.sum(case((and_(*held), 1), else_=0)), 0))
    counts = [int(n) for n in (await db.execute(_windows(*counted).where(_ONLINE, *scope))).one()]
    if not counts[0]:
        return await _nothing_analysed(db, f, scope)
    for at, (name, _conditions) in enumerate(sql):
        if counts[at + 1]:
            continue
        reached = counts[at]
        before = [_ONLINE, *scope, *(c for _n, conditions in sql[:at] for c in conditions)]
        lead = _left_none(_asked(f, name), reached, names[:at])
        if name in ("captured_after", "captured_before"):
            offered = await _captured(db, before)
            no_room = f.capture.no_room() if f.capture is not None else ""
            if no_room:
                offered += f" {no_room}"
            elif f.capture is not None and f.capture.backwards():
                offered += " captured_after is later than captured_before."
            # The newest clips are the last to be analysed, so on the day
            # of a shoot a window can hold footage and no shots. Without
            # this the sentence above reads as "nothing was filmed then".
            window = [c for n, conditions in sql if n.startswith("captured_") for c in conditions]
            waiting = int(
                await db.scalar(
                    select(func.count(Asset.id)).where(
                        _ONLINE,
                        *scope,
                        *window,
                        ~select(ShotWindow.id).where(ShotWindow.asset_id == Asset.id).exists(),
                    )
                )
                or 0
            )
            if waiting:
                offered += (
                    f" {_count(waiting, 'clip')} inside that window "
                    f"{'is' if waiting == 1 else 'are'} online but not analysed into shots "
                    "yet; processing_status shows what is still waiting."
                )
        else:
            column = {"moves": ShotWindow.move, "energy": ShotWindow.energy}.get(
                name, ShotWindow.light
            )
            label = {"moves": "Moves", "energy": "Energy"}.get(name, "Light")
            offered = f"{label} among them: {await _present(db, column, before)}."
        return Emptied(name, f"{lead} {offered}")
    # The filters leave something now: the catalogue changed between the
    # search and this count (an analysis finishing, a scan).
    return Emptied("", "No shots matched a moment ago, and some do now: ask again.")
