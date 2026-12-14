"""A library's glossary: hints for the recogniser and known mis-hearings put
right (media/glossary.py), and the names found to start one with
(media/glossary_seed.py)."""

import pytest

from framefound.media import glossary, glossary_seed
from framefound.media.glossary import BadGlossary, Entry

GELCO = glossary.checked(glossary_seed.kept("GELCO"))


def test_a_company_name_heard_three_ways_is_spelled_one_way() -> None:
    for heard in (
        "We are the George Eli Company.",
        "we are the george e. lee company.",
        "We are the George E Lay Company.",
    ):
        text, changes = glossary.fix(heard, GELCO)
        assert text.endswith("the George E. Ley Company.")
        assert len(changes) == 1


def test_names_are_put_right_inside_a_sentence_and_before_an_apostrophe() -> None:
    text, changes = glossary.fix("Ask Cory, or Andrew Malik's crew at gelco.", GELCO)
    assert text == "Ask Corey, or Andrew Mallick's crew at GELCO."
    assert [(c.heard, c.term) for c in changes] == [
        ("Cory", "Corey"),
        ("Andrew Malik", "Andrew Mallick"),
        ("gelco", "GELCO"),
    ]


def test_only_whole_words_match() -> None:
    assert glossary.fix("An accordion and a Maliki scholar.", GELCO) == (
        "An accordion and a Maliki scholar.",
        [],
    )


def test_text_already_right_reports_no_change() -> None:
    right = "Brian Ley and Corey at the George E. Ley Co. yard."
    assert glossary.fix(right, GELCO) == (right, [])


def test_a_plain_one_word_name_is_not_capitalised_wherever_the_word_appears() -> None:
    assert glossary.fix("the junior crew", GELCO) == ("the junior crew", [])


def test_a_term_ending_in_a_full_stop_does_not_double_the_sentence_end() -> None:
    text, _ = glossary.fix("He works for George Eli Co.", GELCO)
    assert text == "He works for George E. Ley Co."
    text, _ = glossary.fix("Ask Cory.", GELCO)
    assert text == "Ask Corey."


def test_hints_are_the_terms_in_order_and_stop_before_they_are_too_long() -> None:
    assert glossary.hints([Entry("GELCO"), Entry("Brian Ley", ("Brian Lee",))]) == (
        "GELCO, Brian Ley"
    )
    assert glossary.hints([]) is None
    many = [Entry(f"Name Number {n:03d}") for n in range(200)]
    line = glossary.hints(many)
    assert line is not None and len(line) <= glossary.HINT_CHARS
    assert line.startswith("Name Number 000, Name Number 001")


def test_the_page_form_round_trips() -> None:
    typed = "Mallick = Malik, Mallik\nGELCO\n\n  Brian Ley =  Brian Lee "
    saved = glossary.from_lines(typed)
    assert saved == [
        Entry("Mallick", ("Malik", "Mallik")),
        Entry("GELCO"),
        Entry("Brian Ley", ("Brian Lee",)),
    ]
    assert glossary.as_lines(saved) == "Mallick = Malik, Mallik\nGELCO\nBrian Ley = Brian Lee"


def test_a_repeated_term_is_merged() -> None:
    assert glossary.checked(
        [{"term": "Corey", "heard_as": ["Cory"]}, {"term": "corey", "heard_as": ["Kory", "Cory"]}]
    ) == [Entry("Corey", ("Cory", "Kory"))]


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ([{"term": " "}], "needs a term"),
        ([{"term": "x" * 81}], "too long"),
        ([{"term": "Ley", "heard_as": ["Lee"]}, {"term": "Leigh", "heard_as": ["Lee"]}], "both"),
        ([{"term": "Ley", "heard_as": ["Lee"]}, {"term": "Lee"}], "term of its own"),
        ([{"term": "Ley", "heard_as": "Lee"}], "must be a list"),
    ],
)
def test_an_entry_that_cannot_be_kept_says_why(raw: list, why: str) -> None:
    with pytest.raises(BadGlossary, match=why):
        glossary.checked(raw)


def test_a_stored_glossary_that_no_longer_parses_is_read_as_far_as_it_goes() -> None:
    assert glossary.entries([{"term": "GELCO"}, "junk", {"heard_as": ["x"]}, None]) == [
        Entry("GELCO")
    ]
    assert glossary.entries(None) == []


def test_the_kept_list_is_by_library_name_and_is_a_valid_glossary() -> None:
    assert glossary_seed.kept("Auctions") == []
    terms = {e.term for e in glossary_seed.kept("gelco 2026")}
    assert {"George E. Ley Company", "GELCO", "Brian Ley", "Corey", "Joel Brown"} <= terms


