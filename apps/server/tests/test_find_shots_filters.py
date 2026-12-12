"""What `find_shots` does with a date, what it says when it finds nothing,
and how little of a shot it can be asked for (framefound/mcp/shots.py,
framefound/nle/shotlist.py).

On 2026-12-10 `captured_after: "2026-12-10T15:00:00"` over a folder of 121
analysed shots came back empty, ending "shot analysis needs a proxy (...
backfill)". Two things were wrong. The time was read as 15:00 UTC, which is
ten in the morning where the footage was shot. And whatever emptied a
search, the answer blamed the analysis.

The footage here is that day as the catalogue holds it once its capture
times are right: sixteen clips shot every half hour from 9:00 in the
morning to 4:30 in the afternoon in Pennsylvania, which is 14:00Z to 21:30Z.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, select, update
from test_mcp import connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_shots import _text

from framefound.db.models import Asset, Library, Look, ShotWindow
from framefound.mcp import shots as mcp_shots
from framefound.nle import shotlist

ZONE = "America/New_York"
FIRST = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)  # 9:00 in the morning there
FOLDER = "Coatesville Country Club/2026/Ground"
# What every empty answer used to end with.
PROXY_ADVICE = "needs a proxy"
READ_AS_LOCAL = f"Capture dates without an offset were read as {ZONE} time."
CAPTION = "Two of the crew seaming sod on the new tee, kneeling, their tools beside them"


def _clip(library: Library, folder: str, name: str, captured: datetime | None) -> Asset:
    return Asset(
        library_id=library.id,
        relative_path=f"{folder}/{name}",
        filename=name,
        extension="mp4",
        media_type="video",
        size_bytes=10_000,
        mtime=FIRST,
        fps=29.97,
        duration_s=60.0,
        width=3840,
        height=2160,
        availability="online",
        captured_at=captured,
    )


def _shot(asset: Asset, at: int = 8) -> ShotWindow:
    """A shot as the motion pass leaves it. The first four of the day are
    pans in low sun and the last two are in golden light; every one is
    eight seconds from a 29.97 source under a clear sky."""
    early = at < 4
    return ShotWindow(
        asset_id=asset.id,
        idx=0,
        start_ms=2000,
        end_ms=10000,
        move="pan" if early else "static",
        direction="right" if early else None,
        speed=0.05,
        smooth=0.8,
        smooth_by_speed={"25": 0.7, "50": 0.7, "100": 0.8, "200": 0.9, "400": 0.9, "800": 0.9},
        energy="medium" if at % 4 == 0 else "low",
        energy_score=0.2,
        source_fps=29.97,
        features={},
        sun_elevation=12.0,
        light="low sun" if early else ("golden hour" if at >= 14 else "mid sun"),
        look={"sky": "direct"},
        framing={"view": "ground", "size": "wide"},
        subjects={"green": 2.0, "crew working": 1.4} if at % 2 else {"green": 2.0},
    )


async def _road_trip(
    env: dict,  # noqa: F811
    *,
    zone: str | None = ZONE,
) -> dict[str, uuid.UUID]:
    """The GELCO library, its cameras' clocks in `zone`, holding the sixteen
    clips of the day with one analysed shot each."""
    ids: dict[str, uuid.UUID] = {}
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone=zone)
        db.add(library)
        await db.flush()
        ids["GELCO"] = library.id
        for at in range(16):
            clip = _clip(
                library, FOLDER, f"MVI_{5200 + at}.MP4", FIRST + timedelta(minutes=30 * at)
            )
            db.add(clip)
            await db.flush()
            ids[clip.filename] = clip.id
            db.add(_shot(clip, at))
        await db.commit()
    return ids


async def _more(
    env: dict,  # noqa: F811
    library_id: uuid.UUID,
    folder: str,
    clips: dict[str, datetime | None],
    *,
    analysed: bool = True,
) -> None:
    """More clips in a library, each captured when `clips` says."""
    async with env["factory"]() as db:
        library = await db.get(Library, library_id)
        for name, captured in clips.items():
            clip = _clip(library, folder, name, captured)
            db.add(clip)
            await db.flush()
            if analysed:
                db.add(_shot(clip))
        await db.commit()


async def _ask(env: dict, tool: str = "find_shots", **arguments: Any) -> Any:  # noqa: F811
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        return await session.call_tool(tool, arguments)


def _clips(result: Any) -> list[str]:
    """The clip on each line of a compact answer, in the order listed."""
    assert not result.is_error, _text(result)
    words = [line.split() for line in _text(result).splitlines()[1:]]
    return [line[1] for line in words if len(line) > 1 and line[1].startswith(("MVI_", "DJI_"))]


def _numbered(first: int, last: int) -> list[str]:
    return [f"MVI_{number}" for number in range(first, last + 1)]


# --- which moment a date means -------------------------------------------------


async def test_a_time_without_an_offset_is_the_time_on_the_wall_where_the_library_is(
    env: dict,  # noqa: F811
) -> None:
    """The call of 2026-12-10. "After 3 pm" was read as 15:00 UTC, ten in
    the morning in Pennsylvania, so it answered about a different part of
    the day. In a library whose zone is America/New_York it is 20:00Z, and
    the shots from 3 pm on are the four from 20:00Z to 21:30Z."""
    await _road_trip(env)

    result = await _ask(
        env,
        library="GELCO",
        folder="coatesville",
        captured_after="2026-12-10T15:00:00",
        order="time",
    )

    assert _clips(result) == _numbered(5212, 5215)
    lines = _text(result).splitlines()
    assert lines[0].startswith("4 of 4 shots")
    assert lines[-1] == READ_AS_LOCAL
    assert PROXY_ADVICE not in _text(result)


async def test_an_offset_or_a_z_is_taken_as_given(env: dict) -> None:  # noqa: F811
    """A caller who states the offset is not second-guessed by the library's
    zone, and is not told how the date was read. (An offset other than Z
    used to be compared by its digits on SQLite.)"""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        utc = await session.call_tool(
            "find_shots", {"captured_after": "2026-12-10T15:00:00Z", "order": "time"}
        )
        eastern = await session.call_tool(
            "find_shots", {"captured_after": "2026-12-10T15:00:00-05:00", "order": "time"}
        )
        paris = await session.call_tool(
            "find_shots", {"captured_before": "2026-12-10T16:00:00+01:00", "order": "time"}
        )

    assert _clips(utc) == _numbered(5202, 5215)
    assert _clips(eastern) == _numbered(5212, 5215)
    assert _clips(paris) == _numbered(5200, 5202)
    for answer in (utc, eastern, paris):
        assert "without an offset" not in _text(answer)


async def test_a_bare_date_is_the_start_of_that_day_where_the_library_is(
    env: dict,  # noqa: F811
) -> None:
    """`captured_before: "2026-12-10"` has always meant up to the start of
    the 10th, and a caller that windows by day relies on it. What changed
    is whose midnight: the library's, not UTC's. A clip from 11:30 at night
    on the 10th is before the 11th and one from half past midnight is not.
    The whole of the 10th is after the 10th and before the 11th, and the
    answer says where a bare date stops."""
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        FOLDER,
        {
            "MVI_5290.MP4": datetime(2026, 12, 11, 4, 30, tzinfo=UTC),  # 23:30 on the 10th
            "MVI_5291.MP4": datetime(2026, 12, 11, 5, 30, tzinfo=UTC),  # 00:30 on the 11th
        },
    )
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        up_to = await session.call_tool(
            "find_shots", {"library": "GELCO", "captured_before": "2026-12-11", "order": "time"}
        )
        that_day = await session.call_tool(
            "find_shots",
            {
                "library": "GELCO",
                "captured_after": "2026-12-10",
                "captured_before": "2026-12-11",
                "order": "time",
            },
        )
        next_day = await session.call_tool(
            "find_shots", {"library": "GELCO", "captured_after": "2026-12-11"}
        )
        before_it = await session.call_tool(
            "find_shots", {"library": "GELCO", "captured_before": "2026-12-10"}
        )

    the_tenth = [*_numbered(5200, 5215), "MVI_5290"]
    assert _clips(up_to) == the_tenth
    assert _clips(that_day) == the_tenth
    assert _text(that_day).splitlines()[-1] == (
        f"{READ_AS_LOCAL} captured_before 2026-12-11 stops at the start of that day; "
        "pass 2026-12-12 to take in the 11th."
    )
    assert _clips(next_day) == ["MVI_5291"]
    assert _clips(before_it) == []
    assert _text(before_it).splitlines()[1] == (
        f"{READ_AS_LOCAL} captured_before 2026-12-10 stops at the start of that day; "
        "pass 2026-12-11 to take in the 10th."
    )


async def test_a_library_with_no_time_zone_is_read_as_utc_and_the_answer_says_so(
    env: dict,  # noqa: F811
) -> None:
    """Until a library is given its zone there is nothing to read a local
    time by. It is read as UTC, as it always was, and the answer now says
    that and how to get the time that was meant."""
    await _road_trip(env, zone=None)

    result = await _ask(env, library="GELCO", captured_after="2026-12-10T15:00:00", order="time")

    assert _clips(result) == _numbered(5202, 5215)
    assert _text(result).splitlines()[-1] == (
        "Capture dates without an offset were read as UTC: GELCO has no time zone set. "
        "Give an offset (2026-12-10T15:00:00-05:00), or set the library's time zone in "
        "its settings."
    )


async def test_with_no_library_named_each_library_is_held_to_its_own_zone(
    env: dict,  # noqa: F811
) -> None:
    """With two libraries in two zones there is no one moment "3 pm" means.
    Each library's footage is compared with 3 pm where that library is:
    20:00Z for Pennsylvania, 15:00Z for a trip filmed in Scotland."""
    await _road_trip(env)
    async with env["factory"]() as db:
        abroad = Library(name="Scotland", root_path="/Volumes/Scotland", time_zone="Europe/London")
        db.add(abroad)
        await db.commit()
    await _more(
        env,
        abroad.id,
        "Links",
        {
            "DJI_0001.MP4": datetime(2026, 12, 10, 14, 0, tzinfo=UTC),  # 2 pm there
            "DJI_0002.MP4": datetime(2026, 12, 10, 16, 0, tzinfo=UTC),  # 4 pm there
        },
    )

    result = await _ask(env, captured_after="2026-12-10T15:00:00", order="time")

    assert _clips(result) == ["DJI_0002", *_numbered(5212, 5215)]
    assert _text(result).splitlines()[-1] == (
        "Capture dates without an offset were read in each library's own time zone: "
        "GELCO America/New_York; Scotland Europe/London; Intel UTC (no time zone set)."
    )


async def test_find_media_reads_a_date_the_way_find_shots_does(env: dict) -> None:  # noqa: F811
    """The two tools take the same two parameters. They read them with the
    same code, so a date cannot mean one day to one and another to the
    other."""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        afternoon = await session.call_tool(
            "find_media",
            {"library": "GELCO", "media_type": "video", "captured_after": "2026-12-10T15:00:00"},
        )
        that_day = await session.call_tool(
            "find_media", {"library": "GELCO", "captured_before": "2026-12-11", "verbose": True}
        )
        stated = await session.call_tool(
            "find_media", {"library": "GELCO", "captured_after": "2026-12-10T15:00:00Z"}
        )
        unreadable = await session.call_tool("find_media", {"captured_after": "last tuesday"})

    lines = _text(afternoon).splitlines()
    assert lines[0].startswith("4 of 4 ")
    assert sorted(line.split()[1] for line in lines[1:5]) == [
        f"{name}.MP4" for name in _numbered(5212, 5215)
    ]
    assert lines[-1] == READ_AS_LOCAL
    assert that_day.structured_content["total"] == 16
    # `verbose` is a JSON document from its first character: the note is a key.
    said = (
        f"{READ_AS_LOCAL} captured_before 2026-12-11 stops at the start of that day; "
        "pass 2026-12-12 to take in the 11th."
    )
    assert json.loads(_text(that_day))["note"] == said
    assert that_day.structured_content["note"] == said
    assert _text(stated).splitlines()[0].startswith("14 of 14 ")
    assert "without an offset" not in _text(stated)
    assert unreadable.is_error
    assert "'last tuesday' is not an ISO date; give one like 2026-12-10" in _text(unreadable)


def test_a_local_time_follows_daylight_saving_and_a_day_is_as_long_as_it_was() -> None:
    """3 pm in Pennsylvania is 19:00Z in July and 20:00Z in December. The
    day the clocks go back is 25 hours long: it runs from its own midnight
    to the next one, not for 24 hours."""
    assert shotlist.parse_when("2026-07-01T15:00:00", ZONE) == datetime(2026, 7, 1, 19, tzinfo=UTC)
    assert shotlist.parse_when("2026-12-10T15:00:00", ZONE) == datetime(
        2026, 12, 10, 20, tzinfo=UTC
    )

    began = shotlist.parse_when("2026-11-01", ZONE)
    ended = shotlist.parse_when("2026-11-02", ZONE)
    assert began == datetime(2026, 11, 1, 4, tzinfo=UTC)
    assert ended == datetime(2026, 11, 2, 5, tzinfo=UTC)
    assert ended - began == timedelta(hours=25)

    # No zone given: UTC, as every caller that passes none has always had.
    assert shotlist.parse_when("2026-12-10T15:00:00") == datetime(2026, 12, 10, 15, tzinfo=UTC)
    # Stated in the text: the zone has no say.
    assert shotlist.parse_when("2026-12-10T15:00:00+01:00", ZONE) == datetime(
        2026, 12, 10, 14, tzinfo=UTC
    )


# --- which filter left nothing -------------------------------------------------


async def test_a_capture_window_that_leaves_nothing_says_so_and_what_is_there(
    env: dict,  # noqa: F811
) -> None:
    """The answer of 2026-12-10 said "shot analysis needs a proxy" over a
    folder of analysed shots. A capture window that misses the footage now
    says that it was the window, how many shots it missed, and when those
    were captured, in the library's own time."""
    await _road_trip(env)

    result = await _ask(env, library="GELCO", folder="coatesville", captured_after="2026-12-11")

    lines = _text(result).splitlines()
    assert lines[0].startswith("0 of 0 shots")
    assert lines[1] == READ_AS_LOCAL
    assert lines[2] == (
        "captured_after 2026-12-11 left 0 of 16 analysed shots in scope. "
        "They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York."
    )
    assert PROXY_ADVICE not in _text(result)


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (
            {"captured_before": "2026-12-09"},
            "captured_before 2026-12-09 left 0 of 16 analysed shots in scope. "
            "They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York.",
        ),
        (
            {"moves": ["orbits"]},
            "moves=orbit left 0 of 16 analysed shots in scope. Moves among them: static 12, pan 4.",
        ),
        (
            {"energy": ["high"]},
            "energy=high left 0 of 16 analysed shots in scope. "
            "Energy among them: low 12, medium 4.",
        ),
        (
            {"light": ["night"]},
            "light=night left 0 of 16 analysed shots in scope. "
            "Light among them: mid sun 10, low sun 4, golden hour 2.",
        ),
        (
            {"light": ["overcast"]},
            "light=overcast left 0 of 16 analysed shots in scope. Sky among them: direct 16.",
        ),
        (
            {"subjects": ["excavator"]},
            "subjects=excavator left 0 of 16 analysed shots in scope. "
            "Subjects among them: green 16, crew working 8.",
        ),
        (
            {"min_smooth": 0.95, "at_speed": 50},
            "min_smooth 0.95 at 50% left 0 of 16 analysed shots in scope. "
            "The smoothest of them is .70 at 50%.",
        ),
        (
            {"min_length_s": 30},
            "min_length_s 30 at 100% left 0 of 16 analysed shots in scope. "
            "The longest of them fills 8.0s at 100%.",
        ),
        (
            {"real_frames_only": True, "at_speed": 50},
            "real_frames_only at 50% left 0 of 16 analysed shots in scope. "
            "None of them has real frames for a 29.97 timeline at that speed "
            "(sources: 29.97 fps). Without it they are listed and flagged dup.",
        ),
        (
            {"min_score": 50},
            "No shot here has a local model's score yet, so min_score left out every one. "
            "Ask without min_score for the measured shots.",
        ),
    ],
    ids=lambda value: "+".join(value) if isinstance(value, dict) else None,
)
async def test_the_filter_that_left_nothing_is_named_with_what_the_footage_offers(
    env: dict,  # noqa: F811
    arguments: dict[str, Any],
    said: str,
) -> None:
    """Each of these used to end with the same advice about proxies, or
    with nothing at all where the filter is applied after the database's.
    The folder has sixteen analysed shots; the answer says which filter
    they did not pass and what they have instead."""
    await _road_trip(env)

    result = await _ask(env, library="GELCO", **arguments)

    assert not result.is_error, _text(result)
    lines = _text(result).splitlines()
    assert lines[0].startswith("0 of 0 shots")
    assert lines[-1] == said
    assert PROXY_ADVICE not in _text(result)


