"""The processor's speech-to-text model, chosen on the AI models page.

A CTranslate2 build of Whisper is added, checked and downloaded like every
other model (the `faster-whisper` kind), and the processor is then given it
in place of the size named in framefound.env. Its one weights file is a
`.bin`, the suffix every other model is refused for: these tests hold the
exception to exactly that file, checked by how it begins.
"""

import sys
import types
import uuid
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
from test_local_models_api import URL, Site, message
from test_speech_engine import WHISPER_BASE, whisper_pages, with_whisper

from framefound.ai import speech_benchmark, speech_engine, transcription
from framefound.config import get_settings
from framefound.local_models import fake, files, kinds, runtimes
from framefound.local_models.hub import HubError, RepoFile, RepoInfo
from framefound.local_models.kinds import FasterWhisper, LlamaCpp, MlxVlm, MlxWhisper

site = page_tests.site

CT2 = "Systran/faster-whisper-demo"
CT2_BUILD = "7" * 40
VERSION = "1.2.1"
# As CTranslate2 writes a Whisper model: version 6, a length, the kind, a zero.
HEADER = (6).to_bytes(4, "little") + (12).to_bytes(2, "little") + b"WhisperSpec\x00"
REAL = {
    MlxVlm.name: MlxVlm(),
    LlamaCpp.name: LlamaCpp(),
    MlxWhisper.name: MlxWhisper(),
    FasterWhisper.name: FasterWhisper(),
}


def listed(*, vocabulary: str = "vocabulary.json", extra: tuple[RepoFile, ...] = ()) -> Any:
    return (
        RepoFile("config.json", 2000, None, "c" * 40),
        RepoFile("tokenizer.json", 2_000_000, None, "e" * 40),
        RepoFile(vocabulary, 1_000_000, None, "f" * 40),
        RepoFile("preprocessor_config.json", 300, None, "b" * 40),
        RepoFile("model.bin", 3_000_000_000, "a" * 64, None),
        RepoFile("README.md", 900, None, "d" * 40),
        *extra,
    )


def page(
    found: Any = None,
    *,
    library: str = "ctranslate2",
    tags: tuple[str, ...] = ("ctranslate2", "whisper"),
    custom_code: bool = False,
) -> tuple[RepoInfo, files.FilePlan]:
    found = listed() if found is None else found
    info = RepoInfo(
        repo_id=CT2,
        revision=CT2_BUILD,
        publisher="Systran",
        private=False,
        disabled=False,
        gated="",
        bases=(WHISPER_BASE,),
        licence="mit",
        licence_name="",
        licence_url=None,
        library=library,
        pipeline="automatic-speech-recognition",
        tags=tags,
        custom_code=custom_code,
        modified_at=None,
        files=found,
    )
    return info, files.plan_files(found)


# --- what may come onto the disk ----------------------------------------------------


def test_only_the_one_ctranslate2_file_is_kept_of_everything_ending_in_bin() -> None:
    others = (
        RepoFile("pytorch_model.bin", 3_000_000_000, "9" * 64, None),
        RepoFile("sub/model.bin", 3_000_000_000, "8" * 64, None),
    )
    plan = files.plan_files(listed(extra=others))
    assert [file.path for file in plan.weights] == ["model.bin"]
    assert plan.suffixes == (".bin",)
    left = dict(plan.left_out)
    assert left["pytorch_model.bin"] == left["sub/model.bin"] == "an older weights format"


def test_a_repository_of_pickles_alone_is_still_refused_in_the_same_words() -> None:
    plan = files.plan_files((RepoFile("pytorch_model.bin", 3_000_000_000, "9" * 64, None),))
    assert plan.weights == () and any("older file format" in problem for problem in plan.problems)


@pytest.mark.parametrize(
    "body",
    [
        b"\x80\x04\x95" + b"\x00" * 40,  # a pickle
        b"PK\x03\x04" + b"\x00" * 40,  # a zip archive, as torch saves
        HEADER[:10],  # cut short
        (6).to_bytes(4, "little") + (9).to_bytes(2, "little") + b"OtherSpec\x00" + b"\x00" * 9,
        (0).to_bytes(4, "little") + HEADER[4:],  # no such version
    ],
)
def test_a_model_bin_that_is_not_ctranslate2s_is_thrown_away(tmp_path: Path, body: bytes) -> None:
    path = tmp_path / "model.bin"
    path.write_bytes(body)
    assert not files.looks_like_ct2_whisper(path)
    wrong = files.check_file(path, RepoFile("model.bin", len(body), None, None))
    assert wrong == "model.bin is not a CTranslate2 Whisper model, so it was thrown away."


