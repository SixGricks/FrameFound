"""A soundbite is the sentence being said at `at_s`, and the answer says what was taken.

On 2026-12-10 `build_selects` was given moments in two Coatesville interviews
(MVI_4964, MVI_4958) and came back with the sentence before the one asked
for. Three things in how a moment was turned into a sentence could each do
that, and each has a test here that failed before:

- two transcript segments overlapped, and the earlier one was taken;
- one segment held two sentences, and the select began at the first;
- the line before had no full stop, and the select ran back through it.

The transcripts below are made up to have those shapes. The real ones are
on the Mac and were not read.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select as rows
from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db  # noqa: F401 - fixture

from framefound.api.v1.selects import (
    MomentIn,
    SelectsRequest,
    SelectsResult,
    _said_at,
    assemble,
)
from framefound.db.models import Asset, Library, PathMapping, Transcript, TranscriptSegment
from framefound.nle import selects as nle

MAC = "Mac mini (test)"
FOLDER = "Coatesville/2026"

# (start_ms, end_ms, text), as the transcriber stored them.
MVI_4964 = (
    # The second line starts 0.3 s before the first one ends.
    (12_000, 16_400, "We started on the back nine in March."),
    (16_100, 21_300, "Your crew was out there every single morning."),
    # One segment, two sentences of 24 characters each: the second starts
    # half way through, at 44 s.
    (40_000, 48_000, "The rain came in April. Your crew kept on going."),
)
MVI_4958 = (
    # No full stop on the first line; the second is a new sentence.
    (60_000, 63_200, "so that was the hardest part of it"),
    (63_400, 67_000, "Thank you to every one of you."),
    # No full stop on the line asked for; the one after is a new sentence.
    (70_000, 73_000, "We could not have done it without them"),
    (73_200, 76_000, "Next year we start on the front nine."),
    # One sentence over two lines, the second starting with a word that is
    # always written with a capital.
    (80_000, 82_500, "When we came back in the spring,"),
    (82_700, 85_000, "I could not believe the greens."),
)


class Trip:
    mvi_4964: uuid.UUID
    mvi_4958: uuid.UUID
    dji_0059: uuid.UUID
    quick_30: uuid.UUID


async def road_trip(db: AsyncSession) -> Trip:  # noqa: F811
    """Two interviews, a 59.94 drone clip and a finished export, filed as
    the Dec 10 trip was."""
    library = Library(name="GELCO", root_path="/media/gelco")
    db.add(library)
    await db.flush()
    db.add(
        PathMapping(
            library_id=library.id,
            profile_name=MAC,
            platform="macos",
            mapped_prefix="/Volumes/GELCO",
        )
    )

    def video(path: str, **fields: object) -> Asset:
        return Asset(
            library_id=library.id,
            relative_path=path,
            filename=path.rsplit("/", 1)[-1],
            extension="mp4",
            media_type="video",
            size_bytes=1,
            mtime=datetime(2026, 12, 10, tzinfo=UTC),
            availability="online",
            processing_status="ready",
            captured_at=datetime(2026, 12, 10, 14, 20, tzinfo=UTC),
            **fields,
        )

    interviews = [
        video(
            f"{FOLDER}/Interview/{name}.MP4",
            fps=29.97,
            width=3840,
            height=2160,
            duration_s=95.0,
            audio_codec="aac",
        )
        for name in ("MVI_4964", "MVI_4958")
    ]
    # The container counts 1802 frames, one more than duration times rate.
    drone = video(
        f"{FOLDER}/Drone/DJI_0059.MP4",
        fps=59.94,
        width=3840,
        height=2160,
        duration_s=30.063366,
        frame_count=1802,
    )
    # An export whose sound runs two frames past its last picture.
    export = video(
        "Metedeconk/2026/Quick 30/Metedeconk Quick 30.mp4",
        fps=29.97,
        width=1920,
        height=1080,
        duration_s=30.1,
        frame_count=900,
        audio_codec="aac",
    )
    db.add_all([*interviews, drone, export])
    await db.flush()
    for asset, lines in zip(interviews, (MVI_4964, MVI_4958), strict=True):
        transcript = Transcript(
            asset_id=asset.id, language="en", model_name="fake", segment_count=len(lines)
        )
        db.add(transcript)
        await db.flush()
        for start, end, text in lines:
            db.add(
                TranscriptSegment(
                    transcript_id=transcript.id, start_ms=start, end_ms=end, text=text
                )
            )
    await db.commit()
    trip = Trip()
    trip.mvi_4964, trip.mvi_4958 = interviews[0].id, interviews[1].id
    trip.dji_0059, trip.quick_30 = drone.id, export.id
    return trip


async def select(db: AsyncSession, *moments: MomentIn, **options: object) -> SelectsResult:  # noqa: F811
    return await assemble(
        db,
        SelectsRequest(title="Thank-you", profile=MAC, moments=list(moments), **options),  # type: ignore[arg-type]
    )


async def also_said(db: AsyncSession, asset_id: uuid.UUID, *lines: tuple[int, int, str]) -> None:  # noqa: F811
    """More lines for a clip that already has a transcript."""
    transcript = (
        await db.execute(rows(Transcript).where(Transcript.asset_id == asset_id))
    ).scalar_one()
    for start, end, text in lines:
        db.add(
            TranscriptSegment(transcript_id=transcript.id, start_ms=start, end_ms=end, text=text)
        )
    await db.commit()


# --- the three ways the sentence before was taken -------------------------------


async def test_where_two_lines_overlap_the_one_that_starts_later_is_taken(
    db: AsyncSession,  # noqa: F811
) -> None:
    """A line's end can run past the start of the next. The first line holding
    the time was taken, so a moment at the very start of "Your crew was out
    there…" (16.1 s) came back as "We started on the back nine in March."
    (12.0 to 16.4 s), which was still being said for another 0.3 s."""
    trip = await road_trip(db)

    result = await select(db, MomentIn(id=str(trip.mvi_4964), at_s=16.1, kind="speech"))

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (16.1, 21.3)
    assert chosen.reason == "Your crew was out there every single morning."


async def test_in_a_line_of_two_sentences_the_one_being_said_is_taken(
    db: AsyncSession,  # noqa: F811
) -> None:
    """A line holding two sentences was one piece, so a moment in "Your crew
    kept on going." (46 s) came back starting at "The rain came in April."
    (40 s). Each sentence is now given the share of the line's time that its
    share of the letters comes to."""
    trip = await road_trip(db)

    second = await select(db, MomentIn(id=str(trip.mvi_4964), at_s=46.0, kind="speech"))
    first = await select(db, MomentIn(id=str(trip.mvi_4964), at_s=41.0, kind="speech"))

    assert (second.selects[0].in_s, second.selects[0].out_s) == (44.0, 48.0)
    assert second.selects[0].reason == "Your crew kept on going."
    assert (first.selects[0].in_s, first.selects[0].out_s) == (40.0, 44.0)
    assert first.selects[0].reason == "The rain came in April."


async def test_a_line_without_a_full_stop_does_not_pull_the_select_back(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The select ran backwards for as long as the line before had no full
    stop. Whisper leaves them off often enough, and "Thank you to every one
    of you." (63.4 s) came back starting at "so that was the hardest part of
    it" (60 s). A line that starts with a capital letter starts a sentence."""
    trip = await road_trip(db)

    result = await select(db, MomentIn(id=str(trip.mvi_4958), at_s=63.4, kind="speech"))

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (63.4, 67.0)
    assert chosen.reason == "Thank you to every one of you."


