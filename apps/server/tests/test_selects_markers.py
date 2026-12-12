"""Every moment in a select keeps its own marker (nle/selects.py, nle/fcp7.py).

Moments of one clip that would overlap once they have handles are one piece
of the Selects sequence. That piece had one marker, on one of the moments,
with every reason strung together in its comment ("Chris thanks the crew /
Chris on the new tees"), and the other moments were not marked at all. Each
moment now has the marker it would have had alone: its own frame, name and
comment, in the bin and on the sequence.

The clips are the ones test_selects_sentences.py makes: two 29.97
interviews, DJI_0059 at 59.94 with its frames counted, and an export whose
sound outlasts its picture.
"""

import xml.etree.ElementTree as ET

from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db  # noqa: F401 - fixture
from test_selects_sentences import road_trip, select

from framefound.api.v1.selects import MomentIn
from framefound.nle.fcp7 import Clip, Cut, Marker, build_sequence

Mark = tuple[str, str, int]  # name, comment, frame


def _parse(xml: str) -> ET.Element:
    return ET.fromstring(xml)  # noqa: S314 - our own output


def _marks(element: ET.Element) -> list[Mark]:
    return [
        (m.findtext("name") or "", m.findtext("comment") or "", int(m.findtext("in") or -1))
        for m in element.findall("marker")
    ]


def _bin_clips(root: ET.Element) -> list[ET.Element]:
    return root.findall("./project/children/bin/children/clip")


def _pieces(root: ET.Element, track: str = "video") -> list[ET.Element]:
    return root.findall(f"./project/children/sequence/media/{track}/track/clipitem")


def _rate(element: ET.Element | None) -> tuple[str, str]:
    assert element is not None
    return element.findtext("rate/timebase") or "", element.findtext("rate/ntsc") or ""


def _numbers(item: ET.Element, *keys: str) -> tuple[int, ...]:
    return tuple(int(item.findtext(key) or 0) for key in keys)


# --- moments that become one select ----------------------------------------------


async def test_two_moments_that_merge_keep_a_marker_each(db: AsyncSession) -> None:  # noqa: F811
    """Two moments 1.5 s apart overlap once each has a second of handle. The
    one select had a single marker at 20 s whose comment was "Chris thanks
    the crew / Chris on the new tees", and nothing marked 23.5 s."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4964), in_s=20.0, out_s=22.0, reason="Chris thanks the crew"),
        MomentIn(id=str(trip.mvi_4964), in_s=23.5, out_s=26.0, reason="Chris on the new tees"),
    )

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (20.0, 26.0)
    expected = [
        # 20 s and 23.5 s in 29.97 frames.
        ("Coatesville 2026-12-10 – Chris thanks the crew", "Chris thanks the crew", 599),
        ("Coatesville 2026-12-10 – Chris on the new tees", "Chris on the new tees", 704),
    ]
    root = _parse(result.xml)
    [clip] = _bin_clips(root)
    assert _marks(clip) == expected
    [piece] = _pieces(root)
    assert _marks(piece) == expected
    # Both lie inside the piece, which runs from 19 s to 27 s.
    assert _numbers(piece, "in", "out") == (569, 808)
    # The sound is cut with the picture and carries the same markers.
    assert [_marks(sound) for sound in _pieces(root, "audio")] == [expected, expected]

    # The select is still named for all of it; the markers are listed apart.
    assert chosen.reason == "Chris thanks the crew / Chris on the new tees"
    assert [(m.at_s, m.in_s, m.out_s, m.reason) for m in chosen.markers] == [
        (20.0, 20.0, 22.0, "Chris thanks the crew"),
        (23.5, 23.5, 26.0, "Chris on the new tees"),
    ]
    # Two moments went in and one select came out: the note says why.
    assert "2 markers: moments of one clip that would overlap share a select" in result.note


async def test_three_sentences_in_one_select_are_marked_where_each_starts(
    db: AsyncSession,  # noqa: F811
) -> None:
    """Three soundbites close enough to be one piece, asked for out of
    order. The one marker went on whichever was asked for first, with all
    three sentences in its comment."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4958), at_s=73.2, kind="speech"),
        MomentIn(id=str(trip.mvi_4958), at_s=63.4, kind="speech"),
        MomentIn(id=str(trip.mvi_4958), at_s=70.0, kind="speech"),
        handles_s=2.0,
    )

    [chosen] = result.selects
    root = _parse(result.xml)
    comments_and_frames = [
        ("Thank you to every one of you.", 1900),  # 63.4 s
        ("We could not have done it without them", 2097),  # 70 s
        ("Next year we start on the front nine.", 2193),  # 73.2 s
    ]
    for marked in (_bin_clips(root)[0], _pieces(root)[0]):
        assert [(comment, frame) for _, comment, frame in _marks(marked)] == comments_and_frames
    assert [name for name, _, _ in _marks(_pieces(root)[0])] == [
        "Coatesville 2026-12-10 – Thank you to every one of…",
        "Coatesville 2026-12-10 – We could not have done it…",
        "Coatesville 2026-12-10 – Next year we start on the…",
    ]
    assert (chosen.at_s, chosen.in_s, chosen.out_s) == (63.4, 63.4, 76.0)
    assert [(m.at_s, m.in_s, m.out_s, m.took) for m in chosen.markers] == [
        (63.4, 63.4, 67.0, "sentence"),
        (70.0, 70.0, 73.0, "sentence"),
        (73.2, 73.2, 76.0, "sentence"),
    ]