def test_one_that_begins_as_ctranslate2_writes_it_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "model.bin"
    body = HEADER + b"\x00" * 64
    path.write_bytes(body)
    assert files.looks_like_ct2_whisper(path)
    assert files.check_file(path, RepoFile("model.bin", len(body), None, None)) is None


# --- the kind -------------------------------------------------------------------


def test_a_ctranslate2_whisper_goes_to_faster_whisper_with_only_the_files_it_reads() -> None:
    extra = (RepoFile("added_tokens.json", 500, None, "1" * 40),)
    kind, support = kinds.choose(*page(listed(extra=extra)), REAL)
    assert kind is not None and kind.name == "faster-whisper" and kind.speech
    assert support.ok and support.takes == ("audio",)
    (variant,) = support.variants
    assert variant.weights_bytes == 3_000_000_000
    assert sorted(file.path for file in variant.files) == [
        "README.md",
        "config.json",
        "model.bin",
        "preprocessor_config.json",
        "tokenizer.json",
        "vocabulary.json",
    ]


def test_the_older_name_of_the_vocabulary_is_read_too() -> None:
    assert FasterWhisper().supports(*page(listed(vocabulary="vocabulary.txt"))).ok


def test_what_faster_whisper_refuses_it_refuses_in_words() -> None:
    kind = FasterWhisper()
    untagged = kind.supports(*page(library="transformers", tags=("whisper",)))
    assert not untagged.ok and "does not say it is a CTranslate2 build" in untagged.note
    part = kind.supports(*page(listed(vocabulary="notes.txt")))
    assert not part.ok and "missing a file" in part.note
    code = kind.supports(*page(custom_code=True))
    assert not code.ok and code.note == files.NEEDS_CODE
    mac_build = (
        RepoFile("config.json", 1200, None, "c" * 40),
        RepoFile("weights.safetensors", 1_600_000_000, "a" * 64, None),
    )
    mlx = kind.supports(*page(mac_build, library="mlx", tags=("mlx", "whisper")))
    assert not mlx.ok and "no CTranslate2 weights" in mlx.note
    # And the Mac's kind does not take the processor's build.
    assert not MlxWhisper().supports(*page()).ok


def test_the_only_version_on_offer_is_frameFounds_own() -> None:
    class Here(FasterWhisper):
        def own_version(self) -> str | None:
            return VERSION

    class Absent(FasterWhisper):
        def own_version(self) -> str | None:
            return None

    def never(_url: str, **_more: Any) -> dict[str, Any]:
        raise AssertionError("the package index is not asked")

    assert Here().latest(never) == VERSION
    with pytest.raises(HubError, match="not part of this install"):
        Absent().latest(never)
    kind = Here()
    assert kind.supported_here("Linux", "x86_64") is None
    assert not kind.needs_uv and kind.freeze_step(Path("/x"), "uv") is None
    (step,) = kind.install_steps(Path("/x"), VERSION, "uv")
    assert step[0] == kind.interpreter and "uv" not in step


# --- on the page ------------------------------------------------------------------


def ct2_page() -> dict[str, Any]:
    return {
        "private": False,
        "disabled": False,
        "gated": False,
        "id": CT2,
        "author": "Systran",
        "sha": CT2_BUILD,
        "lastModified": "2026-10-01T00:00:00.000Z",
        "library_name": "ctranslate2",
        "pipeline_tag": "automatic-speech-recognition",
        "tags": ["ctranslate2", "whisper", "license:mit", f"base_model:{WHISPER_BASE}"],
        "cardData": {"base_model": WHISPER_BASE, "license": "mit"},
        "config": {},
        "siblings": [
            {"rfilename": "README.md", "size": 600},
            {"rfilename": "config.json", "size": 300},
            {"rfilename": "tokenizer.json", "size": 900},
            {"rfilename": "vocabulary.json", "size": 700},
            {
                "rfilename": "model.bin",
                "size": 3_000_000_000,
                "lfs": {"sha256": "7a" * 32, "size": 3_000_000_000},
            },
        ],
    }