async def test_a_line_without_a_full_stop_does_not_run_on_into_the_next_sentence(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The same rule the other way: a line asked for that had no full stop
    took the sentence after it as well (70 to 76 s)."""
    trip = await road_trip(db)

    result = await select(db, MomentIn(id=str(trip.mvi_4958), at_s=70.0, kind="speech"))

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (70.0, 73.0)
    assert chosen.reason == "We could not have done it without them"


async def test_a_sentence_over_two_lines_is_still_taken_whole(db: AsyncSession) -> None:  # noqa: F811
    """What the capital-letter rule must not break: a line that ends on a
    comma is not finished, and "I" has a capital wherever it stands."""
    trip = await road_trip(db)

    result = await select(db, MomentIn(id=str(trip.mvi_4958), at_s=83.0, kind="speech"))

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (80.0, 85.0)
    assert chosen.reason == "When we came back in the spring, I could not believe the greens."


# --- the answer says what was taken --------------------------------------------------


async def test_the_answer_gives_the_time_asked_for_beside_the_in_and_out_taken(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The answer had in_s and out_s but not the time that was asked for, or
    the words, so a select that had gone to the wrong sentence could only be
    caught by reading the XML or the transcript again."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4964), at_s=46.0, reason="thanks the crew"),
        MomentIn(id=str(trip.dji_0059), at_s=10.0, kind="visual", reason="visual: crew at work"),
        MomentIn(id=str(trip.dji_0059), in_s=20.0, out_s=24.0, reason="the new tee"),
    )

    bite, shot, given = result.selects
    assert (bite.at_s, bite.in_s, bite.out_s) == (46.0, 44.0, 48.0)
    assert bite.in_s <= bite.at_s < bite.out_s
    [marker] = bite.markers
    assert (marker.at_s, marker.in_s, marker.out_s) == (46.0, 44.0, 48.0)
    assert marker.took == "sentence"
    assert marker.said == "Your crew kept on going."
    assert marker.reason == "thanks the crew"
    assert marker.marker_s == 44.0, "the marker is where the words start"

    # No scene detection on the drone clip: three seconds either side.
    assert (shot.at_s, shot.in_s, shot.out_s) == (10.0, 7.0, 13.0)
    assert (shot.markers[0].took, shot.markers[0].marker_s, shot.markers[0].said) == (
        "shot",
        10.0,
        None,
    )
    # A range given without a time is said to be where it starts.
    assert (given.at_s, given.in_s, given.out_s) == (20.0, 20.0, 24.0)
    assert given.markers[0].took == "range"


async def test_a_moment_with_no_kind_says_whether_it_took_a_sentence_or_a_shot(
    db: AsyncSession,  # noqa: F811
) -> None:
    """With `kind` left out, words at the time give the sentence and silence
    gives the shot. The answer did not say which had happened."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4964), at_s=18.0),
        MomentIn(id=str(trip.mvi_4964), at_s=30.0),
    )

    said, silent = result.selects
    assert (said.markers[0].took, said.in_s, said.out_s) == ("sentence", 16.1, 21.3)
    assert (silent.markers[0].took, silent.in_s, silent.out_s) == ("shot", 27.0, 33.0)


