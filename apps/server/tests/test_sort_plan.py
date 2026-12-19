"""The sort planner: a folder for each file waiting in To Sort, from where
files like it already are. It reports; it never moves.

- **A course outline or the same place** is the first evidence, the same
  camera on the same day the fallback.
- **Its own kind:** a drone file follows the drone files, not the photos
  shot beside them.
- **Last year's folder, for this year,** marked new when nothing is in it.
- **Nothing to go on is said,** and a file is never sent to a hot folder.
"""

import uuid as uuidlib
from datetime import UTC, datetime

from httpx import AsyncClient
from test_places_api import client  # noqa: F401

from framefound.media import geofences
from framefound.media.sort_plan import COURSE, DAY, NONE, PLACE, Item, plan

JACOBS = (40.05, -76.30)
FAR = (40.90, -75.10)
HOT = ["To Sort"]


def item(
    path: str,
    at: tuple[float, float] | None = JACOBS,
    year: int = 2026,
    camera: str | None = "FC8482",
    media_type: str = "video",
    day: int = 10,
) -> Item:
    return Item(
        uuidlib.uuid4(),
        path,
        media_type,
        camera,
        at[0] if at else None,
        at[1] if at else None,
        datetime(year, 12, day, 15, 0, tzinfo=UTC),
    )


def one(waiting: Item, placed: list[Item], fences: list[geofences.Fence] | None = None):  # type: ignore[no-untyped-def]
    return plan([waiting], placed, fences or [], HOT)[0]


def test_a_file_goes_where_files_shot_at_the_same_place_are() -> None:
    placed = [item(f"Jacobs Creek/2026/Drone/DJI_{n}.MP4") for n in range(3)]

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (move.to_folder, move.basis, move.new_folder) == (
        "Jacobs Creek/2026/Drone",
        PLACE,
        False,
    )
    assert move.sure
    assert move.why == (
        "3 of 3 FC8482 files shot at the same place are in Jacobs Creek/2026/Drone."
    )


def test_a_drone_file_follows_the_drone_files_not_the_photos_beside_them() -> None:
    placed = [
        item(f"Jacobs Creek/2026/Photos/IMG_{n}.JPG", camera="Canon EOS R8", media_type="image")
        for n in range(8)
    ] + [item(f"Jacobs Creek/2026/Drone/DJI_{n}.MP4") for n in range(2)]

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert move.to_folder == "Jacobs Creek/2026/Drone"


def test_a_camera_not_seen_there_before_follows_its_media_type() -> None:
    placed = [
        item(f"Jacobs Creek/2026/Photos/IMG_{n}.JPG", camera="Canon EOS R8", media_type="image")
        for n in range(3)
    ] + [item("Jacobs Creek/2026/Drone/DJI_1.MP4")]

    move = one(item("To Sort/GX01.MP4", camera="HERO12"), placed)

    assert move.to_folder == "Jacobs Creek/2026/Drone"
    assert "1 of 1 HERO12 file shot at the same place is in" in move.why


def test_last_years_folder_becomes_this_years_and_is_marked_new() -> None:
    placed = [item(f"Jacobs Creek/2025/Drone/DJI_{n}.MP4", year=2025) for n in range(4)]

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (move.to_folder, move.new_folder) == ("Jacobs Creek/2026/Drone", True)
    assert "from 2025; this is 2026" in move.why


def test_this_years_folder_that_already_exists_is_not_marked_new() -> None:
    placed = [item(f"Jacobs Creek/2025/Drone/DJI_{n}.MP4", year=2025) for n in range(4)]
    placed.append(item("Jacobs Creek/2026/Drone/x.JPG", at=None, camera=None, media_type="image"))

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (move.to_folder, move.new_folder) == ("Jacobs Creek/2026/Drone", False)


def test_a_folder_with_no_year_in_it_is_suggested_as_it_is() -> None:
    placed = [item(f"Jacobs Creek/Drone/DJI_{n}.MP4", year=2025) for n in range(4)]

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (move.to_folder, move.new_folder) == ("Jacobs Creek/Drone", False)


def test_a_course_outline_decides_between_two_courses_side_by_side() -> None:
    # 500 m east, within Places' reach of each other.
    next_door = (40.05, -76.294)
    placed = [item(f"Jacobs Creek/2026/Drone/DJI_{n}.MP4") for n in range(2)] + [
        item(f"Columbia/2026/Drone/DJI_{n}.MP4", at=next_door) for n in range(9)
    ]
    ring = geofences.circle(JACOBS[0], JACOBS[1], 0.2)
    fences = [geofences.fence("j", "Jacobs Creek", ring)]

    with_outline = one(item("To Sort/DJI_0049.MP4"), placed, fences)
    without = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (with_outline.to_folder, with_outline.basis) == ("Jacobs Creek/2026/Drone", COURSE)
    assert "shot at Jacobs Creek" in with_outline.why
    # Without the outline the bigger neighbour wins, and it is not sure.
    assert without.to_folder == "Columbia/2026/Drone"


def test_no_position_falls_back_to_the_same_camera_on_the_same_day() -> None:
    placed = [
        item(f"GELCO/2026/Interviews/MVI_{n}.MP4", at=None, camera="Canon EOS R8") for n in range(3)
    ] + [item("GELCO/2026/Other/MVI_9.MP4", at=None, camera="Canon EOS R8", day=11)]

    move = one(item("To Sort/MVI_5249.MP4", at=None, camera="Canon EOS R8"), placed)

    assert (move.to_folder, move.basis) == ("GELCO/2026/Interviews", DAY)
    assert "shot on 2026-12-10" in move.why


def test_nothing_to_go_on_is_said() -> None:
    placed = [item("Elsewhere/2026/a.MP4", at=FAR, day=3)]

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert (move.to_folder, move.basis) == (None, NONE)
    assert "Nothing already sorted" in move.why


def test_a_split_vote_is_suggested_but_not_sure() -> None:
    placed = (
        [item(f"A/2026/DJI_{n}.MP4") for n in range(2)]
        + [item(f"B/2026/DJI_{n}.MP4") for n in range(2)]
        + [item("C/2026/DJI_0.MP4")]
    )

    move = one(item("To Sort/DJI_0049.MP4"), placed)

    assert move.to_folder in ("A/2026", "B/2026")
    assert not move.sure


def test_the_plan_lists_placed_files_first_by_folder() -> None:
    placed = [item("Jacobs Creek/2026/Drone/DJI_1.MP4")]
    waiting = [
        item("To Sort/zzz.MP4", at=FAR, day=2),
        item("To Sort/DJI_0050.MP4"),
        item("To Sort/DJI_0049.MP4"),
    ]

    moves = plan(waiting, placed, [], HOT)

    assert [m.filename for m in moves] == ["DJI_0049.MP4", "DJI_0050.MP4", "zzz.MP4"]


# ------------------------------------------------------------ over the API


async def _library(client: AsyncClient) -> str:  # noqa: F811
    return (await client.get("/api/v1/libraries")).json()[0]["id"]


async def test_the_api_reports_and_changes_nothing(client: AsyncClient) -> None:  # noqa: F811
    library = await _library(client)

    body = (await client.get(f"/api/v1/libraries/{library}/sort-plan")).json()

    assert body["hot_folders"] == ["To Sort"]
    assert body["waiting"] == len(body["moves"])
    sheet = await client.get(f"/api/v1/libraries/{library}/sort-plan?format=csv")
    assert sheet.status_code == 200
    assert sheet.text.splitlines()[0] == "file,now in,move to,new folder,why"