async def test_the_filter_named_is_the_first_to_leave_nothing_in_the_order_applied(
    env: dict,  # noqa: F811
) -> None:
    """With several filters the count is followed from one to the next, so
    the one named is the one to change: the capture window keeps the last
    four shots, and it is the move that none of those four has."""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        after_the_window = await session.call_tool(
            "find_shots",
            {"library": "GELCO", "captured_after": "2026-12-10T15:00:00", "moves": ["pan"]},
        )
        after_the_move = await session.call_tool(
            "find_shots", {"library": "GELCO", "moves": ["pan"], "min_length_s": 30}
        )
        the_move_first = await session.call_tool(
            "find_shots", {"library": "GELCO", "moves": ["orbit"], "min_length_s": 30}
        )
        backwards = await session.call_tool(
            "find_shots",
            {
                "library": "GELCO",
                "captured_after": "2026-12-10T16:00",
                "captured_before": "2026-12-10T10:00",
            },
        )

    assert _text(after_the_window).splitlines()[-1] == (
        "moves=pan left 0 of the 4 shots that passed captured_after. Moves among them: static 4."
    )
    assert _text(after_the_move).splitlines()[-1] == (
        "min_length_s 30 at 100% left 0 of the 4 shots that passed moves. "
        "The longest of them fills 8.0s at 100%."
    )
    assert _text(the_move_first).splitlines()[-1].startswith("moves=orbit left 0 of 16 ")
    assert _text(backwards).splitlines()[-1] == (
        "captured_before 2026-12-10T10:00 left 0 of the 2 shots that passed captured_after. "
        "They were captured 2026-12-10 16:00:00 to 16:30:00 America/New_York. "
        "captured_after is later than captured_before."
    )