async def with_ct2(place: Site, *, installed: bool = True, body: bytes | None = None) -> str:
    """The processor's kind among the install's programs, and a CTranslate2
    Whisper downloaded through the page; the model's id."""
    python = place.tmp / "own" / "python"
    python.parent.mkdir(exist_ok=True)
    python.touch()

    class Own(FasterWhisper):
        interpreter = str(python)

        def own_version(self) -> str | None:
            return VERSION

    place.kinds["faster-whisper"] = Own()
    for payload in (*whisper_pages(), ct2_page()):
        place.hub.payloads[payload["id"]] = payload
    place.hub.contents[(CT2, "model.bin")] = HEADER + b"\x00" * 200 if body is None else body
    place.hub.shrink(CT2)
    # Whole lists, as the page sends them: the Mac's converter stays approved.
    makers = ["google", "allenai", "nvidia", "apple", "openai"]
    converters = ["mlx-community", "Systran"]
    saved = await place.client.put(
        f"{URL}/publishers", json={"makers": makers, "converters": converters}
    )
    assert saved.status_code == 200, saved.text
    if installed:
        runner = fake.FakeRunner({"python": (0, f"{VERSION}\n")})
        runtimes.install(Own(), VERSION, place.runtimes, run=runner)
        runtimes.activate(place.runtimes, "faster-whisper", VERSION)
    return await place.installed(CT2, CT2_BUILD)


async def decided(place: Site) -> speech_engine.Choice:
    async with place.factory() as db:
        return await speech_engine.decide(
            db,
            get_settings(),
            now=place.clock(),
            ask_server=False,
            known=place.kinds,
            system="Darwin",
            machine="arm64",
        )


async def test_the_processor_is_given_the_model_chosen_for_it(site: Site) -> None:
    model_id = await with_ct2(site)
    before = await decided(site)
    assert before.processor is None and speech_engine.written_by(before) == "faster-whisper/small"
    assert (await site.overview())["speech"]["processor"] == "faster-whisper/small"

    saved = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": model_id})
    assert saved.status_code == 200, saved.text
    page = await site.overview()
    assert page["settings"]["speech_processor_model_id"] == model_id
    name = f"faster-whisper/{VERSION}/{CT2}@{CT2_BUILD[:7]}"
    assert page["speech"]["processor"] == name and page["speech"]["processor_problem"] is None

    choice = await decided(site)
    assert choice.engine == "processor" and choice.processor is not None
    assert speech_engine.written_by(choice) == name
    provider = speech_engine.provider_for(choice)
    assert isinstance(provider, transcription.FasterWhisperProvider)
    # The folder the page downloaded, not a size faster-whisper would fetch.
    assert provider._model_size == str(choice.processor.folder) and provider._name == name
    assert (choice.processor.folder / "model.bin").read_bytes().startswith(HEADER)
    # The same model, the same loaded copy.
    assert speech_engine.provider_for(choice) is provider

    cleared = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": ""})
    assert cleared.status_code == 200
    assert speech_engine.written_by(await decided(site)) == "faster-whisper/small"


async def test_it_is_also_what_stands_behind_the_graphics_chip(site: Site) -> None:
    chip = await with_whisper(site)
    own = await with_ct2(site)
    saved = await site.client.put(
        f"{URL}/settings", json={"speech_model_id": chip, "speech_processor_model_id": own}
    )
    assert saved.status_code == 200, saved.text
    choice = await decided(site)
    assert choice.engine == "mlx" and choice.processor is not None
    provider = speech_engine.provider_for(choice)
    assert isinstance(provider, transcription.WithFallback)
    behind = provider._then
    assert isinstance(behind, transcription.FasterWhisperProvider)
    assert behind._model_size == str(choice.processor.folder)


async def test_each_model_is_only_offered_to_what_runs_it(site: Site) -> None:
    chip = await with_whisper(site)
    own = await with_ct2(site)
    wrong = await site.client.put(f"{URL}/settings", json={"speech_model_id": own})
    assert wrong.status_code == 400 and message(wrong) == speech_engine.ON_THE_PROCESSOR
    wrong = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": chip})
    assert wrong.status_code == 400 and message(wrong) == speech_engine.ON_THE_CHIP
    gone = await site.client.put(
        f"{URL}/settings", json={"speech_processor_model_id": str(uuid.uuid4())}
    )
    assert gone.status_code == 400


