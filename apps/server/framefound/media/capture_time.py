"""When a file was shot, in UTC: which of a file's times to believe, and in
which zone (ADR-0025).

A camera's clock shows the time on the wall where it was set. Some files say
which zone that was; most do not, and a Canon writes its wall clock into a
field the container defines as UTC. Stored as written, a clip shot at 9:20
in the morning in Pennsylvania read 09:20 UTC, which is 4:20 in the night
there: the sun came out 31 degrees below the horizon, the clip sorted five
hours ahead of the drone that flew over it, and date filters lost it.

The probe reports what the file says (processing/probe.py). `place` turns
that into a moment, in this order:

1. The file states its own offset: that offset. Rule `offset:-05:00`.
2. The time comes from a field the container defines as UTC, and the camera
   is known to write real UTC there (DJI, Apple), or no camera is named at
   all (a file written by software): as it stands. Rule `utc`.
3. Otherwise the digits are a wall clock. In the zone set for the file's
   folder, or the nearest folder above it that has one (`folder:<zone>`),
   else in the library's zone (`zone:<zone>`), daylight saving included.
4. No zone is set anywhere: as UTC, exactly as before any of this existed,
   so no wall clock is shifted in a library until its zone is set. Rule
   `no-zone`. (Which of a file's tags is read is the probe's choice, and
   for a file with both a container time and a CreateDate with no offset
   that choice changed too: ADR-0025, "Which tag is read".)

A camera rule set on the library is the owner's word about that camera and
comes before all of it: `wall-clock` places its digits by the zone whatever
the file claims (a camera whose own time-zone setting is wrong), and `utc`
takes the file at its word.

The digits and the rule are kept on the asset, so a changed zone can be
applied again without reading the file (ops/fix_capture_times.py).
"""

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog

from framefound.db.models import Asset, Library
from framefound.scanner.paths import relative_folder

log = structlog.get_logger()

WALL_CLOCK = "wall-clock"
AS_UTC = "utc"
NO_ZONE = "no-zone"
CAMERA_RULES = (WALL_CLOCK, AS_UTC)

# What each maker writes into a field its container defines as UTC
# (QuickTime's creation time), by the start of "make model". A library's own
# `cameras` rules come first. A camera that is in neither is read as a wall
# clock: that is what a camera with no notion of zones can write, and the
# report of `ops fix_capture_times` names every such camera so it can be
# checked.
BUILT_IN_CAMERAS = {
    # The EOS R8's clips of 2026-12-10 read five hours early, to the second.
    "canon": WALL_CLOCK,
    # The drone clips of the same day were right as stored.
    "dji": AS_UTC,
    # Apple documents the QuickTime creation time as UTC, and an iPhone's
    # files state their offset besides, so this is rarely what places them.
    "apple": AS_UTC,
}


@dataclass(frozen=True)
class Reading:
    """What a file says about when it was shot, before any zone is applied."""

    wall: datetime  # the digits of its clock; no zone
    offset_min: int | None = None  # minutes east of UTC, when the file states one
    claims_utc: bool = False  # read from a field the container defines as UTC
    field: str = ""  # the tag it came from, for reports


@dataclass(frozen=True)
class Placed:
    """A reading as a moment: when, the rule that put it there, and why."""

    when: datetime  # UTC
    rule: str
    why: str


def fold(name: str) -> str:
    """`name` as it is compared: accents in one form, and no case.

    The same folder can be stored two ways, 'é' as one character or as 'e'
    followed by an accent (macOS and some NAS shares hand names back that
    way), and a rule typed in a form is the first. Compared as stored, the
    rule did not match its own folder. The scanner folds names the same way
    (scanner/scan.py)."""
    return unicodedata.normalize("NFC", name).casefold()


