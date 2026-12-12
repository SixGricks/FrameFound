"""The December review of `find_shots` and `find_media`: the day a date
names, the day an answer prints, what an empty answer leaves unsaid, and
how many bytes a `fields` answer is (framefound/nle/shotlist.py,
framefound/mcp/shots.py, framefound/mcp/server.py).

The footage is the day of tests/test_find_shots_filters.py: sixteen clips
shot every half hour from 9:00 to 4:30 in Pennsylvania on 10 December 2026,
one analysed shot each, in a library whose cameras keep New York time.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from test_find_shots_filters import (
    FIRST,
    FOLDER,
    READ_AS_LOCAL,
    ZONE,
    _ask,
    _clip,
    _clips,
    _more,
    _numbered,
    _road_trip,
    _sent,
    _shot,
)
from test_mcp import connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_shots import _text

from framefound.db.models import Library, Look, ShotWindow
from framefound.mcp import server as mcp_server
from framefound.mcp import shots as mcp_shots
from framefound.nle import shotlist

STOPS = (
    "captured_before 2026-12-10 stops at the start of that day; "
    "pass 2026-12-11 to take in the 10th."
)


def _days(result: Any) -> dict[str, str]:
    """The `captured` column of a compact find_media answer, by file."""
    assert not result.is_error, _text(result)
    found = {}
    for line in _text(result).splitlines()[1:]:
        words = line.split()
        if len(words) > 3 and words[1].endswith(".MP4"):
            found[words[1]] = words[3]
    return found


# --- a bare date in captured_before is the start of that day --------------------


async def test_captured_before_a_bare_date_stops_at_the_start_of_that_day_in_both_tools(
    env: dict,  # noqa: F811
) -> None:
    """A caller that windows by day, after the 9th and before the 10th, has
    always been given the 9th alone. For a while the end date took in its
    whole day and the same call returned two days. It is the 9th alone
    again, now by the library's own midnight, and the answer says where the
    window stops and what to pass for the day after."""
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        FOLDER,
        {
            "MVI_5100.MP4": datetime(2026, 12, 9, 15, 0, tzinfo=UTC),  # 10:00 on the 9th
            "MVI_5101.MP4": datetime(2026, 12, 10, 4, 30, tzinfo=UTC),  # 23:30 on the 9th
            "MVI_5102.MP4": datetime(2026, 12, 10, 5, 30, tzinfo=UTC),  # 00:30 on the 10th
        },
    )
    window = {"library": "GELCO", "captured_after": "2026-12-09", "captured_before": "2026-12-10"}
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        shots = await session.call_tool("find_shots", {**window, "order": "time"})
        media = await session.call_tool("find_media", window)
        whole_tenth = await session.call_tool(
            "find_shots",
            {
                "library": "GELCO",
                "captured_after": "2026-12-10",
                "captured_before": "2026-12-11",
                "order": "time",
            },
        )

    assert _clips(shots) == ["MVI_5100", "MVI_5101"]
    assert sorted(_days(media)) == ["MVI_5100.MP4", "MVI_5101.MP4"]
    for answer in (shots, media):
        assert _text(answer).splitlines()[-1] == f"{READ_AS_LOCAL} {STOPS}"
    assert _clips(whole_tenth) == ["MVI_5102", *_numbered(5200, 5215)]
    assert _text(whole_tenth).splitlines()[-1] == (
        f"{READ_AS_LOCAL} captured_before 2026-12-11 stops at the start of that day; "
        "pass 2026-12-12 to take in the 11th."
    )


async def test_a_time_in_captured_before_is_not_told_where_a_day_stops(env: dict) -> None:  # noqa: F811
    """The sentence is for a date alone. A bound that gives a time means
    that time, and the note stays as it was."""
    await _road_trip(env)

    result = await _ask(env, library="GELCO", captured_before="2026-12-10T12:00:00", order="time")

    assert _clips(result) == _numbered(5200, 5206)
    assert _text(result).splitlines()[-1] == READ_AS_LOCAL


async def test_one_date_for_both_bounds_is_an_empty_window_and_the_answer_gives_the_call(
    env: dict,  # noqa: F811
) -> None:
    """The same date twice reads as "that day" and is a window with no
    length. The empty answer says so and gives the two dates that do mean
    the whole day, instead of only saying when the footage was shot."""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        same_day = await session.call_tool(
            "find_shots",
            {"library": "GELCO", "captured_after": "2026-12-10", "captured_before": "2026-12-10"},
        )
        afternoon = await session.call_tool(
            "find_shots",
            {
                "library": "GELCO",
                "captured_after": "2026-12-10T15:00:00",
                "captured_before": "2026-12-10",
            },
        )

    whole_day = (
        "For the whole of the 10th pass captured_after 2026-12-10 and captured_before 2026-12-11."
    )
    lines = _text(same_day).splitlines()
    assert lines[0].startswith("0 of 0 shots")
    assert lines[1] == f"{READ_AS_LOCAL} {STOPS}"
    assert lines[2] == (
        "captured_before 2026-12-10 left 0 of the 16 shots that passed captured_after. "
        "They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York. "
        "captured_before 2026-12-10 stops at the start of that day, which is not after "
        f"captured_after 2026-12-10. {whole_day}"
    )
    assert (
        _text(afternoon)
        .splitlines()[-1]
        .endswith(
            "captured_before 2026-12-10 stops at the start of that day, which is not after "
            f"captured_after 2026-12-10T15:00:00. {whole_day}"
        )
    )
    assert "later than" not in _text(afternoon)


def test_a_bare_date_is_local_midnight_whichever_bound_it_is() -> None:
    """The day the clocks go forward is 23 hours long: a window from that
    date to the next is 23 hours, not 24."""
    library = Library(name="GELCO", root_path="/Volumes/GELCO", time_zone=ZONE)

    bounds = shotlist.capture_bounds("2026-03-08", "2026-03-09", [library])

    assert bounds is not None
    [zone] = bounds.zones
    assert zone.after == datetime(2026, 3, 8, 5, tzinfo=UTC)
    assert zone.before == datetime(2026, 3, 9, 4, tzinfo=UTC)
    assert zone.before - zone.after == timedelta(hours=23)
    assert shotlist.parse_when("2026-12-10", ZONE) == datetime(2026, 12, 10, 5, tzinfo=UTC)


def test_the_two_hours_a_year_a_clock_cannot_say() -> None:
    """A time in the hour that never happens (the clocks go forward) is
    read as the standard time the clock was still keeping; a time in the
    hour that happens twice is its first pass."""
    assert shotlist.parse_when("2026-03-08T02:30:00", ZONE) == datetime(
        2026, 3, 8, 7, 30, tzinfo=UTC
    )
    assert shotlist.parse_when("2026-11-01T01:30:00", ZONE) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    )


# --- the day find_media prints --------------------------------------------------


async def test_find_media_prints_the_day_where_the_library_is(env: dict) -> None:  # noqa: F811
    """A clip shot at 7:30 in the evening of the 10th is stored as 00:30Z
    on the 11th. The filter found it by the local day and the line printed
    the 11th, so the day the tool printed could not be given back to it."""
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        FOLDER,
        {
            "MVI_5290.MP4": datetime(2026, 12, 11, 0, 30, tzinfo=UTC),  # 19:30 on the 10th
            "MVI_5090.MP4": datetime(2026, 12, 10, 1, 30, tzinfo=UTC),  # 20:30 on the 9th
        },
    )
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        evening = await session.call_tool(
            "find_media",
            {
                "library": "GELCO",
                "captured_after": "2026-12-10T19:00:00",
                "captured_before": "2026-12-11",
            },
        )
        before_the_tenth = await session.call_tool(
            "find_media", {"library": "GELCO", "captured_before": "2026-12-10"}
        )
        from_the_tenth = await session.call_tool(
            "find_media", {"library": "GELCO", "captured_after": "2026-12-10", "limit": 50}
        )
        no_dates = await session.call_tool("find_media", {"library": "GELCO", "limit": 50})
        everything = await session.call_tool(
            "find_media", {"library": "GELCO", "limit": 50, "verbose": True}
        )

    assert _days(evening) == {"MVI_5290.MP4": "2026-12-10"}
    assert _days(before_the_tenth) == {"MVI_5090.MP4": "2026-12-09"}
    # The printed day, given back as a day, finds the clip again.
    again = _days(from_the_tenth)
    assert again["MVI_5290.MP4"] == "2026-12-10"
    assert "MVI_5090.MP4" not in again
    assert set(again.values()) == {"2026-12-10"}
    # The column means the same with no date asked for.
    assert _days(no_dates)["MVI_5290.MP4"] == "2026-12-10"
    assert _days(no_dates)["MVI_5090.MP4"] == "2026-12-09"
    # `verbose` keeps the moment itself, in UTC.
    moments = {
        item["filename"]: item["captured_at"] for item in everything.structured_content["items"]
    }
    assert moments["MVI_5290.MP4"].startswith("2026-12-11T00:30:00")


async def test_a_library_with_no_zone_prints_the_utc_day_as_before(env: dict) -> None:  # noqa: F811
    ids = await _road_trip(env, zone=None)
    await _more(
        env, ids["GELCO"], FOLDER, {"MVI_5290.MP4": datetime(2026, 12, 11, 0, 30, tzinfo=UTC)}
    )

    result = await _ask(env, "find_media", library="GELCO", limit=50)

    assert _days(result)["MVI_5290.MP4"] == "2026-12-11"
    assert _days(result)["MVI_5200.MP4"] == "2026-12-10"


async def test_search_media_prints_the_same_day_as_find_media(env: dict) -> None:  # noqa: F811
    """The two tools print the column through one function."""
    ids = await _road_trip(env)
    await _more(
        env, ids["GELCO"], FOLDER, {"dusk_MVI_5290.MP4": datetime(2026, 12, 11, 0, 30, tzinfo=UTC)}
    )

    result = await _ask(env, "search_media", query="dusk", fields=["filename", "captured"])

    assert "dusk_MVI_5290.MP4 2026-12-10" in _text(result).splitlines()[1:]


def test_the_captured_column_is_the_day_in_the_zone_given() -> None:
    """No media tool or database: the line itself."""
    item = {
        "id": "1e135a68-0000-4000-8000-000000000000",
        "filename": "MVI_5290.MP4",
        "media_type": "video",
        "library": "GELCO",
        "captured_at": "2026-12-11T00:30:00+00:00",
    }
    columns = ["filename", "captured"]

    assert mcp_server._media_line(item, columns, {"GELCO": ZONE}) == "MVI_5290.MP4 2026-12-10"
    assert mcp_server._media_line(item, columns, {"GELCO": None}) == "MVI_5290.MP4 2026-12-11"
    assert mcp_server._media_line(item, columns, {}) == "MVI_5290.MP4 2026-12-11"
    # SQLite hands a moment back without its offset; it is still UTC.
    naive = {**item, "captured_at": "2026-12-11T00:30:00"}
    assert mcp_server._media_line(naive, columns, {"GELCO": ZONE}) == "MVI_5290.MP4 2026-12-10"
    assert mcp_server._media_line({**item, "captured_at": None}, columns, {}) == "MVI_5290.MP4"


# --- find_media verbose stays a JSON document -----------------------------------


async def test_find_media_verbose_is_json_and_carries_the_date_note_as_a_key(
    env: dict,  # noqa: F811
) -> None:
    """The note was written ahead of the JSON, so a caller that parsed the
    text block failed on its first character whenever a date had no offset."""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        local = await session.call_tool(
            "find_media",
            {"library": "GELCO", "captured_after": "2026-12-10T15:00:00", "verbose": True},
        )
        stated = await session.call_tool(
            "find_media",
            {"library": "GELCO", "captured_after": "2026-12-10T15:00:00Z", "verbose": True},
        )
        no_dates = await session.call_tool("find_media", {"library": "GELCO", "verbose": True})

    page = json.loads(_text(local))
    assert page["total"] == 4
    assert page["note"] == READ_AS_LOCAL
    assert local.structured_content == page
    # Only when there is something to say: every other answer is as it was.
    for answer in (stated, no_dates):
        assert "note" not in json.loads(_text(answer))
        assert "note" not in answer.structured_content
    assert list(json.loads(_text(no_dates))) == ["total", "page", "page_size", "items"]


# --- clips inside the window that are not analysed yet --------------------------


async def test_an_empty_capture_window_counts_the_clips_in_it_that_are_not_analysed(
    env: dict,  # noqa: F811
) -> None:
    """The day of a shoot: the newest clips are the last to be analysed.
    Asked for the 11th, the answer said the window missed sixteen shots
    from the 10th and nothing of the three clips from the 11th that were
    in the catalogue and waiting, which find_media listed."""
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        "To Sort",
        {
            f"MVI_530{at}.MP4": datetime(2026, 12, 11, 15, 10 * at, tzinfo=UTC)  # from 10:00
            for at in range(3)
        },
        analysed=False,
    )
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        the_eleventh = await session.call_tool(
            "find_shots", {"library": "GELCO", "captured_after": "2026-12-11"}
        )
        media = await session.call_tool(
            "find_media", {"library": "GELCO", "captured_after": "2026-12-11"}
        )
        # Both bounds make the window: the three clips are outside this one.
        the_twelfth = await session.call_tool(
            "find_shots", {"library": "GELCO", "captured_after": "2026-12-12"}
        )
        an_hour = await session.call_tool(
            "find_shots",
            {
                "library": "GELCO",
                "captured_after": "2026-12-11",
                "captured_before": "2026-12-11T10:15:00",
            },
        )

    assert _text(media).splitlines()[0].startswith("3 of 3 ")
    assert _text(the_eleventh).splitlines()[-1] == (
        "captured_after 2026-12-11 left 0 of 16 analysed shots in scope. "
        "They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York. "
        "3 clips inside that window are online but not analysed into shots yet; "
        "processing_status shows what is still waiting."
    )
    assert _text(the_twelfth).splitlines()[-1] == (
        "captured_after 2026-12-12 left 0 of 16 analysed shots in scope. "
        "They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York."
    )
    assert (
        _text(an_hour)
        .splitlines()[-1]
        .endswith(
            " 2 clips inside that window are online but not analysed into shots yet; "
            "processing_status shows what is still waiting."
        )
    )


async def test_one_clip_waiting_in_the_window_is_said_in_the_singular(env: dict) -> None:  # noqa: F811
    ids = await _road_trip(env)
    await _more(
        env,
        ids["GELCO"],
        "To Sort",
        {"MVI_5300.MP4": datetime(2026, 12, 11, 15, 0, tzinfo=UTC)},
        analysed=False,
    )

    result = await _ask(env, library="GELCO", captured_after="2026-12-11")

    assert (
        _text(result)
        .splitlines()[-1]
        .endswith(
            " 1 clip inside that window is online but not analysed into shots yet; "
            "processing_status shows what is still waiting."
        )
    )


# --- two sentences that read wrongly --------------------------------------------


def test_with_no_library_at_all_the_note_does_not_say_no_library_has_no_zone() -> None:
    bounds = shotlist.capture_bounds("2026-12-10T15:00:00", None, [])

    assert bounds is not None
    assert bounds.note() == (
        "Capture dates without an offset were read as UTC: there is no library to take a "
        "time zone from. Give an offset (2026-12-10T15:00:00-05:00)."
    )


@pytest.mark.parametrize(
    ("untimed", "said"),
    [
        (1, "1 shot here has no capture time."),
        (2, "2 shots here have no capture time."),
    ],
)
async def test_shots_with_no_capture_time_are_counted_in_good_english(
    env: dict,  # noqa: F811
    untimed: int,
    said: str,
) -> None:
    ids = await _road_trip(env)
    await _more(env, ids["GELCO"], FOLDER, {f"MVI_540{at}.MP4": None for at in range(untimed)})

    result = await _ask(env, library="GELCO", captured_after="2027-01-01")

    assert _text(result).splitlines()[-1] == (
        f"captured_after 2027-01-01 left 0 of {16 + untimed} analysed shots in scope. "
        f"They were captured 2026-12-10 09:00:00 to 16:30:00 America/New_York. {said}"
    )


# --- the count and the order an empty answer follows ----------------------------


async def test_a_filter_applied_after_the_database_counts_only_the_shots_that_reached_it(
    env: dict,  # noqa: F811
) -> None:
    """Eight of the sixteen shots show the crew. The filter after it that
    leaves nothing is said to have left 0 of those 8: not of the 16 read,
    and not the filter before it."""
    await _road_trip(env)

    result = await _ask(
        env, library="GELCO", subjects=["crew working"], real_frames_only=True, at_speed=50
    )

    assert (
        _text(result)
        .splitlines()[-1]
        .startswith("real_frames_only at 50% left 0 of the 8 shots that passed subjects. ")
    )


async def test_a_search_that_stopped_reading_says_its_count_is_of_what_it_read(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A very large scope is read up to a limit. The count in the sentence
    is then of the shots read, and it says so."""
    await _road_trip(env)
    monkeypatch.setattr(mcp_shots, "SCAN_LIMIT", 5)

    result = await _ask(env, library="GELCO", min_length_s=30)

    assert _text(result).splitlines()[-1] == (
        "min_length_s 30 at 100% left 0 of the first 5 analysed shots read. "
        "The longest of them fills 8.0s at 100%."
    )