async def test_a_search_selects_the_sentence_that_says_it(db: AsyncSession) -> None:  # noqa: F811
    """A search hit is a whole transcript line, and its time is where the
    line starts. A line of two sentences gave both, beginning with the one
    that did not match. Whether the server ran the search or the search
    page sent the hit it had ticked, the select is the sentence that says
    the query."""
    trip = await road_trip(db)
    ticked = MomentIn(id=str(trip.mvi_4964), at_s=40.0, kind="speech")

    searched = await assemble(db, SelectsRequest(title="Crew", profile=MAC, query="kept on going"))
    sent = await select(db, ticked, query="kept on going")

    for result in (searched, sent):
        [chosen] = result.selects
        assert (chosen.in_s, chosen.out_s) == (44.0, 48.0)
        assert chosen.reason == "Your crew kept on going."
        # The time asked for is the hit's own, 40 s. The answer gave 44 s,
        # the time the hit had been moved to, as the time asked for.
        [marker] = chosen.markers
        assert (chosen.at_s, marker.at_s, marker.marker_s) == (40.0, 40.0, 44.0)

    # With no query to go by, 40 s is a time, and the sentence said then.
    [timed] = (await select(db, ticked)).selects
    assert (timed.at_s, timed.in_s, timed.out_s, timed.reason) == (
        40.0,
        40.0,
        44.0,
        "The rain came in April.",
    )