async def test_shots_that_were_all_used_are_said_to_have_been_used(env: dict) -> None:  # noqa: F811
    """`exclude_used` is applied last and used to leave an empty answer with
    no word of why."""
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        pans = [await db.get(Asset, ids[f"{name}.MP4"]) for name in _numbered(5200, 5203)]
        await shotlist.record_cut(
            db,
            "Coatesville morning",
            [(clip, 3.0, 8.0, 1.0) for clip in pans],
            client=None,
            profile=None,
            created_by=None,
        )

    result = await _ask(env, library="GELCO", moves=["pan"], exclude_used=True)

    assert _text(result).splitlines()[-1] == (
        "exclude_used left 0 of the 4 shots that passed moves. Every one was used in an "
        "earlier cut. Without it they are listed and flagged used."
    )


async def test_min_score_keeps_its_own_words_behind_another_filter(env: dict) -> None:  # noqa: F811
    """The two sentences about scores were already right when min_score was
    what emptied the list; they are kept as they were, and still given when
    an earlier filter left something for it to empty."""
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        db.add(
            Look(
                asset_id=ids["MVI_5214.MP4"],
                start_ms=2000,
                end_ms=10000,
                score=55,
                key="google/gemma-4-E4B-it@abc123#look-1",
                model="google/gemma-4-E4B-it",
            )
        )
        await db.commit()

    result = await _ask(env, library="GELCO", captured_after="2026-12-10T15:00:00", min_score=90)

    assert _text(result).splitlines()[-1] == (
        "No shot here was scored 90 or more by a local model. "
        "Lower min_score, or ask without it for the measured shots."
    )


