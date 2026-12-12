"""Put a library's capture times in the right zone, and the light of the
shots that hang on them.

    python -m framefound.ops.fix_capture_times --library GELCO \\
        --zone America/New_York                      # report; nothing changes
    python -m framefound.ops.fix_capture_times --library GELCO \\
        --zone America/New_York --camera Canon --apply

On a Mac install the same tool runs as `framefound ops fix_capture_times …`.

A camera's clock shows local time, and until 2026-12 a time with no offset
was stored as if it were UTC (ADR-0025). A Canon clip shot at 9:20 in the
morning in Pennsylvania read 09:20 UTC: five hours early, the sun 31
degrees under the horizon, light "night". New files are placed by the rules
in media/capture_time.py as they arrive. This goes back over what is
already catalogued.

For each file it takes the reading kept on the row (the digits of the
camera's clock and the rule that placed them) or, for a row from before
readings were kept, opens the file and reads its time tags again. Originals
are only ever read. It then places the reading by the library's zone and
rules and reports, camera by camera, what each camera's files say, the rule
they get and why, how that checks against anything else the file offers (a
GPS time, its own offset, the container's time), and every capture time
that would move.

`--apply` stores the corrected time, the reading and the rule, and works
out the sun's elevation and the light class again for the shots of each
clip that moved (no clip is decoded again). Before it stores anything it
writes every file whose time moves, with the time it had and the time it
gets, to a new CSV file under `capture_times` in the data directory; the
"Stored:" line and the audit row name that file. It writes one audit row.
A second run finds nothing left to do.

The zone is the library's `time_zone` setting. A library that has none yet
is given one with `--zone`: the report uses it, and `--apply` stores it on
the library, so files that arrive later are placed the same way. A library
that already has a zone is not given another one here; a folder shot
somewhere else gets a folder rule in the library's capture-time rules.
With no zone at all, a file that states its own offset can move. So can a
file read from a different tag than before: where a file holds both a
container time and a CreateDate with no offset (an export with an XMP
date), the container's time is now the one read, as UTC, and it used to be
the other (ADR-0025).

Left alone, and counted: files that cannot be reached (the share is not
mounted, the file has gone, the folder may not be entered), files that hold
no time, rows with no capture time on record (`--reread` opens them), and
paired proxies.

`--folder`, `--camera` and `--limit` narrow a run. `--folder` is a folder's
path inside the library; capitals do not matter. `--all` lists every file
and shot that changes rather than the first few of each camera. `--reread`
opens every file again even where a reading is kept, and the files of rows
that have no capture time: it is the way to give such a row a time (the
web app's reprocess button reads a file's metadata again only for a file
marked damaged). `--relight` works out the sun for every clip looked at,
moved or not: a clip whose file changed on disk has its time put right by
the scanner and keeps its old light until this is run.
"""

import argparse
import asyncio
import csv
import re
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Library, ShotWindow, catalogued
from framefound.media import capture_time
from framefound.media.capture_time import Placed, Reading
from framefound.processing.probe import read_capture
from framefound.processing.shots import relit_windows
from framefound.scanner.paths import PathValidationError, relative_folder, safe_join
from framefound.storage.reachability import unreachable_reason
from framefound.storage.worker_roots import UnmappedRoot, local_root

SAMPLE = 5
# Files opened at once. Each is a short ExifTool run reading a header over
# the share; a handful keeps a long run moving without getting in the way
# of someone editing from the same share.
READ_AT_ONCE = 4
CHUNK = 64
PROGRESS_EVERY = 500
# Two clocks agree when they are within this: a GPS fix can be a few
# minutes old, and no zone differs from another by less than a quarter hour.
AGREE_S = 7.5 * 60
NO_CAMERA = "(no camera named)"
NOTE = " " * 12  # under a camera's rules, in the report


@dataclass
class Item:
    """One file, placed."""

    asset: Asset
    camera: str
    reading: Reading
    placed: Placed
    old: datetime | None
    from_file: bool
    container: datetime | None = None  # the container's own time, digits only
    gps: datetime | None = None  # the GPS receiver's time, UTC

    @property
    def moved(self) -> bool:
        return self.old != self.placed.when

    @property
    def to_store(self) -> bool:
        return (
            self.moved
            or self.asset.captured_wall != self.reading.wall
            or self.asset.captured_rule != self.placed.rule
        )