def test_lower_third_graphics_give_names() -> None:
    paths = [
        "2026/Job/Graphics/LT_Brian_Ley.png",
        "Graphics/lt-Jim Lanza.PNG",
        "Graphics/LT_Brian_Ley.png",
        "Graphics/Logo.png",
        "Other/LT_Not_Here.png",
        "Graphics/LT_Tom_Campbell.psd",
    ]
    assert glossary_seed.lower_third_names(paths) == ["Brian Ley", "Jim Lanza"]


def test_folders_give_names_without_their_dates() -> None:
    paths = [
        "Courses/2026-12-10 Pine Valley/A/clip.mp4",
        "Courses/Merion_East/clip.mp4",
        "Courses/2026-12-11/clip.mp4",
        "Courses/readme.txt",
        "Elsewhere/Oakmont/clip.mp4",
    ]
    assert glossary_seed.folder_names(paths, "Courses") == ["Merion East", "Pine Valley"]
    assert glossary_seed.folder_names(paths, "") == ["Courses", "Elsewhere"]


def test_found_names_are_added_without_touching_what_is_there() -> None:
    mine = [Entry("Corey", ()), Entry("Mallick", ("Malik",))]
    whole, added = glossary_seed.merged(
        mine, [Entry("Corey", ("Cory",)), Entry("GELCO", ("Gelko",)), Entry("Malik")]
    )
    assert added == [Entry("GELCO", ("Gelko",))]
    assert whole == [*mine, Entry("GELCO", ("Gelko",))]


def test_an_entry_can_say_how_the_name_is_said_and_the_line_carries_it() -> None:
    found = glossary.from_lines(
        "Ley = Lee, Lay | say: Lay\nGELCO | Say:  JEL-koh \nMallick = Malik"
    )
    assert [(e.term, e.heard_as, e.say_as) for e in found] == [
        ("Ley", ("Lee", "Lay"), "Lay"),
        ("GELCO", (), "JEL-koh"),
        ("Mallick", ("Malik",), ""),
    ]
    assert glossary.as_lines(found) == (
        "Ley = Lee, Lay | say: Lay\nGELCO | say: JEL-koh\nMallick = Malik"
    )
    # Through storage and back, and an entry without one is stored as before.
    stored = [e.stored() for e in found]
    assert stored[2] == {"term": "Mallick", "heard_as": ["Malik"]}
    assert glossary.entries(stored) == found
    # Saying a term twice keeps the way of saying it.
    merged = glossary.checked(
        [{"term": "Ley", "say_as": "Lay"}, {"term": "ley", "heard_as": ["Lee"]}]
    )
    assert merged == [glossary.Entry("Ley", ("Lee",), "Lay")]


@pytest.mark.parametrize(
    "line",
    ["Ley | Lay", "Ley | say: L=y", "Ley | say: Lay, Lee", "Ley | say: " + "a" * 81],
)
def test_a_way_of_saying_that_cannot_be_kept_is_refused_in_words(line: str) -> None:
    with pytest.raises(glossary.BadGlossary):
        glossary.from_lines(line)


def test_spoken_replaces_whole_names_longest_first_and_leaves_the_rest() -> None:
    names = glossary.from_lines("Ley | say: Lay\nBrian Ley | say: Bryan Lay\nMallick = Malik")
    text, changes = glossary.spoken("Brian  Ley, LEY and Leyland; Malik and Mallick.", names)
    assert text == "Bryan Lay, Lay and Leyland; Malik and Mallick."
    assert [(c.heard, c.term) for c in changes] == [("Brian  Ley", "Bryan Lay"), ("LEY", "Lay")]
    assert glossary.spoken("Nothing here.", names) == ("Nothing here.", [])
    assert glossary.spoken("Ley", []) == ("Ley", [])


def test_a_name_ending_in_a_full_stop_does_not_take_the_end_of_the_sentence_with_it() -> None:
    names = glossary.from_lines("George E. Ley Co. | say: George E Lay Company\nSt. | say: Saint")
    said = glossary.spoken(
        "He works at George E. Ley Co. They built it. George E. Ley Co. built this too, "
        "said George E. Ley Co.",
        names,
    )[0]
    assert said == (
        "He works at George E Lay Company. They built it. George E Lay Company built this "
        "too, said George E Lay Company."
    )
    # Before a small letter the stop was the abbreviation's own and goes.
    assert glossary.spoken("On St. mary's road.", names)[0] == "On Saint mary's road."
    # Before a capital it cannot be told from the end of a sentence, and is
    # kept. A title is given its way out by a longer entry, taken first.
    assert glossary.spoken("On St. Mary's Road.", names)[0] == "On Saint. Mary's Road."
    longer = glossary.from_lines("St. | say: Saint\nSt. Mary's | say: Saint Mary's")
    assert glossary.spoken("On St. Mary's Road.", longer)[0] == "On Saint Mary's Road."
    # A respelling that ends in its own stop is left alone.
    stopped = glossary.from_lines("Co. | say: Company.")
    assert glossary.spoken("The Co. They left.", stopped)[0] == "The Company. They left."
