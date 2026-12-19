"""Quotes: whole sentences to choose from, with where to cut.

- **A sentence, not a cue:** a line holding two sentences gives two.
- **The cut points stored on the line are the in and out.**
- **The most words of the query first,** a better soundbite among equals.
- **Said by** finds only lines somebody named, and says so when none are.
- **A digest** counts what is said and by whom and picks by rule.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_mcp import _text, connect, env, serving  # noqa: F401  (env is a fixture)

from framefound.db.models import Asset, Library, Person, Transcript, TranscriptSegment
from framefound.media import quotes
from framefound.media.quotes import worth

pytest.importorskip("mcp.server.mcpserver")

SAID = [
    # start, end, text, cut_in, cut_out, lufs, speaker
    # fmt: off
    (
        0,
        6_000,
        "We are the George E. Ley Company. We have been here since 1946.",
        -200,
        6_300,
        -19.0,
        "b",
    ),
    (
        8_000,
        14_000,
        "Um, my grandfather started with one truck and a borrowed trailer.",
        7_700,
        14_250,
        -21.0,
        "b",
    ),
    (16_000, 19_000, "How many crews do you run now?", 15_800, 19_200, -30.0, None),
    (
        20_000,
        27_000,
        "Corey runs four crews out of this yard, and a fifth in the spring.",
        19_800,
        27_300,
        -20.0,
        "c",
    ),
    (28_000, 28_600, "Yeah.", None, None, None, "c"),
    # fmt: on
]


async def _interview(env: dict) -> dict:  # noqa: F811
    async with env["factory"]() as db:
        library = (await db.execute(select(Library).where(Library.name == "Intel"))).scalar_one()
        people = {
            "b": Person(name="Brian Ley", slug="brian-ley"),
            "c": Person(name="Corey", slug="corey"),
        }
        db.add_all(people.values())
        asset = Asset(
            library_id=library.id,
            relative_path="GELCO/2026/Interviews/MVI_5249.MP4",
            filename="MVI_5249.MP4",
            extension="mp4",
            media_type="video",
            size_bytes=10,
            mtime=datetime(2026, 12, 10, tzinfo=UTC),
            duration_s=30.0,
        )
        db.add(asset)
        await db.flush()
        transcript = Transcript(
            asset_id=asset.id, language="en", model_name="fake", segment_count=len(SAID)
        )
        db.add(transcript)
        await db.flush()
        for start, end, text, cut_in, cut_out, lufs, who in SAID:
            db.add(
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=start,
                    end_ms=end,
                    text=text,
                    cut_in_ms=max(cut_in, 0) if cut_in is not None else None,
                    cut_out_ms=cut_out,
                    loudness_lufs=lufs,
                    speaker_person_id=people[who].id if who else None,
                    speaker_state="confirmed" if who else None,
                )
            )
        await db.commit()
        return {"asset": asset.id, "brian": people["b"].id}


# ----------------------------------------------------------------- the rule


def test_a_whole_sentence_of_soundbite_length_is_worth_most() -> None:
    whole = worth("We have been here since 1946, and we are not going anywhere soon.", 6.0)
    assert whole > worth("Um, we have been here since 1946, and we are not going anywhere.", 6.0)
    assert whole > worth("we have been here since 1946 and we are not going anywhere", 6.0)
    assert whole > worth("Yeah, that's right.", 2.0)


def test_a_line_too_short_or_too_long_is_worth_nothing() -> None:
    assert worth("Yeah.", 0.6) == 0.0
    assert worth("We have been here since 1946.", 40.0) == 0.0


# ------------------------------------------------------------ on a transcript


async def test_a_line_holding_two_sentences_gives_two(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with env["factory"]() as db:
        found = await quotes.find(db, "1946")

    assert [q.text for q in found] == ["We have been here since 1946."]
    assert found[0].speaker == "Brian Ley"
    # The second sentence of its line: it ends at the line's own cut-out.
    assert found[0].out_s == 6.3
    assert 0 < found[0].in_s < 6.0


async def test_the_lines_cut_points_are_the_in_and_out(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with env["factory"]() as db:
        found = await quotes.find(db, "crews yard")

    first = found[0]
    assert first.text.startswith("Corey runs four crews")
    assert (first.in_s, first.out_s, first.loudness_lufs) == (19.8, 27.3, -20.0)
    assert first.matched == 2
    # One word of two: the question, after the line that says both.
    assert [q.matched for q in found] == [2, 1]


async def test_said_by_finds_only_lines_somebody_named(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with env["factory"]() as db:
        brian = await quotes.find(db, said_by="brian ley")
        nobody = await quotes.find(db, said_by="Stef")
        crews = await quotes.find(db, "crews", said_by="Corey")

    assert {q.speaker for q in brian} == {"Brian Ley"}
    assert len(brian) == 3
    # By the rule: the sentence with "Um" at the front is not first.
    assert not brian[0].text.startswith("Um")
    assert nobody == []
    assert [q.text[:10] for q in crews] == ["Corey runs"]


async def test_length_bounds_leave_the_short_answer_out(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with env["factory"]() as db:
        assert await quotes.find(db, "yeah") == []
        assert len(await quotes.find(db, "yeah", min_s=0.0)) == 1


async def test_a_digest_counts_what_is_said_and_by_whom(env: dict) -> None:  # noqa: F811
    made = await _interview(env)
    async with env["factory"]() as db:
        entries = await quotes.digest(db, best=2)

    entry = next(e for e in entries if e.asset_id == made["asset"])
    assert entry.sentences == 6
    assert entry.speakers == [("Brian Ley", 3), ("Corey", 2)]
    assert len(entry.best) == 2
    assert all(not q.text.startswith(("Um", "Yeah")) for q in entry.best)


# ------------------------------------------------------------------ over MCP


async def test_find_quotes_gives_lines_ready_to_cut(env: dict) -> None:  # noqa: F811
    made = await _interview(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("find_quotes", {"query": "four crews"})

    said = _text(result)
    assert not result.is_error, said
    short = str(made["asset"]).replace("-", "")[:8]
    assert (
        f"{short} MVI_5249.MP4 19.80-27.30s (7.5s, -20 LUFS) Corey: "
        '"Corey runs four crews out of this yard, and a fifth in the spring."'
    ) in said


async def test_find_quotes_wants_something_to_look_for(env: dict) -> None:  # noqa: F811
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("find_quotes", {})

    assert result.is_error
    assert "quote_digest" in _text(result)


async def test_an_unknown_name_is_said_to_be_unknown(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        unknown = await session.call_tool("find_quotes", {"said_by": "Stef"})
        unnamed = await session.call_tool("find_quotes", {"query": "zebra", "said_by": "Corey"})

    assert "Nobody on the People page is called 'Stef'." in _text(unknown)
    assert "Only lines somebody has named" in _text(unnamed)


async def test_quote_digest_lists_a_clip_and_its_lines(env: dict) -> None:  # noqa: F811
    await _interview(env)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("quote_digest", {"library": "Intel"})

    said = _text(result)
    assert not result.is_error, said
    assert "MVI_5249.MP4: 6 sentences" in said
    assert "Named: Brian Ley (3); Corey (2)." in said