def test_a_search_hit_whose_words_cannot_be_placed_gives_every_sentence() -> None:
    """The search also matches other forms of a word ("replacing" finds
    "replaced"). Then no sentence holds the word as typed, and the whole
    line is kept, a sentence at a time, as it was before."""
    heard = nle.Segment(40.0, 48.0, "The rain came in April. Your crew kept on going.")

    assert _said_at(heard, ["raining"]) == [40.0, 44.0]
    assert _said_at(heard, ["crew"]) == [44.0]
    assert _said_at(heard, ["rain", "crew"]) == [40.0, 44.0]


async def test_a_moment_with_its_own_reason_is_not_moved_by_the_query(
    db: AsyncSession,  # noqa: F811
) -> None:
    """`query` beside `moments` is there to label the visual ones. It also
    moved a spoken moment the caller had chosen and described: 40 s, "the
    rain in April", came back as 44 to 48 s, "Your crew kept on going.",
    with the caller's comment on it and 44 s given as the time asked for.
    A query with no word of the line in it, or a word of each sentence,
    made it both sentences: two markers carrying the one comment."""
    trip = await road_trip(db)
    own = MomentIn(id=str(trip.mvi_4964), at_s=40.0, reason="the rain in April")
    shot = MomentIn(id=str(trip.dji_0059), at_s=10.0, kind="visual")

    for query in ("crew at work", "irrigation heads", "rain crew"):
        result = await select(db, own, shot, query=query)

        bite, picture = result.selects
        assert (bite.at_s, bite.in_s, bite.out_s) == (40.0, 40.0, 44.0), query
        [marker] = bite.markers
        assert (marker.at_s, marker.marker_s, marker.reason, marker.said) == (
            40.0,
            40.0,
            "the rain in April",
            "The rain came in April.",
        )
        assert picture.reason == f"visual: {query}"
        assert "markers" not in result.note


async def test_a_hit_is_placed_by_the_query_when_its_time_was_rounded(
    db: AsyncSession,  # noqa: F811
) -> None:
    """A hit was put on the sentence that says the query only when its time
    was the line's start to half a millisecond. A search answer gave the
    time to a tenth of a second, so for a line that starts at 40.02 s the
    query did nothing and the line's first sentence was taken. Four line
    starts in five are not whole tenths."""
    trip = await road_trip(db)
    await also_said(
        db, trip.mvi_4958, (40_020, 48_000, "The rain came in April. Your crew kept on going.")
    )

    for at_s in (40.0, 40.02):
        hit = MomentIn(id=str(trip.mvi_4958), at_s=at_s, kind="speech")
        [chosen] = (await select(db, hit, query="kept on going")).selects
        assert (chosen.in_s, chosen.out_s) == (44.01, 48.0), at_s
        assert chosen.reason == "Your crew kept on going."
        assert (chosen.at_s, chosen.markers[0].marker_s) == (at_s, 44.01)

    # With no query the time is a time: the sentence that starts 0.02 s on.
    rounded = MomentIn(id=str(trip.mvi_4958), at_s=40.0, kind="speech")
    [timed] = (await select(db, rounded)).selects
    assert (timed.at_s, timed.in_s, timed.out_s) == (40.0, 40.02, 44.01)
    assert timed.reason == "The rain came in April."


# --- the arithmetic -------------------------------------------------------------------


def _segs(*rows: tuple[float, float, str]) -> list[nle.Segment]:
    return [nle.Segment(a, b, t) for a, b, t in rows]


def test_a_sentence_gets_its_share_of_the_line_by_its_share_of_the_letters() -> None:
    """Until transcripts keep a time for each word, this is the estimate."""
    [short, long] = nle.sentences(_segs((10.0, 20.0, "Yes. We put all of it in by hand.")))

    # 5 of 33 characters, counting the space after the stop.
    assert (short.start_s, short.end_s, short.text) == (10.0, 11.515, "Yes.")
    assert (long.start_s, long.end_s, long.text) == (11.515, 20.0, "We put all of it in by hand.")