@dataclass
class CameraLine:
    """What one camera's files of one kind say, and how they were placed."""

    files: int = 0
    from_file: int = 0
    rules: Counter[str] = field(default_factory=Counter)
    why: dict[str, str] = field(default_factory=dict)
    gps_agrees: int = 0
    gps_off: Counter[str] = field(default_factory=Counter)
    offset_agrees: int = 0
    offset_differs: Counter[str] = field(default_factory=Counter)
    container_utc: int = 0
    container_wall: int = 0
    container_other: int = 0


@dataclass
class LightChange:
    """One shot whose light class reads differently at the corrected time."""

    path: str
    start_ms: int
    end_ms: int
    old: str
    new: str


@dataclass
class Plan:
    library: Library
    zone: str | None = None
    zone_note: str = ""
    set_zone: bool = False
    other_zone: str = ""  # a --zone that differs from the library's own
    folder_empty: str = ""  # a --folder that no catalogued file is in
    items: list[Item] = field(default_factory=list)
    cameras: dict[tuple[str, str], CameraLine] = field(default_factory=dict)
    relit: list[tuple[ShotWindow, float | None, str | None]] = field(default_factory=list)
    relit_clips: int = 0
    light_changed: list[LightChange] = field(default_factory=list)
    unreachable: int = 0
    unreachable_why: str = ""
    no_time: int = 0
    untimed: int = 0
    stopped_at: str = ""
    lent_positions: int = 0

    @property
    def moved(self) -> list[Item]:
        return [item for item in self.items if item.moved]

    @property
    def to_store(self) -> list[Item]:
        return [item for item in self.items if item.to_store]


def _utc(when: datetime | None) -> datetime | None:
    """A stored time as UTC. SQLite hands back the digits with no zone."""
    if when is None:
        return None
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def _moved_by(item: Item) -> str:
    """How far a time moves, as it reads in a report: "+5 h"."""
    if item.old is None:
        return "new"
    seconds = (item.placed.when - item.old).total_seconds()
    if abs(seconds) < 60:
        return "under a minute"
    return f"{round(seconds / 3600, 2):+g} h"


def _hours(seconds: float) -> str:
    return f"{round(seconds / 900) / 4:+g} h"


def _check(line: CameraLine, item: Item, zone: str | None, rules: dict[str, Any]) -> None:
    """Set what else the file offers against where its time was placed."""
    reading = item.reading
    stated = (
        reading.wall.replace(tzinfo=UTC).timestamp() - reading.offset_min * 60
        if reading.offset_min is not None
        else None
    )
    if stated is not None:
        found = capture_time.zone_for(capture_time.folder_of(item.asset.relative_path), zone, rules)
        if found is not None:
            by_zone = capture_time.in_zone(reading.wall, found[0])
            if by_zone.timestamp() == stated:
                line.offset_agrees += 1
            else:
                zone_offset = round((reading.wall.replace(tzinfo=UTC) - by_zone).total_seconds())
                line.offset_differs[
                    f"the file says {capture_time.offset_text(reading.offset_min or 0)}, "
                    f"{found[0]} is {capture_time.offset_text(zone_offset // 60)} then"
                ] += 1
    # The container's time beside a reading that is not that time itself:
    # real UTC if it names the moment the file was placed at, the wall clock
    # again if it repeats the digits.
    moment = stated
    if moment is None and not reading.claims_utc:
        moment = item.placed.when.timestamp()
    if moment is not None and item.container is not None:
        held = item.container.replace(tzinfo=UTC).timestamp()
        if abs(held - moment) < AGREE_S:
            line.container_utc += 1
        elif abs(held - reading.wall.replace(tzinfo=UTC).timestamp()) < AGREE_S:
            line.container_wall += 1
        else:
            line.container_other += 1
    if item.gps is not None:
        apart = (item.placed.when - item.gps).total_seconds()
        if abs(apart) < AGREE_S:
            line.gps_agrees += 1
        else:
            line.gps_off[_hours(apart)] += 1


async def _read(
    root: Path | None, assets: Sequence[Asset], slots: asyncio.Semaphore
) -> list[dict[str, Any] | None]:
    """Each file's own account of its time, or None for one out of reach."""

    async def one(asset: Asset) -> dict[str, Any] | None:
        if root is None or asset.availability != "online":
            return None
        try:
            path = safe_join(root, asset.relative_path)
        except PathValidationError:
            return None
        async with slots:
            try:
                if not await asyncio.to_thread(path.is_file):
                    return None
            except OSError:
                # A folder that may not be entered, a share that stalls:
                # `is_file` raises for anything but "no such file". One file
                # out of reach is counted, and the run goes on.
                return None
            return await asyncio.to_thread(read_capture, path, asset.media_type)

    return list(await asyncio.gather(*(one(asset) for asset in assets)))