def check_zone(name: str) -> str:
    """`name` as an IANA zone name this machine knows, or "" for none.
    Raises ValueError naming the zone when it is not one."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, OSError) as err:
        raise ValueError(
            f"{cleaned!r} is not a time zone name; use one like America/New_York"
        ) from err
    return cleaned


def check_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """A library's `capture_time_rules`, checked and tidied:

        {"cameras": {"Canon EOS R8": "wall-clock" | "utc"},
         "folders": {"Trips/Scotland 2027": "Europe/London"}}

    Either part may be left out. Raises ValueError saying what is wrong,
    because a rule that silently matches nothing leaves every time where it
    was and looks like a rule that worked."""
    if not isinstance(rules, dict):
        raise ValueError("Capture-time rules are an object with 'cameras' and 'folders'")
    unknown = sorted(str(key) for key in rules if key not in ("cameras", "folders"))
    if unknown:
        raise ValueError(
            "Capture-time rules hold 'cameras' and 'folders' only, not "
            + ", ".join(repr(key) for key in unknown)
        )

    cameras: dict[str, str] = {}
    for name, rule in _section(rules, "cameras").items():
        camera = " ".join(str(name).split())
        if not camera:
            raise ValueError(
                "A camera rule needs the camera's make and model, for example 'Canon EOS R8'"
            )
        if any(fold(camera) == fold(seen) for seen in cameras):
            raise ValueError(f"The camera {camera!r} is listed twice")
        if not isinstance(rule, str) or rule.strip().lower() not in CAMERA_RULES:
            raise ValueError(
                f"The rule for {camera!r} must be 'wall-clock' (its clock shows local time) "
                f"or 'utc' (its files are right as they stand), not {rule!r}"
            )
        cameras[camera] = rule.strip().lower()

    folders: dict[str, str] = {}
    for name, zone in _section(rules, "folders").items():
        folder = relative_folder(str(name), "A folder with its own time zone")
        if any(fold(folder) == fold(seen) for seen in folders):
            raise ValueError(f"The folder {folder!r} is listed twice")
        if not isinstance(zone, str) or not zone.strip():
            raise ValueError(f"The folder {folder!r} needs a time zone name, like America/New_York")
        folders[folder] = check_zone(zone)

    tidy: dict[str, Any] = {}
    if cameras:
        tidy["cameras"] = cameras
    if folders:
        tidy["folders"] = folders
    return tidy


def _section(rules: dict[str, Any], name: str) -> dict[Any, Any]:
    section = rules.get(name)
    if section is None:
        return {}
    if not isinstance(section, dict):
        example = (
            '{"Canon EOS R8": "wall-clock"}'
            if name == "cameras"
            else '{"Trips/Scotland 2027": "Europe/London"}'
        )
        raise ValueError(f"'{name}' must be an object like {example}")
    return section


def camera_name(make: str | None, model: str | None) -> str:
    """One name for a camera: "Canon EOS R8", "DJI FC8482". Canon repeats
    the maker in the model; it is said once."""
    maker = " ".join((make or "").split())
    kind = " ".join((model or "").split())
    if maker and kind and not kind.casefold().startswith(maker.casefold()):
        return f"{maker} {kind}"
    return kind or maker


def _matching(camera: str, table: dict[str, str]) -> tuple[str, str] | None:
    """The entry of `table` that names `camera`: the whole name or its first
    words ("Canon" covers every Canon), whatever the case. The longest wins,
    so one model can differ from its maker's rule."""
    name = fold(camera)
    best: tuple[str, str] | None = None
    for key, rule in table.items():
        want = fold(" ".join(str(key).split()))
        if not want or not (name == want or name.startswith(want + " ")):
            continue
        if best is None or len(want) > len(" ".join(best[0].split())):
            best = (str(key), rule)
    return best