def test_a_line_of_one_sentence_is_left_as_it_is() -> None:
    lines = _segs((0.0, 2.0, " So the"), (2.2, 5.0, "mainline went in... and stayed in."))
    assert nle.sentences(lines) == lines


def test_a_full_stop_inside_a_name_does_not_end_a_sentence() -> None:
    """The client is the George E. Ley Co., and courses are called St.
    Something: split at every full stop, a select would start at "Ley"."""
    for text in (
        "The George E. Ley Company put this in.",
        "We played St. Andrews last year.",
        "It was built for the U.S. Open in 2013.",
        "Mr. Lanza came out to hole No. 4 with us.",
        "That was the Ley Co. crew out there.",
    ):
        assert [s.text for s in nle.sentences(_segs((0.0, 5.0, text)))] == [text]

    two = nle.sentences(_segs((0.0, 6.0, 'He said "Thank you." Then he left. 300 heads were in.')))
    assert [s.text for s in two] == ['He said "Thank you."', "Then he left.", "300 heads were in."]


def test_the_line_that_started_last_is_the_one_being_said() -> None:
    lines = _segs((12.0, 16.4, "one."), (16.1, 21.3, "two."), (30.0, 32.0, "three."))

    assert nle.spoken_at(lines, 16.0) == 0
    assert nle.spoken_at(lines, 16.1) == 1
    assert nle.spoken_at(lines, 16.3) == 1
    # In a silence: the next line, if it starts within a second.
    assert nle.spoken_at(lines, 29.2) == 2
    assert nle.spoken_at(lines, 25.0) is None


def test_a_capital_starts_a_sentence_unless_the_line_before_carries_on() -> None:
    def span(*rows: tuple[float, float, str], hit: int) -> tuple[float, float]:
        return nle.speech_span(_segs(*rows), hit)[:2]

    # No full stop, then a capital: two sentences.
    assert span((0, 3, "and that was that"), (3.2, 6, "Brian ran the crew."), hit=1) == (3.2, 6)
    # A comma, a dash, a word no sentence ends on, or "I": one sentence.
    assert span((0, 3, "When we got there,"), (3.2, 6, "Brian ran the crew."), hit=1) == (0, 6)
    assert span((0, 3, "what we did here at"), (3.2, 6, "Coatesville was new."), hit=1) == (0, 6)
    assert span((0, 3, "We could not thank the"), (3.2, 6, "GELCO crew enough."), hit=0) == (0, 6)
    assert span((0, 3, "and the crew -"), (3.2, 6, "Brian's crew - was done."), hit=1) == (0, 6)
    assert span((0, 3, "and that is when"), (3.2, 6, "I'd seen enough."), hit=1) == (0, 6)
    assert span((0, 3, "and that is when"), (3.2, 6, "It rained."), hit=1) == (3.2, 6)
    # Lower case carries on, as it always did.
    assert span((0, 3, "The mainline was the first thing"), (3.2, 6, "we replaced."), hit=1) == (
        0,
        6,
    )


def test_a_sentence_longer_than_the_cap_is_cut_around_the_moment_asked_for() -> None:
    """Cut from its start, a forty-second sentence asked for at 35 s gave
    0 to 20 s: a select that did not hold the moment it was made for."""
    breath = _segs((0.0, 40.0, "and the pipe went on and on"))

    assert nle.speech_span(breath, 0, max_s=20.0)[:2] == (0.0, 20.0)
    assert nle.speech_span(breath, 0, max_s=20.0, at_s=12.0)[:2] == (0.0, 20.0)
    assert nle.speech_span(breath, 0, max_s=20.0, at_s=25.0)[:2] == (15.0, 35.0)
    assert nle.speech_span(breath, 0, max_s=20.0, at_s=39.0)[:2] == (20.0, 40.0)


