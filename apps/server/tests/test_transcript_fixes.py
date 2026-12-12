"""Glossary and corrections in the transcript pipeline: a new transcript is
made with the library's names, an existing one is put right on request, and
what was heard is kept (media/transcript_fixes.py, ops/glossary.py)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from test_transcription import ADMIN, env  # noqa: F401 - pytest fixture

from framefound.ai import transcription as ai_transcription
from framefound.ai.transcription import SpeechSegment, TranscriptionResult, Word
from framefound.config import get_settings
from framefound.db.engine import get_session
from framefound.db.models import Asset, AuditLog, Derivative, Library, Transcript
from framefound.media import transcript_fixes
from framefound.ops import glossary as tool
from framefound.processing import tasks as task_module

GLOSSARY = [
    {"term": "George E. Ley Company", "heard_as": ["George Eli Company"]},
    {"term": "Mallick", "heard_as": ["Malik"]},
    {"term": "Corey", "heard_as": ["Cory"]},
]

HEARD = TranscriptionResult(
    language="en",
    language_probability=0.99,
    duration_s=20.0,
    model_name="fake/test",
    segments=[
        SpeechSegment(
            0.0,
            4.0,
            "I'm with the George Eli Company.",
            words=(Word(0.2, 0.5, "I'm"), Word(0.5, 0.8, "with"), Word(3.1, 3.9, "Company.")),
        ),
        SpeechSegment(4.5, 8.0, "Andrew Malik runs the crew."),
        SpeechSegment(8.5, 12.0, "Nothing to change here."),
        SpeechSegment(12.5, 16.0, "Malik and Cory were there."),
    ],
)


class Listener:
    """Stands in for speech recognition and remembers the hints it got."""

    def __init__(self) -> None:
        self.hints: list[str | None] = []

    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        self.hints.append(hints)
        return HEARD


@pytest.fixture()
def listener(monkeypatch: pytest.MonkeyPatch, env: dict) -> Listener:  # noqa: F811
    heard = Listener()
    monkeypatch.setattr(ai_transcription, "_provider", heard)
    return heard


async def _set_glossary(env: dict, entries: list) -> None:  # noqa: F811
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        library.glossary = entries
        await db.commit()


async def _transcribe(env: dict) -> None:  # noqa: F811
    await task_module._with_asset("transcribe_asset", env["asset_id"], task_module._transcribe)


async def _stored(env: dict) -> Transcript:  # noqa: F811
    async with env["factory"]() as db:
        return (
            await db.execute(select(Transcript).options(selectinload(Transcript.segments)))
        ).scalar_one()


def _vtt(env: dict, derivative: Derivative) -> str:  # noqa: F811
    return (get_settings().data_dir / derivative.relative_path).read_text(encoding="utf-8")


async def test_a_new_transcript_is_made_with_the_librarys_names(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _set_glossary(env, GLOSSARY)
    await _transcribe(env)

    assert listener.hints == ["George E. Ley Company, Mallick, Corey"]
    transcript = await _stored(env)
    first, second, third, fourth = transcript.segments
    assert first.text == "I'm with the George E. Ley Company."
    assert first.heard == "I'm with the George Eli Company."
    assert second.text == "Andrew Mallick runs the crew."
    assert (third.text, third.heard) == ("Nothing to change here.", None)
    assert fourth.text == "Mallick and Corey were there."
    assert "George E. Ley Company" in transcript.full_text
    assert "Malik" not in transcript.full_text
    async with env["factory"]() as db:
        subtitle = (await db.execute(select(Derivative))).scalar_one()
    assert "Andrew Mallick runs the crew." in _vtt(env, subtitle)


async def test_each_words_timing_is_kept_as_it_was_heard(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _set_glossary(env, GLOSSARY)
    await _transcribe(env)
    first, second, *_ = (await _stored(env)).segments
    assert first.words == [[200, 500, "I'm"], [500, 800, "with"], [3100, 3900, "Company."]]
    assert second.words is None


async def test_without_a_glossary_nothing_is_hinted_or_changed(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    assert listener.hints == [None]
    transcript = await _stored(env)
    assert [s.heard for s in transcript.segments] == [None] * 4
    assert "George Eli Company" in transcript.full_text


async def test_a_subtitle_file_somebody_wrote_is_left_as_written(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _set_glossary(env, GLOSSARY)
    (env["tmp"] / "lib" / "sermon.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nCory Malik, as he spells it.\n", encoding="utf-8"
    )
    await _transcribe(env)
    assert listener.hints == []
    (only,) = (await _stored(env)).segments
    assert (only.text, only.heard) == ("Cory Malik, as he spells it.", None)


async def test_a_correction_reports_first_and_changes_only_when_applied(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        report = await transcript_fixes.correct(db, asset, "malik", "Mallick")
    assert (report.applied, report.segments, report.files) == (False, 2, 1)
    assert report.examples[0].before == "Andrew Malik runs the crew."
    assert report.examples[0].after == "Andrew Mallick runs the crew."
    assert "Malik" in (await _stored(env)).full_text

    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        report = await transcript_fixes.correct(db, asset, "malik", "Mallick", apply=True)
    assert (report.applied, report.segments) == (True, 2)
    transcript = await _stored(env)
    assert transcript.corrected_at is not None
    assert transcript.segments[1].text == "Andrew Mallick runs the crew."
    assert transcript.segments[1].heard == "Andrew Malik runs the crew."
    assert "Malik" not in transcript.full_text
    async with env["factory"]() as db:
        subtitle = (await db.execute(select(Derivative))).scalar_one()
    assert "Mallick and Cory were there." in _vtt(env, subtitle)


async def test_a_correction_of_capitals_alone_is_made(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    """ "malik" to "MALIK": the words differ only in their capitals, which is
    the whole correction. It used to be reported as nothing to change."""
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        report = await transcript_fixes.correct(db, asset, "malik", "MALIK", apply=True)
    assert (report.applied, report.segments) == (True, 2)
    transcript = await _stored(env)
    assert transcript.segments[1].text == "Andrew MALIK runs the crew."
    assert transcript.segments[1].heard == "Andrew Malik runs the crew."

    # Already spelled that way: nothing to do, and nothing reported.
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        report = await transcript_fixes.correct(db, asset, "malik", "MALIK", apply=True)
    assert report.segments == 0


async def test_a_second_correction_keeps_the_first_thing_heard(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    for find, replace in (("Malik", "Mallik"), ("Mallik", "Mallick")):
        async with env["factory"]() as db:
            asset = await db.get(Asset, env["asset_id"])
            await transcript_fixes.correct(db, asset, find, replace, apply=True)
    second = (await _stored(env)).segments[1]
    assert second.text == "Andrew Mallick runs the crew."
    assert second.heard == "Andrew Malik runs the crew."


async def test_a_correction_can_be_kept_to_one_moment(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        report = await transcript_fixes.correct(
            db, asset, "Malik", "Mallick", apply=True, at_ms=13_000
        )
    assert report.segments == 1
    texts = [s.text for s in (await _stored(env)).segments]
    assert texts[1] == "Andrew Malik runs the crew."
    assert texts[3] == "Mallick and Cory were there."


async def test_a_corrected_transcript_is_not_replaced_by_listening_again(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        await transcript_fixes.correct(db, asset, "Cory", "Corey", apply=True)
    await _transcribe(env)
    transcript = await _stored(env)
    assert transcript.version == 1
    assert transcript.segments[3].text == "Malik and Corey were there."
    assert len(listener.hints) == 1


async def test_remembering_a_correction_adds_it_to_the_glossary(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _set_glossary(env, [{"term": "Corey", "heard_as": ["Cory"]}])
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        looked = await transcript_fixes.correct(db, asset, "Malik", "Mallick", remember=True)
    assert looked.added_to_glossary
    async with env["factory"]() as db:
        assert len((await db.execute(select(Library))).scalar_one().glossary) == 1

    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        await transcript_fixes.correct(db, asset, "Malik", "Mallick", apply=True, remember=True)
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
    assert library.glossary == [
        {"term": "Corey", "heard_as": ["Cory"]},
        {"term": "Mallick", "heard_as": ["Malik"]},
    ]


@pytest.mark.parametrize(
    ("find", "replace", "why"),
    [
        (" ", "x", "Give the words"),
        ("same", "same", "are the same"),
        ("x" * 201, "y", "at most 200"),
    ],
)
async def test_a_correction_that_cannot_be_made_says_why(
    env: dict,  # noqa: F811
    listener: Listener,
    find: str,
    replace: str,
    why: str,
) -> None:
    await _transcribe(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        with pytest.raises(transcript_fixes.CannotCorrect, match=why):
            await transcript_fixes.correct(db, asset, find, replace)


async def test_a_file_with_no_transcript_cannot_be_corrected(env: dict) -> None:  # noqa: F811
    async with env["factory"]() as db:
        asset = await db.get(Asset, env["asset_id"])
        with pytest.raises(transcript_fixes.CannotCorrect, match="no transcript"):
            await transcript_fixes.correct(db, asset, "a", "b")


async def test_the_glossary_is_run_over_transcripts_made_before_it(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    await _set_glossary(env, GLOSSARY)
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        report = await transcript_fixes.apply_glossary(db, library)
    assert (report.applied, report.segments, report.files) == (False, 3, 1)
    assert report.counts == {
        "George Eli Company → George E. Ley Company": 1,
        "Malik → Mallick": 2,
        "Cory → Corey": 1,
    }
    assert "Malik" in (await _stored(env)).full_text

    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        report = await transcript_fixes.apply_glossary(db, library, apply=True)
    assert report.segments == 3
    transcript = await _stored(env)
    assert transcript.full_text == (
        "I'm with the George E. Ley Company. Andrew Mallick runs the crew. "
        "Nothing to change here. Mallick and Corey were there."
    )
    # Putting the glossary's spellings in is not a correction by hand: the
    # file can still be listened to again with a better model.
    assert transcript.corrected_at is None
    # A second run finds nothing left to do.
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        again = await transcript_fixes.apply_glossary(db, library, apply=True)
    assert again.segments == 0


async def test_the_ops_command_reports_then_seeds_and_applies(
    env: dict,  # noqa: F811
    listener: Listener,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _transcribe(env)
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        library.name = "GELCO"
        db.add(
            Asset(
                library_id=library.id,
                relative_path="Job/Graphics/LT_Pat_Oakes.png",
                filename="LT_Pat_Oakes.png",
                extension="png",
                media_type="image",
                size_bytes=1,
                mtime=(await db.get(Asset, env["asset_id"])).mtime,
            )
        )
        await db.commit()

    assert await tool.main(["--library", "GELCO", "--seed"]) == 0
    out = capsys.readouterr().out
    assert "Names to add to the glossary" in out
    assert "Pat Oakes" in out and "Mallick = Malik, Mallik, Malick" in out
    assert "Would change 3 line(s) in 1 file(s)" in out
    assert "Dry run: nothing changed" in out
    async with env["factory"]() as db:
        assert (await db.execute(select(Library))).scalar_one().glossary == []
    assert "Malik" in (await _stored(env)).full_text

    assert await tool.main(["--library", "GELCO", "--seed", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "Changed 3 line(s) in 1 file(s)" in out
    assert "George E. Ley Company" in (await _stored(env)).full_text
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        terms = {entry["term"] for entry in library.glossary}
        audit = (await db.execute(select(AuditLog))).scalars().all()
    assert {"GELCO", "Brian Ley", "Pat Oakes"} <= terms
    assert [row.event for row in audit] == ["glossary.applied"]
    assert audit[0].detail["lines_changed"] == 3

    with pytest.raises(SystemExit, match="No library called"):
        await tool.main(["--library", "Nope"])


async def test_the_page_saves_a_glossary_finds_names_and_fixes_transcripts(
    env: dict,  # noqa: F811
    listener: Listener,
) -> None:
    await _transcribe(env)
    from framefound.main import create_app

    app = create_app()

    async def override() -> AsyncIterator[AsyncSession]:
        async with env["factory"]() as session:
            yield session

    app.dependency_overrides[get_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        await client.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        (library,) = (await client.get("/api/v1/libraries")).json()
        assert library["glossary"] == []
        base = f"/api/v1/libraries/{library['id']}"

        bad = await client.patch(
            base, json={"glossary": [{"term": "Ley", "heard_as": ["Lee"]}, {"term": "Lee"}]}
        )
        assert bad.status_code == 422 and "term of its own" in bad.text
        assert (await client.patch(base, json={"glossary": None})).status_code == 422

        saved = await client.patch(base, json={"glossary": GLOSSARY, "name": "GELCO"})
        assert saved.status_code == 200 and saved.json()["glossary"] == GLOSSARY

        found = (await client.get(f"{base}/glossary/suggestions")).json()
        terms = [entry["term"] for entry in found]
        assert "GELCO" in terms and "Brian Ley" in terms
        assert "Corey" not in terms and "Mallick" not in terms

        looked = (await client.post(f"{base}/glossary/fixes", json={})).json()
        assert (looked["applied"], looked["lines"], looked["files"]) == (False, 3, 1)
        assert looked["counts"]["Malik → Mallick"] == 2
        done = (await client.post(f"{base}/glossary/fixes", json={"apply": True})).json()
        assert (done["applied"], done["lines"]) == (True, 3)

        item = f"/api/v1/assets/{env['asset_id']}/transcript/corrections"
        looked = await client.post(item, json={"find": "crew", "replace": "team"})
        assert looked.json() == {
            "applied": False,
            "lines": 1,
            "examples": [
                {
                    "at_ms": 4500,
                    "before": "Andrew Mallick runs the crew.",
                    "after": "Andrew Mallick runs the team.",
                }
            ],
            "added_to_glossary": False,
        }
        done = await client.post(item, json={"find": "crew", "replace": "team", "apply": True})
        assert done.json()["applied"] is True
        same = await client.post(item, json={"find": "team", "replace": "team"})
        assert same.status_code == 422 and "are the same" in same.text
    assert (await _stored(env)).segments[1].text == "Andrew Mallick runs the team."


class _Heard:
    def __init__(self, text: str, words: list | None = None) -> None:
        self.start, self.end, self.text = 1.0, 3.0, text
        self.avg_logprob, self.no_speech_prob, self.compression_ratio = -0.2, 0.01, 1.2
        self.words = words


class _HeardWord:
    def __init__(self, start: float, end: float, word: str) -> None:
        self.start, self.end, self.word = start, end, word


class _Info:
    language, language_probability, duration = "en", 0.9, 3.0


class _Model:
    def __init__(self, knows_hotwords: bool = True) -> None:
        self.knows_hotwords = knows_hotwords
        self.calls: list[dict] = []

    def transcribe(self, source: str, **options: object) -> tuple[list, _Info]:
        if "hotwords" in options and not self.knows_hotwords:
            raise TypeError("transcribe() got an unexpected keyword argument 'hotwords'")
        self.calls.append(options)
        words = [
            _HeardWord(1.0, 1.4, " Brian"),
            _HeardWord(1.4, 2.0, " Ley."),
            _HeardWord(2, 2, ""),
        ]
        return [_Heard(" Brian Ley.", words), _Heard(" No timing.")], _Info()


def _provider(
    monkeypatch: pytest.MonkeyPatch, model: _Model
) -> ai_transcription.FasterWhisperProvider:
    provider = ai_transcription.FasterWhisperProvider("small", "cpu", download_root="/nowhere")
    monkeypatch.setattr(provider, "_load", lambda: model)
    return provider


def test_the_recogniser_is_asked_for_word_timing_and_given_the_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _Model()
    result = _provider(monkeypatch, model).transcribe(Path("a.wav"), "GELCO, Brian Ley")
    (options,) = model.calls
    assert options["word_timestamps"] is True
    assert options["hotwords"] == "GELCO, Brian Ley"
    assert "initial_prompt" not in options
    first, second = result.segments
    assert first.words == (Word(1.0, 1.4, "Brian"), Word(1.4, 2.0, "Ley."))
    assert second.words == ()


def test_without_names_no_hint_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _Model()
    _provider(monkeypatch, model).transcribe(Path("a.wav"))
    assert "hotwords" not in model.calls[0] and "initial_prompt" not in model.calls[0]


def test_an_older_recogniser_gets_the_names_as_its_opening_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _Model(knows_hotwords=False)
    _provider(monkeypatch, model).transcribe(Path("a.wav"), "GELCO")
    (options,) = model.calls
    assert options["initial_prompt"] == "GELCO" and "hotwords" not in options
