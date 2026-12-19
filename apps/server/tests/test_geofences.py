"""Courses: named outlines on the map.

- **Everything inside an outline is one place under its name**, whatever
  folder it is in and however far apart the shots were.
- **Outside every outline, places are grouped as before.**
- **A preview changes nothing**, and saving changes no photo or clip:
  removing the outline puts the page back.
- **A bad outline is refused with the reason.**
"""

import json
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from test_places_api import COLUMBIA, JACOBS, client  # noqa: F401

from framefound.media import geofences
from framefound.media import places as places_lib

SQUARE = [(40.0, -76.0), (40.0, -75.9), (40.1, -75.9), (40.1, -76.0)]
MIDDLE = ((JACOBS[0] + COLUMBIA[0]) / 2, (JACOBS[1] + COLUMBIA[1]) / 2)


def _geojson(ring: list[tuple[float, float]], wrap: str = "Polygon") -> str:
    points = [[lon, lat] for lat, lon in ring] + [[ring[0][1], ring[0][0]]]
    polygon = {"type": "Polygon", "coordinates": [points]}
    if wrap == "Feature":
        return json.dumps({"type": "Feature", "properties": {}, "geometry": polygon})
    if wrap == "FeatureCollection":
        feature = {"type": "Feature", "properties": {}, "geometry": polygon}
        return json.dumps({"type": "FeatureCollection", "features": [feature]})
    return json.dumps(polygon)


# ---------------------------------------------------------------- geometry


def test_a_point_is_inside_or_outside_an_outline() -> None:
    fence = geofences.fence("f", "Square", SQUARE)
    assert fence.holds(40.05, -75.95)
    assert not fence.holds(40.05, -75.85)
    assert not fence.holds(40.2, -75.95)
    # A notch: inside the box around it, outside the outline.
    notched = [(0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.5, 0.5)]
    assert not geofences.inside(notched, 0.5, 0.2)
    assert geofences.inside(notched, 0.5, 0.8)


def test_a_circle_holds_what_is_within_its_radius() -> None:
    ring = geofences.circle(JACOBS[0], JACOBS[1], 1.0)
    assert len(ring) == geofences.CIRCLE_POINTS
    fence = geofences.fence("f", "Jacobs", ring)
    assert fence.holds(*JACOBS)
    assert fence.holds(JACOBS[0] + 0.008, JACOBS[1])  # about 890 m north
    assert not fence.holds(JACOBS[0] + 0.011, JACOBS[1])  # about 1.2 km north
    assert not fence.holds(*COLUMBIA)


@pytest.mark.parametrize("wrap", ["Polygon", "Feature", "FeatureCollection"])
def test_geojson_is_read_with_longitude_first(wrap: str) -> None:
    assert geofences.from_geojson(_geojson(SQUARE, wrap)) == SQUARE


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("not json", "could not be read as JSON"),
        (json.dumps({"type": "Point", "coordinates": [1, 2]}), "No polygon was found"),
        (_geojson([(40.0, -76.0), (40.0, -75.9)]), "needs between 3 and"),
        (_geojson([(40.0, -76.0), (40.0, -70.0), (45.0, -70.0)]), "km across"),
        (_geojson([(40.0, -76.0), (40.0, -75.9), (40.0, -75.8)]), "in a line"),
        (_geojson([(140.0, -76.0), (140.0, -75.9), (140.1, -75.9)]), "longitude first"),
    ],
)
def test_an_outline_that_cannot_be_one_says_why(text: str, says: str) -> None:
    with pytest.raises(geofences.OutlineError, match=says):
        geofences.from_geojson(text)
    with pytest.raises(geofences.OutlineError, match="radius"):
        geofences.circle(40.0, -76.0, 500.0)