async def test_footage_nobody_analysed_still_gets_the_backfill_advice(env: dict) -> None:  # noqa: F811
    """The one case the old sentence was true of: the clips are there and
    none has been analysed into shots. It now counts the clips in the folder
    asked about; it used to count analysed clips in the whole library and
    call that "in scope"."""
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        "Lehigh Country Club/2026/Ground",
        {f"MVI_530{at}.MP4": FIRST + timedelta(hours=at) for at in range(3)},
        analysed=False,
    )

    result = await _ask(env, library="GELCO", folder="lehigh country club")

    assert _text(result).splitlines()[-1] == (
        "No analysed shots match: none of the 3 video clips in scope has been analysed. "
        "Shot analysis needs a proxy (python -m framefound.ops.shots backfill); "
        "processing_status shows what is still waiting."
    )


async def test_a_folder_that_matches_nothing_is_not_blamed_on_the_analysis(
    env: dict,  # noqa: F811
) -> None:
    """A folder name spelt differently from the one on the share (the Lehigh
    footage lives in "Leghigh") matched no clip, and the advice was to run
    the shot analysis again."""
    ids = await _road_trip(env)
    await _more(env, ids["GELCO"], "Leghigh Country Club/2026/Drone", {"DJI_0100.MP4": FIRST})

    result = await _ask(env, library="GELCO", folder="Lehigh")

    assert _text(result).splitlines()[-1] == (
        'No video is catalogued in GELCO with "Lehigh" in its path. Check the spelling: '
        "`folder` matches those letters anywhere in a clip's path, in any case."
    )
    assert PROXY_ADVICE not in _text(result)