# --- a time that was rounded on its way here ----------------------------------------


def test_a_time_just_before_a_line_starts_means_that_line() -> None:
    """A search answer printed a hit's time to a tenth of a second, so a
    line that starts at 16.14 s was handed back as 16.1 s. That is 40 ms
    inside the line before, and the line before was taken: the Dec 10 bug
    again, for two line starts in five. A time up to 0.05 s before a line
    starts now means that line."""
    lines = _segs(
        (12.0, 16.14, "We started on the back nine in March."),
        (16.14, 21.3, "Your crew was out there every single morning."),
    )

    assert nle.spoken_at(lines, 16.1) == 1
    assert nle.spoken_at(lines, 16.14) == 1
    # Further back than rounding to a tenth can put it: the line being said.
    assert nle.spoken_at(lines, 16.08) == 0
    assert nle.spoken_at(lines, 14.0) == 0
    # 16.15 prints as 16.1 too, and as floats the two are 49.99… ms apart.
    assert nle.spoken_at(_segs((12.0, 16.15, "one."), (16.15, 21.3, "two.")), 16.1) == 1
    # Where lines overlap, a tenth of a second before the later one is still
    # the earlier one, as it was.
    overlap = _segs((12.0, 16.4, "one."), (16.1, 21.3, "two."), (30.0, 32.0, "three."))
    assert nle.spoken_at(overlap, 16.0) == 0
    assert nle.spoken_at(overlap, 16.06) == 1


def test_a_time_that_is_a_lines_own_start_is_that_line() -> None:
    """The allowance is for a time that was rounded. A time that is a
    line's start to the millisecond was not, however short the line."""
    lines = _segs((10.0, 10.03, "Yes."), (10.03, 14.0, "We put all of it in by hand."))

    assert nle.spoken_at(lines, 10.0) == 0
    assert nle.spoken_at(lines, 10.03) == 1
    assert nle.spoken_at(lines, 10.01) == 1


# --- where a sentence starts and ends, again ----------------------------------------


def _taken(*rows: tuple[float, float, str], at: float) -> tuple[float, float, str]:
    """What a spoken moment at `at` takes from a transcript of `rows`."""
    pieces = nle.sentences(_segs(*rows))
    hit = nle.spoken_at(pieces, at)
    assert hit is not None
    return nle.speech_span(pieces, hit, at_s=at)


def test_a_name_at_the_head_of_a_line_does_not_cut_the_sentence_in_half() -> None:
    """A capital at the head of a line read as a new sentence unless the
    line before ended on one of fourteen words, and "to", "with" and "for"
    were not among them. Those are the words that come before a person, a
    company or a course, so "I just want to say thank you to" / "Brian and
    the whole crew." came back as one half or the other."""
    for before, after, whole in (
        ("I just want to say thank you to", "Brian and the whole crew.", "thank you to Brian"),
        ("We have worked with", "GELCO for twenty years.", "worked with GELCO"),
        ("It could not have gone better for", "Lehigh Country Club.", "better for Lehigh"),
        ("That water all comes from", "Coatesville itself.", "from Coatesville"),
        ("Every bit of it was dug by", "Antonio and his crew.", "by Antonio"),
        ("Nobody worked harder than", "Corey that week.", "than Corey"),
    ):
        for at in (10.5, 13.0):
            start, end, text = _taken((10.0, 12.0, before), (12.1, 15.0, after), at=at)
            assert (start, end) == (10.0, 15.0), (before, at)
            assert whole in text