async def test_a_chosen_model_that_cannot_be_used_says_so_and_the_built_in_one_is(
    site: Site,
) -> None:
    model_id = await with_ct2(site, installed=False)
    saved = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": model_id})
    assert saved.status_code == 200, saved.text
    choice = await decided(site)
    assert choice.processor is None
    assert choice.processor_problem == (
        "faster-whisper is not installed yet. Install it under Software. Until then the "
        "processor uses faster-whisper/small."
    )
    assert speech_engine.written_by(choice) == "faster-whisper/small"
    speech = (await site.overview())["speech"]
    assert speech["processor"] == "faster-whisper/small"
    assert speech["processor_problem"] == choice.processor_problem


async def test_a_download_that_is_not_ctranslate2s_never_becomes_a_model(site: Site) -> None:
    model_id = await with_ct2(site, body=b"\x80\x04\x95" + b"\x00" * 200)
    row = next(model for model in (await site.overview())["models"] if model["id"] == model_id)
    assert row["state"] != "installed"
    refused = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": model_id})
    assert refused.status_code == 400


async def test_a_comparison_has_every_processor_model_once(site: Site) -> None:
    model_id = await with_ct2(site)

    async def who() -> list[speech_benchmark.Entrant]:
        async with site.factory() as db:
            return await speech_benchmark.entrants(
                db,
                get_settings(),
                now=site.clock(),
                known=site.kinds,
                system="Darwin",
                machine="arm64",
            )

    name = f"faster-whisper/{VERSION}/{CT2}@{CT2_BUILD[:7]}"
    built_in, other = await who()
    assert built_in.name == "faster-whisper/small" and built_in.choice is not None
    assert other.name == name and other.choice is not None
    assert other.choice.engine == "processor" and other.choice.processor is not None

    await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": model_id})
    (only,) = await who()
    assert only.name == name and only.model_id == uuid.UUID(model_id)


def test_only_one_processor_model_is_held_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Choosing a downloaded model after the built-in one has been used (or
    going back) must not leave both sets of weights in the Mac's memory."""

    class Weights:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

    stand_in = types.ModuleType("faster_whisper")
    stand_in.WhisperModel = Weights  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", stand_in)
    monkeypatch.setattr(transcription, "_loaded", {})

    built_in = transcription.FasterWhisperProvider("small", "cpu")
    chosen = transcription.FasterWhisperProvider("/models/ct2", "cpu", name="faster-whisper/x")
    on_card = transcription.FasterWhisperProvider("small", "cuda")
    on_card._load()
    built_in._load()
    assert built_in._model is not None
    chosen._load()
    assert built_in._model is None and chosen._model is not None
    # Back to "Built in": the chosen one is let go of in its turn.
    built_in._load()
    assert chosen._model is None and built_in._model is not None
    # Loading the same one again changes nothing, and another device is its own.
    held = built_in._model
    assert built_in._load() is held
    assert on_card._model is not None


async def test_a_transcript_names_the_faster_whisper_that_runs_not_the_one_recorded(
    site: Site,
) -> None:
    """After a FrameFound update carries a newer faster-whisper, the version
    recorded when Install was pressed is no longer what writes transcripts."""
    model_id = await with_ct2(site)
    saved = await site.client.put(f"{URL}/settings", json={"speech_processor_model_id": model_id})
    assert saved.status_code == 200, saved.text
    recorded = site.kinds["faster-whisper"]

    class Updated(type(recorded)):  # type: ignore[misc]
        def own_version(self) -> str | None:
            return "1.3.0"

    site.kinds["faster-whisper"] = Updated()
    choice = await decided(site)
    assert choice.processor is not None
    assert choice.processor.runtime_version == "1.3.0"
    assert speech_engine.written_by(choice) == f"faster-whisper/1.3.0/{CT2}@{CT2_BUILD[:7]}"

    class Gone(type(recorded)):  # type: ignore[misc]
        def own_version(self) -> str | None:
            return None

    site.kinds["faster-whisper"] = Gone()
    choice = await decided(site)
    assert choice.processor is None
    assert choice.processor_problem == (
        "faster-whisper is not part of this install. Until then the processor uses "
        "faster-whisper/small."
    )