def _usable(zone: object) -> str | None:
    """`zone` when this machine can load it. A zone that cannot be loaded
    (a typo that got past the form, a machine without the zone files) must
    not stop a file being catalogued: it is treated as not set, and said."""
    if not isinstance(zone, str) or not zone.strip():
        return None
    try:
        ZoneInfo(zone.strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        log.warning("capture_time.unknown_zone", zone=zone)
        return None
    return zone.strip()


def zone_for(folder: str, time_zone: str | None, rules: dict[str, Any]) -> tuple[str, str] | None:
    """The zone a wall clock in `folder` is read in, and where it was set:
    ("Europe/London", "folder") for the deepest folder rule at or above
    `folder`, else (the library's zone, "zone"), else None."""
    here = [fold(part) for part in PurePosixPath(folder).parts if part not in ("", ".")]
    best: tuple[int, str] | None = None
    section = rules.get("folders") if isinstance(rules, dict) else None
    for name, zone in (section or {}).items():
        want = [fold(part) for part in PurePosixPath(str(name)).parts]
        if not want or here[: len(want)] != want:
            continue
        usable = _usable(zone)
        if usable is not None and (best is None or len(want) > best[0]):
            best = (len(want), usable)
    if best is not None:
        return best[1], "folder"
    library_zone = _usable(time_zone)
    return (library_zone, "zone") if library_zone is not None else None


def in_zone(wall: datetime, zone: str) -> datetime:
    """The moment a clock set to `zone` showed `wall`, in UTC.

    Two hours a year need a decision. When the clocks go back, an hour
    happens twice: the first pass is taken (daylight time), since nothing in
    the digits says which it was. When they go forward, an hour never
    happens: a clock that shows it had not been put forward yet, so it is
    read as the standard time it was still keeping. Both are what `fold=0`
    means."""
    return wall.replace(tzinfo=ZoneInfo(zone), fold=0).astimezone(UTC)


def offset_text(minutes: int) -> str:
    """-300 as "-05:00"."""
    sign = "-" if minutes < 0 else "+"
    hours, rest = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{rest:02d}"


def place(
    reading: Reading,
    *,
    camera: str = "",
    folder: str = "",
    time_zone: str | None = None,
    rules: dict[str, Any] | None = None,
) -> Placed:
    """`reading` as a moment in UTC, by the rules at the top of this file.

    `camera` is `camera_name(make, model)`; `folder` is the file's folder
    inside its library; `time_zone` and `rules` are the library's."""
    rules = rules if isinstance(rules, dict) else {}
    section = rules.get("cameras")
    said = _matching(camera, section if isinstance(section, dict) else {}) if camera else None
    zone = zone_for(folder, time_zone, rules)
    as_utc = reading.wall.replace(tzinfo=UTC)

    def by_zone(found: tuple[str, str], reason: str) -> Placed:
        name, kind = found
        where = "the zone set for its folder" if kind == "folder" else "the library's zone"
        return Placed(in_zone(reading.wall, name), f"{kind}:{name}", f"{reason}; {where}")

    if said is not None and said[1] == WALL_CLOCK and zone is not None:
        return by_zone(zone, f"the library's rule for {said[0]} says its clock shows local time")
    if reading.offset_min is not None:
        return Placed(
            as_utc - timedelta(minutes=reading.offset_min),
            f"offset:{offset_text(reading.offset_min)}",
            "the file states its own offset",
        )
    if said is not None and said[1] == AS_UTC:
        return Placed(as_utc, AS_UTC, f"the library's rule for {said[0]} says its times are UTC")
    reason = "a time with no offset is a wall clock"
    if reading.claims_utc and said is None:
        known = _matching(camera, BUILT_IN_CAMERAS) if camera else None
        if not camera:
            return Placed(
                as_utc, AS_UTC, "no camera is named, so the container's UTC is taken at its word"
            )
        if known is not None and known[1] == AS_UTC:
            maker = camera.split()[0]
            return Placed(as_utc, AS_UTC, f"{maker} writes real UTC where the container says UTC")
        if known is not None:
            reason = f"{camera.split()[0]} writes its wall clock where the container says UTC"
        else:
            reason = "not known to write real UTC where the container says UTC, so a wall clock"
    if zone is not None:
        return by_zone(zone, reason)
    return Placed(as_utc, NO_ZONE, "no time zone is set, so the digits stand as UTC, as before")


def reading_from_fields(fields: dict[str, Any]) -> Reading | None:
    """The probe's reading of a file's clock (its `captured_*` keys), or
    None when the file gave no time."""
    wall = fields.get("captured_wall")
    if not isinstance(wall, datetime):
        return None
    offset = fields.get("captured_offset")
    return Reading(
        wall=wall.replace(tzinfo=None),
        offset_min=offset if isinstance(offset, int) and not isinstance(offset, bool) else None,
        claims_utc=bool(fields.get("captured_claims_utc")),
        field=str(fields.get("captured_field") or ""),
    )


def reading_from_row(wall: datetime | None, rule: str | None) -> Reading | None:
    """The reading an asset was placed from, as far as its row remembers:
    the digits, and from the rule the file's offset or that the time was a
    container's UTC. Enough to place it again under a changed zone or a
    changed camera rule without opening the file.

    What the row does not keep is an offset, or a container's claim of
    UTC, that a `wall-clock` rule set aside; to have that back once the
    rule is gone, the file is read again (`ops fix_capture_times --reread`)."""
    if wall is None:
        return None
    offset: int | None = None
    if rule and rule.startswith("offset:") and len(rule) == len("offset:+00:00"):
        sign = -1 if rule[7] == "-" else 1
        if rule[8:10].isdigit() and rule[11:13].isdigit():
            offset = sign * (int(rule[8:10]) * 60 + int(rule[11:13]))
    return Reading(
        wall=wall.replace(tzinfo=None),
        offset_min=offset,
        claims_utc=rule == AS_UTC,
        field="catalogue",
    )


def folder_of(relative_path: str) -> str:
    """The folder a file is in, inside its library ("" at the root)."""
    parent = PurePosixPath(relative_path).parent.as_posix()
    return "" if parent == "." else parent


def apply(asset: Asset, library: Library, fields: dict[str, Any]) -> None:
    """Set `captured_at`, `captured_wall` and `captured_rule` on `asset`
    from what the probe read (`fields`) and the library's capture-time
    settings (`time_zone`, `capture_time_rules`).

    A file that gives no time leaves the asset as it was: a row keeps what
    an earlier reading found."""
    reading = reading_from_fields(fields)
    if reading is None:
        return
    placed = place(
        reading,
        camera=camera_name(asset.camera_make, asset.camera_model),
        folder=folder_of(asset.relative_path or ""),
        time_zone=library.time_zone,
        rules=library.capture_time_rules,
    )
    asset.captured_at = placed.when
    asset.captured_wall = reading.wall
    asset.captured_rule = placed.rule