async def test_footage_on_a_share_that_is_away_is_said_to_be_offline(env: dict) -> None:  # noqa: F811
    """Only online footage is listed. With the share unmounted the answer
    was empty and blamed the analysis; the clips and their shots are all
    still in the catalogue."""
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        await db.execute(
            update(Asset).where(Asset.library_id == ids["GELCO"]).values(availability="unmounted")
        )
        await db.commit()

    result = await _ask(env, library="GELCO", moves=["pan"])

    assert _text(result).splitlines()[-1] == (
        "No shots: the 16 video clips in GELCO are offline (missing, or the share is away), "
        "and only footage that is online is listed. It comes back once the share is mounted "
        "and the library scanned."
    )


async def test_an_empty_answer_with_every_field_says_why_too(env: dict) -> None:  # noqa: F811
    """`verbose` returned an empty list and "0 of 0 shots", and no reason."""
    await _road_trip(env)

    result = await _ask(env, library="GELCO", captured_after="2026-12-11", verbose=True)

    assert result.structured_content == {"result": []}
    said = _text(result).split("\n{", 1)[0].splitlines()
    assert said[0] == "0 of 0 shots"
    assert said[1] == READ_AS_LOCAL
    assert said[2].startswith("captured_after 2026-12-11 left 0 of 16 analysed shots in scope.")