def test_a_word_the_transcript_writes_with_a_capital_mid_line_is_a_name() -> None:
    """The transcript's own evidence. "in" ends sentences often enough that
    a capital after it still starts one, unless the word with the capital
    is one this transcript also writes with a capital in the middle of a
    line: then it is a name, and a name does not start a sentence."""
    job = ((10.0, 12.0, "The first job we did in"), (12.1, 15.0, "Coatesville was the mainline."))
    elsewhere = (20.0, 24.0, "We were out at Coatesville all summer.")
    months = (
        (30.0, 32.0, "We started on the back nine in"),
        (32.1, 35.0, "March and finished in May."),
        (40.0, 44.0, "It rained all through March that year."),
    )

    for at in (10.5, 13.0):
        assert _taken(*job, elsewhere, at=at) == (
            10.0,
            15.0,
            "The first job we did in Coatesville was the mainline.",
        )
    for at in (30.5, 33.0):
        assert _taken(*months, at=at)[:2] == (30.0, 35.0)

    # What it must not undo. A word seen only at the head of lines, or only
    # after a full stop, is no name: these still start a sentence.
    thanks = (
        (60.0, 63.2, "so that was the hardest part of it"),
        (63.4, 67.0, "Thank you to every one of you."),
        (70.0, 74.0, "And I said to Brian. Thank you for that."),
        (80.0, 84.0, 'He said "Thank you" and he meant it.'),
    )
    assert _taken(*thanks, at=64.0)[:2] == (63.4, 67.0)
    assert _taken(*thanks, at=61.0)[:2] == (60.0, 63.2)
    # "I" has a capital everywhere, so seeing it mid-line proves nothing new.
    assert nle.names_said(_segs((0.0, 4.0, "Then I said I'd ask Brian and Mr. Lanza."))) == {
        "Brian"
    }


def test_no_and_i_before_a_full_stop_end_the_sentence() -> None:
    """The word "no" was read as "No. 4" and any single letter as an
    initial, so "I said no. Thank you to the whole crew." was one piece,
    and a moment in the thanks came back starting at "I said no"."""
    for text, first, second in (
        ("I said no. Thank you to the whole crew.", "I said no.", "Thank you to the whole crew."),
        (
            "It was just Brian and I. Your crew did the rest.",
            "It was just Brian and I.",
            "Your crew did the rest.",
        ),
        ("That was plan B. Your crew did the rest.", "That was plan B.", "Your crew did the rest."),
        ("No. We never had to ask twice.", "No.", "We never had to ask twice."),
    ):
        assert [s.text for s in nle.sentences(_segs((10.0, 16.0, text)))] == [first, second]
        assert _taken((10.0, 16.0, text), at=15.0)[2] == second

    # A number after "No." and an initial inside or at the head of a name
    # are still part of their sentence.
    for text in (
        "Mr. Lanza came out to hole No. 4 with us.",
        "No. 4 was the hardest hole on the course.",
        "The George E. Ley Company put this in.",
        "J. Smith said it would take a year.",
        "Then Dr. J. Smith said it would take a year.",
    ):
        assert [s.text for s in nle.sentences(_segs((0.0, 5.0, text)))] == [text]


def test_trailing_off_before_i_or_after_and_is_not_the_end_of_a_sentence() -> None:
    """An ellipsis with a capital after it always ended a sentence, so "So...
    I think the crew did a great job out there." asked for at its start (the
    time a search gives) came back as "So..." alone, 0.7 s long."""
    for text in (
        "So... I think the crew did a great job out there.",
        "We started in March and... Brian came out the next week.",
        "And then… I said thank you to every one of them.",
        "So.. I'd say the crew did a great job.",
    ):
        assert [s.text for s in nle.sentences(_segs((10.0, 16.0, text)))] == [text]
        assert _taken((10.0, 16.0, text), at=10.0) == (10.0, 16.0, text)

    # A thought that stops, and a new one: still two sentences.
    stopped = nle.sentences(_segs((10.0, 16.0, "He stopped... Then the rain came.")))
    assert [s.text for s in stopped] == ["He stopped...", "Then the rain came."]
    # A question that trails off has still ended.
    asked = nle.sentences(_segs((10.0, 16.0, "Who did all this?... I know who.")))
    assert [s.text for s in asked] == ["Who did all this?...", "I know who."]
    lines = _segs((0.0, 2.0, " So the"), (2.2, 5.0, "mainline went in... and stayed in."))
    assert nle.sentences(lines) == lines