async def test_markers_on_a_merged_59_94_select_are_in_29_97_frames(
    db: AsyncSession,  # noqa: F811
) -> None:
    """A 59.94 clip is cut and marked in 29.97 frames, the rate its clip and
    clipitem declare. Two moments of DJI_0059 had one marker between them."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.dji_0059), in_s=4.0, out_s=6.0, reason="crew seaming sod"),
        MomentIn(id=str(trip.dji_0059), in_s=7.5, out_s=10.0, reason="roller on the new tee"),
    )

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (4.0, 10.0)
    root = _parse(result.xml)
    [clip], [piece] = _bin_clips(root), _pieces(root)
    assert _rate(clip) == _rate(piece) == ("30", "TRUE")
    # 4 s and 7.5 s: 119 and 224 at 29.97, not the 239 and 449 of 59.94.
    for marked in (clip, piece):
        assert [(comment, frame) for _, comment, frame in _marks(marked)] == [
            ("crew seaming sod", 119),
            ("roller on the new tee", 224),
        ]
    assert _numbers(piece, "start", "end", "in", "out") == (0, 239, 89, 328)


async def test_merging_does_not_change_any_marker(db: AsyncSession) -> None:  # noqa: F811
    """What "its own marker" means: whatever a moment is marked with when it
    is selected alone, it is marked with when it shares a select."""
    trip = await road_trip(db)
    moments = [
        MomentIn(id=str(trip.mvi_4958), at_s=64.0, kind="speech", reason="thanks, to the crew"),
        MomentIn(id=str(trip.mvi_4958), at_s=66.5, kind="visual", reason="visual: he laughs"),
        MomentIn(id=str(trip.mvi_4958), in_s=68.0, out_s=71.0, at_s=69.25, reason="the pause"),
    ]

    alone: list[Mark] = []
    for moment in moments:
        root = _parse((await select(db, moment)).xml)
        alone += _marks(_pieces(root)[0])
    together = await select(db, *moments)

    assert len(together.selects) == 1
    root = _parse(together.xml)
    assert _marks(_pieces(root)[0]) == _marks(_bin_clips(root)[0]) == alone
    assert [frame for _, _, frame in alone] == [1900, 1993, 2075]  # 63.4 s, 66.5 s, 69.25 s


async def test_a_sentence_asked_for_twice_is_marked_once(db: AsyncSession) -> None:  # noqa: F811
    """Two hits in one sentence are the same sentence. It should not gain a
    second marker on the same frame for being found twice."""
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4964), at_s=16.5, kind="speech"),
        MomentIn(id=str(trip.mvi_4964), at_s=20.0, kind="speech"),
    )

    [chosen] = result.selects
    root = _parse(result.xml)
    once = [("Your crew was out there every single morning.", 482)]  # 16.1 s
    for marked in (_bin_clips(root)[0], _pieces(root)[0]):
        assert [(comment, frame) for _, comment, frame in _marks(marked)] == once
    assert len(chosen.markers) == 1
    assert chosen.reason == "Your crew was out there every single morning."


async def test_moments_too_far_apart_to_merge_are_marked_as_before(
    db: AsyncSession,  # noqa: F811
) -> None:
    trip = await road_trip(db)

    result = await select(
        db,
        MomentIn(id=str(trip.mvi_4964), in_s=20.0, out_s=22.0, reason="first"),
        MomentIn(id=str(trip.mvi_4964), in_s=60.0, out_s=62.0, reason="second"),
    )

    assert [len(s.markers) for s in result.selects] == [1, 1]
    assert "markers" not in result.note
    root = _parse(result.xml)
    [clip] = _bin_clips(root)
    assert [(comment, frame) for _, comment, frame in _marks(clip)] == [
        ("first", 599),
        ("second", 1798),
    ]
    assert [[c for _, c, _ in _marks(piece)] for piece in _pieces(root)] == [["first"], ["second"]]


# --- the writer ----------------------------------------------------------------------


def _interview() -> Clip:
    return Clip(name="MVI_4964.MP4", path="/Volumes/GELCO/MVI_4964.MP4", duration_s=95.0, fps=29.97)


def test_a_cut_carries_its_note_and_any_number_of_markers() -> None:
    """A cut held one marker: its note. The note, its time and its name work
    as they did, and further markers follow it."""
    cut = Cut(
        _interview(),
        4.0,
        14.0,
        note="the note",
        marker_s=5.0,
        marker_name="Named",
        markers=[Marker("Second", 6.0, "second comment"), Marker("Third", 12.0, "third comment")],
    )
    plain = Cut(_interview(), 4.0, 14.0, note="the note", marker_s=5.0, marker_name="Named")

    [item] = _parse(build_sequence("T", [cut])).findall("./sequence/media/video/track/clipitem")
    [was] = _parse(build_sequence("T", [plain])).findall("./sequence/media/video/track/clipitem")

    assert _marks(was) == [("Named", "the note", 149)]
    assert _marks(item) == [
        ("Named", "the note", 149),
        ("Second", "second comment", 179),
        ("Third", "third comment", 359),
    ]


def test_markers_stay_inside_the_cut_and_a_still_is_marked_on_its_picture() -> None:
    """A marker a frame outside the cut after rounding would not show on
    the timeline; a still has only the one picture to mark."""
    early_and_late = [Marker("Before", 3.99, "a"), Marker("After", 14.0, "b")]
    video = Cut(_interview(), 4.0, 14.0, markers=early_and_late)
    photo = Clip(name="IMG_0007.JPG", path="/Volumes/GELCO/IMG_0007.JPG", has_audio=False)
    still = Cut(photo, 0.0, 4.0, is_still=True, markers=[Marker("Tee", 0.0, "tag: tee")])

    first, second = _parse(build_sequence("T", [video, still])).findall(
        "./sequence/media/video/track/clipitem"
    )

    assert _numbers(first, "in", "out") == (119, 418)
    assert [frame for _, _, frame in _marks(first)] == [119, 417]
    assert _marks(second) == [("Tee", "tag: tee", 0)]


# --- high frame rates and counted frames, through the selects builder -----------------


async def test_a_select_of_dji_0059_is_cut_at_29_97_with_only_its_file_at_60(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The Drone Add-ons selects of 2026-12-10: a timebase-60 sequence of
    timebase-60 clipitems (in 239, out 838 for 4 to 14 s), which Premiere
    imported at twice the length and which was rewritten by hand. The hand
    fix has the sequence, the clipitem and the bin's clip at 30 NTSC with in
    and out in 29.97 frames, and the file alone at 60 with the frames it
    really holds."""
    trip = await road_trip(db)
    moment = MomentIn(
        id=str(trip.dji_0059), in_s=4.0, out_s=14.0, kind="visual", reason="visual: crew at work"
    )

    exact = await select(db, moment, handles_s=0)
    handled = await select(db, moment)

    for result in (exact, handled):
        assert (result.selects[0].in_s, result.selects[0].out_s) == (4.0, 14.0)
        root = _parse(result.xml)
        sequence = root.find("./project/children/sequence")
        assert _rate(sequence) == ("30", "TRUE")
        assert _rate(root.find(".//sequence/media/video/format/samplecharacteristics")) == (
            "30",
            "TRUE",
        )
        [clip], [piece] = _bin_clips(root), _pieces(root)
        assert _rate(clip) == _rate(piece) == ("30", "TRUE")
        # 1802 frames of 59.94 are 901 of 29.97.
        assert clip.findtext("duration") == piece.findtext("duration") == "901"
        # The file is defined once, in the bin, at its own rate and length.
        assert _rate(clip.find("file")) == ("60", "TRUE")
        assert clip.findtext("file/duration") == "1802"
        assert clip.findtext("file/media/video/duration") == "1802"
        assert len(root.findall(".//file/pathurl")) == 1
        assert root.findtext(".//file/pathurl") == (
            "file://localhost/Volumes/GELCO/Coatesville/2026/Drone/DJI_0059.MP4"
        )
        # The marker is on 4 s in 29.97 frames, in the bin and on the piece.
        assert [frame for _, _, frame in _marks(clip) + _marks(piece)] == [119, 119]
        assert piece.find("sourcetrack") is None and not _pieces(root, "audio")  # no sound

    # Ten seconds exactly: 4 s is frame 119 and the piece is 299 frames long.
    [piece] = _pieces(_parse(exact.xml))
    assert _numbers(piece, "start", "end", "in", "out") == (0, 299, 119, 418)
    # With the builder's second of handle either side: 3 s to 15 s.
    [piece] = _pieces(_parse(handled.xml))
    assert _numbers(piece, "start", "end", "in", "out") == (0, 359, 89, 448)


async def test_a_select_run_to_the_end_stops_on_the_last_real_frame(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The builder did not pass on the file's counted frames, so a select to
    the end of an export whose sound runs past its picture was written with
    out 902 against a file of 902 frames, two past the last one there is.
    The answer said it ran to 30.1 s."""
    trip = await road_trip(db)

    result = await select(
        db, MomentIn(id=str(trip.quick_30), in_s=25.0, out_s=31.0, reason="the closing shot")
    )

    [chosen] = result.selects
    assert (chosen.in_s, chosen.out_s) == (25.0, 30.03)  # 900 frames of 29.97
    root = _parse(result.xml)
    [clip], [piece] = _bin_clips(root), _pieces(root)
    assert clip.findtext("file/duration") == "900"
    assert _numbers(piece, "in", "out") == (719, 900)