async def test_the_databases_filters_are_counted_in_the_order_moves_energy_light(
    env: dict,  # noqa: F811
) -> None:
    """Twelve shots are static and none of those is in low sun; four are
    pans and none of those is in golden light. The move is counted first,
    so it is the light that is named, with the shots that passed moves."""
    await _road_trip(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        static = await session.call_tool(
            "find_shots", {"library": "GELCO", "moves": ["static"], "light": ["low sun"]}
        )
        both = await session.call_tool(
            "find_shots",
            {"library": "GELCO", "moves": ["pan"], "energy": ["low"], "light": ["golden hour"]},
        )

    assert _text(static).splitlines()[-1] == (
        "light=low sun left 0 of the 12 shots that passed moves. "
        "Light among them: mid sun 10, golden hour 2."
    )
    assert _text(both).splitlines()[-1] == (
        "light=golden hour left 0 of the 3 shots that passed moves, energy. "
        "Light among them: low sun 3."
    )


# --- a `fields` answer, once ----------------------------------------------------

LONG_CAPTION = (
    "Two of the crew seaming sod on the new tee, kneeling in low sun, "
    "their tools laid out on the cart path"
)
SIX = ["id", "start_s", "end_s", "caption", "score", "subjects"]


async def _twenty_four_looked_at(env: dict) -> None:  # noqa: F811
    """Twenty-four shots, each with three subjects and a caption of about a
    hundred characters from a local model: more than the default limit."""
    assert 100 <= len(LONG_CAPTION) <= 105
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        library = await db.get(Library, ids["GELCO"])
        for at in range(16, 24):
            clip = _clip(
                library, FOLDER, f"MVI_{5200 + at}.MP4", FIRST + timedelta(minutes=30 * at)
            )
            db.add(clip)
            await db.flush()
            db.add(_shot(clip, at))
        await db.flush()
        windows = (await db.execute(select(ShotWindow))).scalars().all()
        assert len(windows) == 24
        for number, window in enumerate(windows):
            window.subjects = {"green": 2.0, "crew working": 1.4, "cart": 0.9}
            db.add(
                Look(
                    asset_id=window.asset_id,
                    start_ms=window.start_ms,
                    end_ms=window.end_ms,
                    score=60 + number,
                    caption=LONG_CAPTION,
                    reason="People at work fill the frame; steady; a little flat in this light",
                    key="google/gemma-4-E4B-it@abc123#look-1",
                    model="google/gemma-4-E4B-it",
                )
            )
        await db.commit()


async def test_a_fields_answer_is_sent_once_and_stays_under_four_kilobytes(
    env: dict,  # noqa: F811
) -> None:
    """The rows went out twice, as JSON text and again as structured
    content: 9 KB for the six fields the tool's own description gives as its
    example, at the default limit. They go once, a line a shot, with the
    names of the fields said once in the first line."""
    await _twenty_four_looked_at(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        six = await session.call_tool(
            "find_shots", {"library": "GELCO", "order": "score", "fields": SIX}
        )
        three = await session.call_tool(
            "find_shots",
            {"library": "GELCO", "order": "score", "fields": ["caption", "score", "subjects"]},
        )
        everything = await session.call_tool(
            "find_shots", {"library": "GELCO", "order": "score", "verbose": True}
        )

    assert not six.is_error, _text(six)
    assert six.structured_content is None and three.structured_content is None
    assert len(six.content) == 1 and len(three.content) == 1
    assert _sent(six) < 4096, _sent(six)
    assert _sent(three) < 3072, _sent(three)

    lines = _text(six).splitlines()
    assert lines[0] == "20 of 24 shots | id | start_s | end_s | caption | score | subjects"
    assert lines[-1] == "4 more: raise limit or narrow the filters."
    rows = [line.split(" | ") for line in lines[1:21]]
    whole = everything.structured_content["result"]
    assert [row[0] for row in rows] == [shot["id"] for shot in whole]
    assert rows[0] == [
        whole[0]["id"],
        "2.0",
        "10.0",
        LONG_CAPTION,
        "83",
        "green,crew working,cart",
    ]
    assert [int(row[4]) for row in rows] == sorted(range(64, 84), reverse=True)
    assert _text(three).splitlines()[1] == (f"{LONG_CAPTION} | 83 | green,crew working,cart")


async def test_a_caption_cannot_be_mistaken_for_two_columns(env: dict) -> None:  # noqa: F811
    """A model's caption is free text. One that holds the divider, or a
    line break, still comes through as one column on one line."""
    ids = await _road_trip(env)
    async with env["factory"]() as db:
        db.add(
            Look(
                asset_id=ids["MVI_5200.MP4"],
                start_ms=2000,
                end_ms=10000,
                score=70,
                caption="Wide of the tee | crew at left\nlow sun",
                key="google/gemma-4-E4B-it@abc123#look-1",
                model="google/gemma-4-E4B-it",
            )
        )
        await db.commit()

    result = await _ask(env, library="GELCO", min_score=1, fields=["caption", "score"])

    lines = _text(result).splitlines()
    assert lines[0] == "1 of 1 shots | caption | score"
    assert lines[1] == "Wide of the tee / crew at left low sun | 70"
    assert len(lines) == 2


async def test_an_empty_fields_answer_still_says_why(env: dict) -> None:  # noqa: F811
    """With no structured copy, the text is all a caller reads: the count,
    how the date was read and why nothing matched are all in it."""
    await _road_trip(env)

    result = await _ask(env, library="GELCO", captured_after="2026-12-11", fields=["id", "caption"])

    lines = _text(result).splitlines()
    assert lines[0] == "0 of 0 shots | id | caption"
    assert lines[1] == READ_AS_LOCAL
    assert lines[2].startswith("captured_after 2026-12-11 left 0 of 16 analysed shots in scope.")
    assert result.structured_content is None