async def plan(
    db: AsyncSession,
    *,
    library_name: str,
    zone: str | None = None,
    folder: str | None = None,
    camera: str | None = None,
    limit: int | None = None,
    reread: bool = False,
    relight: bool = False,
) -> Plan:
    library = (
        await db.execute(select(Library).where(Library.name == library_name))
    ).scalar_one_or_none()
    if library is None:
        raise SystemExit(f"No library called {library_name!r}")
    result = Plan(library=library, zone=library.time_zone or None)
    if zone is not None:
        try:
            asked = capture_time.check_zone(zone)
        except ValueError as err:
            raise SystemExit(str(err)) from err
        if asked and not result.zone:
            result.zone, result.set_zone = asked, True
            result.zone_note = "from --zone; the library has none yet"
        elif asked and asked != result.zone:
            result.other_zone = asked
            result.zone_note = f"the library's own setting; --zone {asked} is not used"
    rules = library.capture_time_rules or {}

    query = (
        select(Asset)
        .where(Asset.library_id == library.id, catalogued())
        .order_by(Asset.relative_path)
    )
    assets = list((await db.execute(query)).scalars().all())
    # Files are read from the share next, which can take minutes: no
    # transaction is held open on the catalogue while that happens.
    await db.commit()
    if folder:
        try:
            inside = relative_folder(folder, "--folder")
        except ValueError as err:
            raise SystemExit(str(err)) from err
        # Compared here, not in the query: LIKE minds case on PostgreSQL
        # and not on SQLite, and neither knows that a name can be stored
        # with its accents apart. Folder rules are matched the same way.
        under = capture_time.fold(inside) + "/"
        assets = [a for a in assets if capture_time.fold(a.relative_path).startswith(under)]
        if not assets:
            result.folder_empty = inside
    if camera:
        wanted = camera.casefold()
        assets = [
            a
            for a in assets
            if wanted in capture_time.camera_name(a.camera_make, a.camera_model).casefold()
        ]

    root: Path | None = None
    try:
        root = local_root(library.root_path)
    except UnmappedRoot as err:
        result.unreachable_why = str(err)
    if root is not None:
        known = sum(1 for a in assets if a.availability == "online")
        reason = await asyncio.to_thread(unreachable_reason, root, known)
        if reason is not None:
            root, result.unreachable_why = None, reason

    slots = asyncio.Semaphore(READ_AT_ONCE)
    opened = storing = 0
    for start in range(0, len(assets), CHUNK):
        if result.stopped_at:
            break
        chunk = assets[start : start + CHUNK]
        kept = {a.id for a in chunk if a.captured_wall is not None and not reread}
        # Never given a time, so there is no reading to put right. Opening
        # every graphic and music bed on the share to confirm it would take
        # most of the run. --reread asks for every file to be opened, and
        # is the one way such a row gets a time.
        untimed = (
            set() if reread else {a.id for a in chunk if a.id not in kept and a.captured_at is None}
        )
        to_read = [a for a in chunk if a.id not in kept and a.id not in untimed]
        result.untimed += len(untimed)
        answers = dict(zip((a.id for a in to_read), await _read(root, to_read, slots), strict=True))
        if to_read and (opened + len(to_read)) // PROGRESS_EVERY > opened // PROGRESS_EVERY:
            print(f"  … {opened + len(to_read):,} files read", file=sys.stderr)
        opened += len(to_read)

        for asset in chunk:
            if asset.id in untimed:
                continue
            fields: dict[str, Any] = {}
            if asset.id in kept:
                reading = capture_time.reading_from_row(asset.captured_wall, asset.captured_rule)
            else:
                answer = answers[asset.id]
                if answer is None:
                    result.unreachable += 1
                    continue
                fields = answer
                reading = capture_time.reading_from_fields(fields)
            if reading is None:
                result.no_time += 1
                continue
            named = capture_time.camera_name(
                asset.camera_make, asset.camera_model
            ) or capture_time.camera_name(fields.get("camera_make"), fields.get("camera_model"))
            item = Item(
                asset=asset,
                camera=named,
                reading=reading,
                placed=capture_time.place(
                    reading,
                    camera=named,
                    folder=capture_time.folder_of(asset.relative_path),
                    time_zone=result.zone,
                    rules=rules,
                ),
                old=_utc(asset.captured_at),
                from_file=asset.id not in kept,
                container=fields.get("captured_container"),
                gps=fields.get("captured_gps"),
            )
            if item.to_store:
                if limit is not None and storing >= limit:
                    result.stopped_at = asset.relative_path
                    break
                storing += 1
            result.items.append(item)
            line = result.cameras.setdefault((named or NO_CAMERA, asset.media_type), CameraLine())
            line.files += 1
            line.from_file += item.from_file
            line.rules[item.placed.rule] += 1
            line.why.setdefault(item.placed.rule, item.placed.why)
            if item.from_file:
                _check(line, item, result.zone, rules)

    for item in result.items:
        if item.asset.media_type != "video" or not (item.moved or relight):
            continue
        changed = await relit_windows(db, item.asset, item.placed.when)
        if changed:
            result.relit_clips += 1
            result.relit.extend(changed)
        for window, _elevation, light in changed:
            if (window.light or "none") != (light or "none"):
                result.light_changed.append(
                    LightChange(
                        path=item.asset.relative_path,
                        start_ms=window.start_ms,
                        end_ms=window.end_ms,
                        old=window.light or "none",
                        new=light or "none",
                    )
                )

    result.lent_positions = (
        await db.execute(
            select(func.count())
            .select_from(Asset)
            .where(Asset.library_id == library.id, Asset.gps_source == "inferred")
        )
    ).scalar_one()
    return result