def test_what_is_inside_is_one_place_and_the_rest_is_grouped_as_before() -> None:
    def located(name: str, lat: float, lon: float) -> places_lib.LocatedAsset:
        return places_lib.LocatedAsset(
            name, lat, lon, f"shoot/{name}.jpg", datetime(2026, 6, 1, tzinfo=UTC), False
        )

    # Two ends of a course 8 km apart, and a job outside it.
    assets = [
        located("first-tee", 40.01, -75.99),
        located("eighteenth", 40.09, -75.91),
        located("house-a", 41.0, -75.0),
        located("house-b", 41.0001, -75.0001),
    ]
    fence = geofences.fence("f", "North Fork", SQUARE)

    before = places_lib.group(assets, [])
    assert sorted(len(p.members) for p in before) == [1, 1, 2]

    after = places_lib.group(assets, [fence])
    assert [(p.course, len(p.members)) for p in after] == [("North Fork", 2), (None, 2)]
    assert after[0].course_id == "f"


# ------------------------------------------------------------- on the page


async def test_a_course_gathers_two_shoots_under_its_name(client: AsyncClient) -> None:  # noqa: F811
    draft = {"name": "North Fork", "lat": MIDDLE[0], "lon": MIDDLE[1], "radius_km": 6}

    preview = await client.post("/api/v1/places/courses/preview", json=draft)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {"asset_count": 4, "in_another_course": 0, "points": 32}
    # A preview changes nothing.
    assert len((await client.get("/api/v1/places")).json()) == 2
    assert (await client.get("/api/v1/places/courses")).json() == []

    saved = await client.post("/api/v1/places/courses", json=draft)
    assert saved.status_code == 201, saved.text
    assert saved.json()["asset_count"] == 4

    (place,) = (await client.get("/api/v1/places")).json()
    assert (place["name"], place["named_from"], place["asset_count"]) == ("North Fork", "course", 4)
    assert place["course_id"] == saved.json()["id"]
    # The same name twice is refused.
    assert (await client.post("/api/v1/places/courses", json=draft)).status_code == 409

    # Removing it puts the page back as it was.
    gone = await client.delete(f"/api/v1/places/courses/{saved.json()['id']}")
    assert gone.status_code == 204
    names = sorted(place["name"] for place in (await client.get("/api/v1/places")).json())
    assert names == ["Columbia Ave", "Feb 4 - 513 Jacobs Rd"]


async def test_outside_the_outline_is_named_from_its_folder_as_before(
    client: AsyncClient,  # noqa: F811
) -> None:
    square = [
        (JACOBS[0] - 0.002, JACOBS[1] - 0.002),
        (JACOBS[0] - 0.002, JACOBS[1] + 0.002),
        (JACOBS[0] + 0.002, JACOBS[1] + 0.002),
        (JACOBS[0] + 0.002, JACOBS[1] - 0.002),
    ]
    saved = await client.post(
        "/api/v1/places/courses", json={"name": "LedgeRock", "geojson": _geojson(square, "Feature")}
    )
    assert saved.status_code == 201, saved.text
    assert (saved.json()["points"], saved.json()["asset_count"]) == (4, 3)

    places = {place["name"]: place for place in (await client.get("/api/v1/places")).json()}
    assert places["LedgeRock"]["named_from"] == "course"
    assert places["Columbia Ave"]["named_from"] == "folder"
    assert places["Columbia Ave"]["course_id"] is None

    # A second outline over the same ground says what the first already holds.
    over = await client.post(
        "/api/v1/places/courses/preview",
        json={"name": "Other", "lat": JACOBS[0], "lon": JACOBS[1], "radius_km": 1},
    )
    assert over.json()["asset_count"] == 3 and over.json()["in_another_course"] == 3


async def test_a_bad_outline_is_refused_with_the_reason(client: AsyncClient) -> None:  # noqa: F811
    nothing = await client.post("/api/v1/places/courses", json={"name": "Nowhere"})
    assert nothing.status_code == 400 and "centre and a radius" in nothing.text
    bad = await client.post(
        "/api/v1/places/courses", json={"name": "Nowhere", "geojson": "{not json"}
    )
    assert bad.status_code == 400 and "could not be read" in bad.text
    assert (await client.get("/api/v1/places/courses")).json() == []
