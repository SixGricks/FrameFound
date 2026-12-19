"""Courses: named outlines on the map.

Places are found by grouping what was shot within 750 m (media/places.py)
and named from the folder most of the files sit in. That fits a house and
fails a golf course: a course is a mile or two across, so one course
splits into several places, two that share a boundary run together, and
the name is whatever the folder was called that day.

A course is an outline with a name. Everything located inside it is one
place, called by that name, whatever folder it is in and however far
apart the shots were. Everything outside every outline is grouped as
before.

Nothing is written to a photo or clip: the outline is consulted when
places are listed, so adding, changing or removing one cannot damage
anything, and removing it puts the page back as it was.

The outline is a ring of points. "Inside" is the usual even-odd rule on
latitude and longitude as flat coordinates, which is exact enough at the
size of a course and wrong only for an outline that crosses the
antimeridian or a pole, which is refused.
"""

import json
import math
from dataclasses import dataclass
from typing import Any

# Points round a circle made from a centre and a radius.
CIRCLE_POINTS = 32
# An outline needs at least a triangle, and has no use for more than this.
MIN_POINTS, MAX_POINTS = 3, 2000
# A course is not bigger than this across. A slip of a digit is.
MAX_SPAN_KM = 60.0
EARTH_KM_PER_DEGREE = 111.32

Ring = list[tuple[float, float]]  # (lat, lon)


class OutlineError(ValueError):
    """The outline cannot be used; the message says why, for the operator."""


@dataclass(frozen=True)
class Fence:
    """One course, ready to test points against."""

    id: str
    name: str
    ring: Ring
    south: float
    north: float
    west: float
    east: float

    def holds(self, lat: float, lon: float) -> bool:
        if not (self.south <= lat <= self.north and self.west <= lon <= self.east):
            return False
        return inside(self.ring, lat, lon)


def fence(id: str, name: str, ring: Ring) -> Fence:
    lats, lons = [p[0] for p in ring], [p[1] for p in ring]
    return Fence(id, name, ring, min(lats), max(lats), min(lons), max(lons))


def inside(ring: Ring, lat: float, lon: float) -> bool:
    """Even-odd rule: a ray east from the point crosses the outline an odd
    number of times."""
    hit = False
    count = len(ring)
    for i in range(count):
        lat1, lon1 = ring[i]
        lat2, lon2 = ring[(i + 1) % count]
        if (lat1 > lat) != (lat2 > lat):
            crossing = lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1)
            if lon < crossing:
                hit = not hit
    return hit


def circle(lat: float, lon: float, radius_km: float) -> Ring:
    """A ring of points `radius_km` from a centre."""
    if not 0.02 <= radius_km <= MAX_SPAN_KM / 2:
        raise OutlineError("The radius must be between 20 metres and 30 kilometres.")
    north = radius_km / EARTH_KM_PER_DEGREE
    east = north / max(0.01, math.cos(math.radians(lat)))
    ring = [
        (
            round(lat + north * math.sin(2 * math.pi * i / CIRCLE_POINTS), 7),
            round(lon + east * math.cos(2 * math.pi * i / CIRCLE_POINTS), 7),
        )
        for i in range(CIRCLE_POINTS)
    ]
    return checked(ring)


def checked(ring: Ring) -> Ring:
    """The outline, or a reason it cannot be one."""
    if ring and len(ring) > 1 and ring[0] == ring[-1]:
        ring = ring[:-1]  # GeoJSON repeats the first point to close the ring
    if not MIN_POINTS <= len(ring) <= MAX_POINTS:
        raise OutlineError(f"An outline needs between {MIN_POINTS} and {MAX_POINTS} points.")
    for lat, lon in ring:
        if not (-85.0 <= lat <= 85.0 and -180.0 <= lon <= 180.0):
            raise OutlineError(
                "A point is not a latitude and longitude. GeoJSON puts longitude first."
            )
    lats, lons = [p[0] for p in ring], [p[1] for p in ring]
    tall = (max(lats) - min(lats)) * EARTH_KM_PER_DEGREE
    wide = (
        (max(lons) - min(lons))
        * EARTH_KM_PER_DEGREE
        * math.cos(math.radians((max(lats) + min(lats)) / 2))
    )
    if max(tall, wide) > MAX_SPAN_KM:
        raise OutlineError(
            f"That outline is {max(tall, wide):.0f} km across. A course is at most "
            f"{MAX_SPAN_KM:.0f} km; check the points."
        )
    if tall == 0 or wide == 0:
        raise OutlineError("The points are in a line: an outline needs an area.")
    return [(float(lat), float(lon)) for lat, lon in ring]


def from_geojson(text: str) -> Ring:
    """The outer ring of the first polygon in a piece of GeoJSON: a Polygon,
    a Feature holding one, or a FeatureCollection whose first feature does.
    This is what geojson.io and Google Earth's export give."""
    try:
        data: Any = json.loads(text)
    except ValueError as exc:
        raise OutlineError("That is not GeoJSON: it could not be read as JSON.") from exc
    for _ in range(3):
        if not isinstance(data, dict):
            break
        if data.get("type") == "FeatureCollection" and data.get("features"):
            data = data["features"][0]
        elif data.get("type") == "Feature":
            data = data.get("geometry")
        else:
            break
    if not isinstance(data, dict) or data.get("type") not in ("Polygon", "MultiPolygon"):
        raise OutlineError("No polygon was found. Draw the course as one polygon and export that.")
    try:
        rings = data["coordinates"] if data["type"] == "Polygon" else data["coordinates"][0]
        ring = [(float(point[1]), float(point[0])) for point in rings[0]]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise OutlineError("The polygon's points could not be read.") from exc
    return checked(ring)


def centre(ring: Ring) -> tuple[float, float]:
    return (
        sum(p[0] for p in ring) / len(ring),
        sum(p[1] for p in ring) / len(ring),
    )