def _stamp(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d %H:%M:%S") if when is not None else "none"


def _clock(ms: int) -> str:
    """A place in a clip: 83000 -> "1:23"."""
    return f"{ms // 60_000}:{ms // 1000 % 60:02d}"


def describe(p: Plan, *, full: bool = False) -> str:
    """The report. `full` lists every file and shot that changes; otherwise
    the first few of each camera, which is what fits on a screen."""
    sample = None if full else SAMPLE
    zone = p.zone or "none set"
    lines = [f"{p.library.name}: time zone {zone}" + (f" ({p.zone_note})" if p.zone_note else "")]
    if p.folder_empty:
        lines.append(
            f"No catalogued file is in the folder {p.folder_empty!r} of {p.library.name}. "
            "Check the spelling: --folder takes the folder's path inside the library, "
            "and capitals do not matter."
        )
    if not p.zone:
        lines.append(
            "  With no zone, a time with no offset stays as it is. "
            "Give one with --zone, for example --zone America/New_York."
        )
    read = sum(1 for item in p.items if item.from_file)
    lines.append(
        f"Looked at {len(p.items):,} file(s): {read:,} opened and read, "
        f"{len(p.items) - read:,} placed from the reading the catalogue keeps."
    )
    left = [
        (p.unreachable, "could not be reached"),
        (p.no_time, "hold no time"),
        (p.untimed, "have no capture time on record (--reread opens them)"),
    ]
    if any(n for n, _ in left):
        lines.append("Left alone: " + ", ".join(f"{n:,} {why}" for n, why in left if n))
    if p.unreachable and p.unreachable_why:
        lines.append(f"  {p.unreachable_why}")
    if p.stopped_at:
        lines.append(f"Stopped at --limit: nothing from {p.stopped_at} on was looked at.")

    if p.cameras:
        lines.append("")
        lines.append("Cameras: what each one's files get, and why")
    for (name, media), line in sorted(p.cameras.items()):
        lines.append(f"  {name}, {media}: {line.files:,} file(s)")
        for rule, n in line.rules.most_common():
            lines.append(f"    {n:>6,}  {rule}  ({line.why[rule]})")
        if not line.from_file:
            lines.append(
                f"{NOTE}not checked against the files: placed from kept readings "
                "(--reread opens them)"
            )
            continue
        stated = line.offset_agrees + sum(line.offset_differs.values())
        if stated:
            lines.append(
                f"{NOTE}its own offset agrees with the zone for "
                f"{line.offset_agrees:,} of {stated:,}"
            )
            for what, n in line.offset_differs.most_common(3):
                lines.append(f"{NOTE}{n:,}: {what}")
            if line.offset_differs and name != NO_CAMERA:
                lines.append(
                    f"{NOTE}If the camera's own time-zone setting is wrong, a camera rule "
                    f'{{"{name}": "wall-clock"}} places it by the zone instead.'
                )
        held = line.container_utc + line.container_wall + line.container_other
        if held:
            lines.append(
                f"{NOTE}the container's time is real UTC in {line.container_utc:,} "
                f"of {held:,}, the wall clock in {line.container_wall:,}"
                + (f", neither in {line.container_other:,}" if line.container_other else "")
            )
        fixes = line.gps_agrees + sum(line.gps_off.values())
        if fixes:
            off = ", ".join(f"{n:,} are {gap} from it" for gap, n in line.gps_off.most_common(3))
            lines.append(
                f"{NOTE}GPS time agrees for {line.gps_agrees:,} of {fixes:,}"
                + (f"; {off}" if off else "")
            )

    moved = p.moved
    lines.append("")
    lines.append(f"Capture times that change: {len(moved):,}")
    by_camera: dict[tuple[str, str], list[Item]] = {}
    for item in moved:
        by_camera.setdefault((item.camera or NO_CAMERA, item.asset.media_type), []).append(item)
    for (name, media), items in sorted(by_camera.items()):
        spread = Counter(_moved_by(item) for item in items)
        lines.append(
            f"  {name}, {media}: {len(items):,} ("
            + ", ".join(f"{n:,} by {gap}" for gap, n in spread.most_common(4))
            + ")"
        )
        for item in items[:sample]:
            lines.append(
                f"    {item.asset.relative_path}: {_stamp(item.old)} -> "
                f"{_stamp(item.placed.when)} UTC ({_moved_by(item)}, {item.placed.rule})"
            )
        if sample is not None and len(items) > sample:
            lines.append(f"    … and {len(items) - sample:,} more (--all lists them)")
    kept_only = len(p.to_store) - len(moved)
    if kept_only:
        lines.append(
            f"Unmoved, with a reading to keep: {kept_only:,} "
            "(the clock's digits and the rule, so a later change of zone needs no file)"
        )
    if p.relit:
        lines.append(
            f"Shots whose sun changes: {len(p.relit):,} in {p.relit_clips:,} clip(s); "
            f"the light class changes for {len(p.light_changed):,}"
        )
        by_change: dict[tuple[str, str], list[LightChange]] = {}
        for change in p.light_changed:
            by_change.setdefault((change.old, change.new), []).append(change)
        for (old, new), shots in sorted(by_change.items(), key=lambda kv: -len(kv[1])):
            lines.append(f"  {len(shots):>6,}  {old} -> {new}")
            for shot in shots[:sample]:
                lines.append(f"{NOTE}{shot.path} {_clock(shot.start_ms)}-{_clock(shot.end_ms)}")
            if sample is not None and len(shots) > sample:
                lines.append(f"{NOTE}… and {len(shots) - sample:,} more")
    return "\n".join(lines)


def also_depends(p: Plan) -> str:
    """What else was worked out from the old times and is not redone here."""
    lines = ["Also built on capture times, and not redone here:"]
    lines.append(
        f"  - Positions lent to files with no GPS ({p.lent_positions:,} in this library) were "
        "matched to neighbours shot within two hours by the old times. To match them again, "
        "clear the lent positions and queue infer_locations (docs/location.md)."
    )
    lines.append("  - A cut already built keeps the light its shots had when it was made.")
    lines.append(
        "  - What a local model wrote about a shot was written with the old light beside it."
    )
    return "\n".join(lines)


def _iso(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ") if when is not None else ""


def write_record(p: Plan, now: datetime | None = None) -> Path:
    """Write every file whose capture time moves, with the time it had and
    the time it gets, to a new CSV file under the data directory, and give
    back its path.

    Storing replaces the old time on the row, and the report lists only
    the first few files of each camera: this file is the one full record of
    what was there before. It is named for the library and the moment, and
    it is always a new file: one that exists is never written over."""
    folder = get_settings().data_dir / "capture_times"
    folder.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", p.library.name).strip("_") or "library"
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    n = 1
    while True:
        path = folder / (f"{name}-{stamp}.csv" if n == 1 else f"{name}-{stamp}-{n}.csv")
        try:
            handle = path.open("x", newline="", encoding="utf-8")
        except FileExistsError:
            n += 1
            continue
        with handle:
            rows = csv.writer(handle)
            rows.writerow(["path", "old_utc", "new_utc", "rule"])
            for item in p.moved:
                rows.writerow(
                    [
                        item.asset.relative_path,
                        _iso(item.old),
                        _iso(item.placed.when),
                        item.placed.rule,
                    ]
                )
        return path


async def store(
    db: AsyncSession, p: Plan, narrowed: dict[str, Any], record: Path | None = None
) -> None:
    if p.set_zone:
        p.library.time_zone = p.zone
    changed = p.to_store
    moved_by_camera = Counter(
        f"{item.camera or NO_CAMERA}, {item.asset.media_type}" for item in changed if item.moved
    )
    for item in changed:
        item.asset.captured_at = item.placed.when
        item.asset.captured_wall = item.reading.wall
        item.asset.captured_rule = item.placed.rule
    for window, elevation, light in p.relit:
        window.sun_elevation = elevation
        window.light = light
    db.add(
        AuditLog(
            event="capture_times.fixed",
            detail={
                "library": p.library.name,
                "zone": p.zone,
                "zone_set": p.set_zone,
                "moved": sum(moved_by_camera.values()),
                "moved_by_camera": dict(moved_by_camera),
                "readings_kept": len(changed),
                "shots_relit": len(p.relit),
                "light_changed": len(p.light_changed),
                # Where the time each moved file had before is written down.
                **({"record": str(record)} if record is not None else {}),
                **narrowed,
            },
        )
    )
    await db.commit()


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m framefound.ops.fix_capture_times")
    parser.add_argument("--library", required=True, help="The library, by name")
    parser.add_argument(
        "--zone",
        help="The zone its cameras' clocks are set to (an IANA name such as "
        "America/New_York), for a library that has none yet; --apply stores it",
    )
    parser.add_argument("--folder", help="Only files under this folder of the library")
    parser.add_argument(
        "--camera", help="Only cameras whose make and model, as catalogued, contain this"
    )
    parser.add_argument("--limit", type=int, help="Stop once this many files need storing")
    parser.add_argument(
        "--all",
        action="store_true",
        dest="full",
        help="List every file and shot that changes, not the first few of each camera",
    )
    parser.add_argument(
        "--reread", action="store_true", help="Open every file again, kept reading or not"
    )
    parser.add_argument(
        "--relight",
        action="store_true",
        help="Work out the sun for every clip looked at, moved or not",
    )
    parser.add_argument("--apply", action="store_true", help="Store it (default: report)")
    args = parser.parse_args(argv)

    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            p = await plan(
                db,
                library_name=args.library,
                zone=args.zone,
                folder=args.folder,
                camera=args.camera,
                limit=args.limit,
                reread=args.reread,
                relight=args.relight,
            )
            print(describe(p, full=args.full))
            waiting = len(p.to_store), len(p.relit)
            if not args.apply:
                print(
                    f"\nDry run: nothing was changed. {waiting[0]:,} file(s) and {waiting[1]:,} "
                    "shot(s) to store; re-run with --apply to store them."
                )
                if p.moved:
                    print("\n" + also_depends(p))
                return 0
            if p.other_zone:
                print(
                    f"\nNot stored: {p.library.name} is set to {p.zone}, and --zone asks for "
                    f"{p.other_zone}. Leave --zone out to use the library's zone. To change the "
                    "library's zone, change it in the library's settings; for one folder shot "
                    "somewhere else, add a folder rule to its capture-time rules."
                )
                return 1
            if not any(waiting) and not p.set_zone:
                print("\nNothing to change.")
                return 0
            moved = len(p.moved)
            record: Path | None = None
            if moved:
                try:
                    record = await asyncio.to_thread(write_record, p)
                except OSError as err:
                    print(
                        "\nNot stored: the list of old and new times could not be written under "
                        f"{get_settings().data_dir / 'capture_times'} "
                        f"({err.strerror or err}). Nothing was changed. Check that the data "
                        "directory is there and can be written to, then run this again."
                    )
                    return 1
            await store(
                db,
                p,
                {
                    key: value
                    for key, value in (
                        ("folder", args.folder),
                        ("camera", args.camera),
                        ("limit", args.limit),
                    )
                    if value is not None
                },
                record,
            )
        print(
            f"\nStored: {moved:,} capture time(s) corrected, {waiting[0]:,} reading(s) kept, "
            f"{waiting[1]:,} shot(s) given their sun again."
        )
        if record is not None:
            print(f"The time each of those files had before, and its new one, are in {record}")
        if p.set_zone:
            print(
                f"{p.library.name}'s time zone is now {p.zone}: "
                "files that arrive from here on are placed by it."
            )
        if moved:
            print("\n" + also_depends(p))
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