async def test_why_nothing_matched_is_only_worked_out_when_nothing_did(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Following the count down the filters means asking the database to
    count. A search that finds shots must not pay for that: it never asks
    why, and it counts nothing."""
    await _road_trip(env)
    asked_why: list[str] = []
    real = shotlist.why_empty

    async def spy(db: Any, f: shotlist.ShotFilter, scan: shotlist.ShotScan) -> shotlist.Emptied:
        found = await real(db, f, scan)
        asked_why.append(found.by)
        return found

    monkeypatch.setattr(shotlist, "why_empty", spy)
    statements: list[str] = []
    engine = env["factory"].kw["bind"].sync_engine

    def note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement.lower())

    event.listen(engine, "before_cursor_execute", note)
    try:
        async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
            found = await session.call_tool("find_shots", {"library": "GELCO", "moves": ["pan"]})
            for_a_match = list(statements)
            assert asked_why == []
            statements.clear()
            empty = await session.call_tool("find_shots", {"library": "GELCO", "moves": ["orbit"]})
            for_nothing = list(statements)
    finally:
        event.remove(engine, "before_cursor_execute", note)

    assert len(_clips(found)) == 4
    assert [statement for statement in for_a_match if "count(" in statement] == []
    assert _clips(empty) == []
    assert asked_why == ["moves"]
    assert any("count(" in statement for statement in for_nothing)


async def test_a_search_outside_the_connector_can_ask_why_too(env: dict) -> None:  # noqa: F811
    """A page or a job that searches with moments of its own (no text, no
    zone) gets the same account: the filter's name, and the sentence."""
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        late = shotlist.ShotFilter(
            library_id=ids["GELCO"], captured_after=datetime(2026, 12, 10, 22, 0, tzinfo=UTC)
        )
        scan = await shotlist.scan_shots(db, late)
        why = await shotlist.why_empty(db, late, scan)
        some = await shotlist.scan_shots(db, shotlist.ShotFilter(library_id=ids["GELCO"]))

    assert scan.shots == [] and scan.dropped is None
    assert why.by == "captured_after"
    assert why.said.startswith(
        "captured_after 2026-12-10T22:00:00+00:00 left 0 of 16 analysed shots in scope."
    )
    assert len(some.shots) == 16 and some.dropped is None and not some.cut_short


# --- only the fields asked for -------------------------------------------------


async def _looked_at_all(env: dict) -> None:  # noqa: F811
    """A local model's look at every shot of the day, as the Looker writes
    them: a caption, a score and a reason."""
    async with env["factory"]() as db:
        windows = (await db.execute(select(ShotWindow))).scalars().all()
        for number, window in enumerate(windows):
            db.add(
                Look(
                    asset_id=window.asset_id,
                    start_ms=window.start_ms,
                    end_ms=window.end_ms,
                    score=60 + number,
                    caption=CAPTION,
                    reason="People at work fill the frame; steady; a little flat in this light",
                    key="google/gemma-4-E4B-it@abc123#look-1",
                    model="google/gemma-4-E4B-it",
                )
            )
        await db.commit()


def _sent(result: Any) -> int:
    """The bytes of an answer as it leaves the server: the text and, where
    there is one, the structured copy. Counting the text alone once hid
    that a `fields` answer was sent twice."""
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8"))


async def test_fields_cut_a_shot_down_to_what_was_asked_for(env: dict) -> None:  # noqa: F811
    """Every field of a shot is about 1.5 KB of text, and choosing among
    sixteen shots by what a model said of them cost 24 KB of measurements
    nobody read. Asked for the caption, the score and the subjects, the
    answer is those, with the id and the times to tell the shots apart: a
    line a shot, the names of the fields said once."""
    await _road_trip(env)
    await _looked_at_all(env)
    wanted = ["id", "start_s", "end_s", "caption", "score", "subjects"]
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        everything = await session.call_tool(
            "find_shots", {"library": "GELCO", "verbose": True, "order": "score"}
        )
        chosen = await session.call_tool(
            "find_shots",
            {"library": "GELCO", "verbose": True, "order": "score", "fields": wanted},
        )
        without_verbose = await session.call_tool(
            "find_shots", {"library": "GELCO", "order": "score", "fields": wanted}
        )

    # Without `fields`, every field, as before.
    whole = everything.structured_content["result"]
    assert len(whole) == 16
    assert [list(shot) for shot in whole] == [list(mcp_shots.SHOT_FIELDS)] * 16
    assert _text(everything).splitlines()[0] == "16 of 16 shots"

    # Text only, once: no structured copy of the same rows.
    assert chosen.structured_content is None
    lines = _text(chosen).splitlines()
    assert lines[0] == "16 of 16 shots | " + " | ".join(wanted)
    shots = [dict(zip(wanted, line.split(" | "), strict=True)) for line in lines[1:]]
    assert len(shots) == 16
    assert [int(shot["score"]) for shot in shots] == sorted(range(60, 76), reverse=True)
    assert shots[0]["caption"] == CAPTION
    # Subjects are names, the strongest first; the numbers stay in `verbose`.
    assert [shot["subjects"].split(",") for shot in shots] == [
        sorted(full["subjects"], key=lambda name: -full["subjects"][name]) for full in whole
    ]
    assert [shot["id"] for shot in shots] == [shot["id"] for shot in whole]
    assert [(float(shot["start_s"]), float(shot["end_s"])) for shot in shots] == [
        (full["start_s"], full["end_s"]) for full in whole
    ]
    # Naming fields is asking for them: `verbose` need not be said as well.
    assert _text(without_verbose) == _text(chosen)

    text_before = len(_text(everything).encode("utf-8")) / 16
    assert text_before > 1200, text_before
    after = _sent(chosen) / 16
    assert after < 160, after
    assert _sent(chosen) < 4096


async def test_a_field_with_nothing_in_it_keeps_its_place(env: dict) -> None:  # noqa: F811
    """The names are said once, so every line has every column: a shot no
    model has looked at shows `-` for its caption and its score, and a
    False is a value, not nothing."""
    await _road_trip(env)

    result = await _ask(
        env, library="GELCO", limit=1, fields=["id", "caption", "score", "made_up", "local_path"]
    )

    header, line = _text(result).splitlines()[:2]
    assert header == "1 of 16 shots | id | caption | score | made_up | local_path"
    assert line.split(" | ")[1:] == ["-", "-", "false", "-"]
    assert _text(result).splitlines()[-1] == "15 more: raise limit or narrow the filters."


async def test_an_unknown_field_is_refused_with_the_ones_there_are(env: dict) -> None:  # noqa: F811
    await _road_trip(env)

    result = await _ask(env, library="GELCO", fields=["caption", "rating"])

    assert result.is_error
    assert "Unknown field(s) rating. Fields: window_id, asset_id, id, filename" in _text(result)
    assert "caption, score_reason, looked_by, made_up" in _text(result)
