"""Speech to text on a graphics chip (ADR-0027).

MLX cannot run on the machine these tests run on, so everything that would
start MLX Whisper is given a stand-in for the child process — except
`test_the_child_speaks_the_agreed_form`, which runs the real child file with
stand-in `mlx` and `mlx_whisper` packages on its path, so the request and the
answer are the ones the real program would exchange.
"""

import json
import shutil
import subprocess
import sys
import textwrap
import uuid
import wave
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import test_local_models_api as page_tests
from sqlalchemy import select, update
from test_local_models_api import URL, Site, installer, message

from framefound.ai import speech_engine, speech_sample, transcription
from framefound.api.v1 import local_models as api
from framefound.config import get_settings
from framefound.db.models import Asset, Library, LocalAiJob, LocalModel
from framefound.local_models import ROLES, files, kinds, registry, runtimes, schedule
from framefound.local_models.hub import RepoFile, RepoInfo
from framefound.local_models.kinds import LlamaCpp, MlxVlm, MlxWhisper
from framefound.processing import ffmpeg, shots

# The Mac as the AI models page's own tests build it.
site = page_tests.site

WHISPER = "mlx-community/whisper-demo-turbo"
WHISPER_BUILD = "5" * 40
WHISPER_BASE = "openai/whisper-demo"
WHISPER_VERSION = "0.4.3"
NOON = datetime(2026, 12, 12, 12, 0)
NIGHT = datetime(2026, 12, 12, 23, 0)
BUDGETS = schedule.Budgets(day_gb=16.0, night_gb=24.0)


# --- the kind ---------------------------------------------------------------------


def page(
    *,
    repo: str = WHISPER,
    pipeline: str = "automatic-speech-recognition",
    library: str = "mlx",
    tags: tuple[str, ...] = ("mlx", "whisper"),
    weights: str = "weights.safetensors",
    custom_code: bool = False,
) -> tuple[RepoInfo, files.FilePlan]:
    listed = (
        RepoFile("config.json", 1200, None, "c" * 40),
        RepoFile(weights, 1_600_000_000, "a" * 64, None),
        RepoFile("README.md", 900, None, "d" * 40),
    )
    info = RepoInfo(
        repo_id=repo,
        revision=WHISPER_BUILD,
        publisher=repo.split("/")[0],
        private=False,
        disabled=False,
        gated="",
        bases=(WHISPER_BASE,),
        licence="mit",
        licence_name="",
        licence_url=None,
        library=library,
        pipeline=pipeline,
        tags=tags,
        custom_code=custom_code,
        modified_at=None,
        files=listed,
    )
    return info, files.plan_files(listed)


REAL = {MlxVlm.name: MlxVlm(), LlamaCpp.name: LlamaCpp(), MlxWhisper.name: MlxWhisper()}


def test_a_whisper_build_for_the_mac_goes_to_mlx_whisper_and_takes_sound() -> None:
    kind, support = kinds.choose(*page(), REAL)
    assert kind is not None and kind.name == "mlx-whisper" and kind.speech
    assert support.ok and support.takes == ("audio",)
    assert [variant.weights_bytes for variant in support.variants] == [1_600_000_000]


def test_a_page_that_names_no_task_is_still_known_by_its_whisper_tag() -> None:
    kind, support = kinds.choose(*page(pipeline=""), REAL)
    assert kind is not None and kind.name == "mlx-whisper" and support.ok


def test_mlx_vlm_no_longer_takes_a_speech_model_as_one_that_reads_text() -> None:
    """Before MLX Whisper was a kind, a Whisper build was accepted by MLX-VLM
    "with a caveat" and offered as the Editor."""
    support = MlxVlm().supports(*page())
    assert not support.ok and support.note == kinds.SPEECH_IS_NOT_CHAT


def test_what_mlx_whisper_refuses_it_refuses_in_words() -> None:
    whisper = MlxWhisper()
    original = whisper.supports(*page(repo="openai/whisper-demo", library="transformers", tags=()))
    assert not original.ok and "not one packaged for the Mac" in original.note
    old = whisper.supports(*page(weights="weights.npz"))
    assert not old.ok and "no weights.safetensors beside its config.json" in old.note
    code = whisper.supports(*page(custom_code=True))
    assert not code.ok and code.note == files.NEEDS_CODE
    chat = whisper.supports(*page(pipeline="image-text-to-text", tags=("mlx", "mlx-vlm")))
    assert not chat.ok and chat.note == "MLX Whisper runs speech-to-text models only."


def test_a_model_that_reads_pictures_is_still_mlx_vlms() -> None:
    kind, support = kinds.choose(
        *page(pipeline="image-text-to-text", tags=("mlx", "mlx-vlm"), weights="model.safetensors"),
        REAL,
    )
    assert kind is not None and kind.name == "mlx-vlm" and support.ok


def test_mlx_whisper_is_installed_like_the_others_and_never_served(tmp_path: Path) -> None:
    whisper = MlxWhisper()
    folder = tmp_path / "mlx-whisper" / WHISPER_VERSION
    steps = whisper.install_steps(folder, WHISPER_VERSION, "uv")
    assert steps[1][-1] == "mlx-whisper==0.4.3"
    assert "import mlx_whisper;" in whisper.check_step(folder)[2]
    assert "import mlx_vlm.server;" in MlxVlm().check_step(folder)[2]
    assert whisper.supported_here("Darwin", "arm64") is None
    assert whisper.supported_here("Linux", "x86_64") is not None
    with pytest.raises(RuntimeError, match="not started by the model server"):
        whisper.serve(folder, tmp_path, "", 9000, "key", tmp_path)


def test_every_kind_says_whether_it_writes_down_speech() -> None:
    from framefound.local_models import fake

    assert [kind.speech for kind in REAL.values()] == [False, False, True]
    assert not fake.DemoKind().speech and not fake.DemoGgufKind().speech


# --- the provider ------------------------------------------------------------------


ANSWER: dict[str, Any] = {
    "language": "en",
    "duration_s": 61.5,
    "load_seconds": 1.25,
    "seconds": 4.5,
    "peak_memory_gb": 2.75,
    "segments": [
        {
            "start": 0.0,
            "end": 3.2,
            "text": " George E. Ley Company built this.",
            "avg_logprob": -0.2,
            "no_speech_prob": 0.01,
            "compression_ratio": 1.1,
            "words": [
                {"start": 0.0, "end": 0.4, "word": " George"},
                {"start": 0.4, "end": 0.6, "word": " E."},
                {"start": 0.6, "end": 0.9, "word": " Ley"},
            ],
        },
        {
            # Invented over music: unsure and probably not speech.
            "start": 30.0,
            "end": 32.0,
            "text": " la la la",
            "avg_logprob": -1.4,
            "no_speech_prob": 0.9,
            "compression_ratio": 1.0,
            "words": [],
        },
        {
            "start": 40.0,
            "end": 41.0,
            "text": " Thanks for watching!",
            "avg_logprob": -0.1,
            "no_speech_prob": 0.0,
            "compression_ratio": 1.0,
            "words": [],
        },
    ],
}


class Child:
    """Stands in for MLX Whisper's Python: records what it was asked and
    writes the answer where the request says."""

    def __init__(self, answer: object = ANSWER, code: int = 0, stderr: str = "") -> None:
        self.answer, self.code, self.stderr = answer, code, stderr
        self.calls: list[tuple[list[str], dict[str, Any], dict[str, str]]] = []

    def __call__(
        self, argv: Sequence[str], request: str, env: Mapping[str, str], timeout: float
    ) -> "subprocess.CompletedProcess[str]":
        asked = json.loads(request)
        self.calls.append((list(argv), asked, dict(env)))
        if self.code == 0 and self.answer is not None:
            Path(asked["out"]).write_text(json.dumps(self.answer), encoding="utf-8")
        return subprocess.CompletedProcess(list(argv), self.code, "", self.stderr)


def provider(tmp_path: Path, child: Child) -> transcription.MlxWhisperProvider:
    return transcription.MlxWhisperProvider(
        tmp_path / "venv" / "bin" / "python",
        tmp_path / "model",
        "mlx-whisper/0.4.3/mlx-community/whisper-demo-turbo@5555555",
        run=child,
        scratch=tmp_path / "scratch",
    )


def test_the_graphics_chip_answers_in_the_one_transcript_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "must-not-reach-the-child")
    monkeypatch.setenv("HF_TOKEN", "must-not-reach-the-child")
    child = Child()
    mlx = provider(tmp_path, child)
    heard = mlx.transcribe(tmp_path / "clip.wav", "George E. Ley Company, Mallick")

    argv, asked, env = child.calls[0]
    assert argv == [str(tmp_path / "venv" / "bin" / "python"), str(transcription.MLX_CHILD)]
    assert asked["audio"] == str(tmp_path / "clip.wav")
    assert asked["model"] == str(tmp_path / "model")  # a folder, never a name
    assert asked["hints"] == "George E. Ley Company, Mallick"
    # Nothing of framefound.env, and it can fetch nothing.
    assert "FRAMEFOUND_SECRET_KEY" not in env and "HF_TOKEN" not in env
    assert env["HF_HUB_OFFLINE"] == "1"

    assert heard.model_name == "mlx-whisper/0.4.3/mlx-community/whisper-demo-turbo@5555555"
    assert heard.language == "en" and heard.duration_s == 61.5
    # The cue invented over music and the closing-credits phrase are dropped
    # by the same guards as the processor engine's.
    assert [seg.text for seg in heard.segments] == ["George E. Ley Company built this."]
    assert [word.text for word in heard.segments[0].words] == ["George", "E.", "Ley"]
    assert heard.segments[0].words[2].start_s == 0.6
    assert mlx.last_run == transcription.MlxRun(4.5, 1.25, 2.75)
    # Its scratch folder is emptied.
    assert list((tmp_path / "scratch").iterdir()) == []


@pytest.mark.parametrize(
    ("child", "said"),
    [
        (Child(code=1, stderr="Traceback\nValueError: no weights"), "no weights"),
        (Child(answer=None), "left no answer"),
        (Child(answer=["not", "a", "mapping"]), "not in the form expected"),
    ],
)
def test_a_child_that_fails_says_so(tmp_path: Path, child: Child, said: str) -> None:
    with pytest.raises(transcription.TranscriptionUnavailable, match=said):
        provider(tmp_path, child).transcribe(tmp_path / "clip.wav")


def test_a_child_that_hangs_or_is_missing_is_unavailable(tmp_path: Path) -> None:
    def hangs(*_args: Any) -> Any:
        raise subprocess.TimeoutExpired("python", 1)

    mlx = transcription.MlxWhisperProvider(tmp_path / "python", tmp_path, "m", run=hangs)
    with pytest.raises(transcription.TranscriptionUnavailable):
        mlx.transcribe(tmp_path / "clip.wav")


class Processor:
    def __init__(self) -> None:
        self.heard: list[Path] = []

    def transcribe(self, source: Path, hints: str | None = None) -> Any:
        self.heard.append(source)
        return transcription.TranscriptionResult("en", 1.0, 2.0, "faster-whisper/small", [])


def test_the_processor_is_behind_the_graphics_chip_for_every_file(tmp_path: Path) -> None:
    processor = Processor()
    both = transcription.WithFallback(provider(tmp_path, Child(code=1)), processor)
    assert both.transcribe(tmp_path / "clip.wav").model_name == "faster-whisper/small"
    assert processor.heard == [tmp_path / "clip.wav"]

    fine = transcription.WithFallback(provider(tmp_path, Child()), processor)
    assert fine.transcribe(tmp_path / "other.wav").model_name.startswith("mlx-whisper/")
    assert processor.heard == [tmp_path / "clip.wav"]


def test_the_child_speaks_the_agreed_form(tmp_path: Path) -> None:
    """The real child file, run by a real Python, with stand-in `mlx` and
    `mlx_whisper` packages: what it is asked and what it writes are what
    `MlxWhisperProvider` sends and reads."""
    stand_ins = tmp_path / "site"
    (stand_ins / "mlx").mkdir(parents=True)
    (stand_ins / "mlx_whisper").mkdir()
    (stand_ins / "mlx" / "__init__.py").write_text("")
    (stand_ins / "mlx" / "core.py").write_text(
        "float16 = 'float16'\ndef get_peak_memory():\n    return 2_500_000_000\n"
    )
    (stand_ins / "mlx_whisper" / "__init__.py").write_text("from .transcribe import transcribe\n")
    (stand_ins / "mlx_whisper" / "transcribe.py").write_text(
        textwrap.dedent(
            """
            import json, os
            class ModelHolder:
                @classmethod
                def get_model(cls, path, dtype):
                    return object()
            def transcribe(audio, **options):
                with open(os.environ["SEEN"], "w") as seen:
                    json.dump({k: v for k, v in options.items()}, seen)
                return {"language": "en", "text": " hello there", "segments": [{
                    "start": 0.0, "end": 1.0, "text": " hello there",
                    "avg_logprob": -0.1, "no_speech_prob": 0.0, "compression_ratio": 1.0,
                    "words": [{"word": " hello", "start": 0.0, "end": 0.5, "probability": 0.9},
                              {"word": " there", "start": 0.5, "end": 1.0, "probability": 0.9}],
                }]}
            """
        )
    )
    (stand_ins / "mlx_whisper" / "audio.py").write_text(
        "SAMPLE_RATE = 16000\ndef load_audio(path):\n    return [0.0] * 32000\n"
    )
    seen = tmp_path / "seen.json"

    def run(
        argv: Sequence[str], request: str, env: Mapping[str, str], timeout: float
    ) -> "subprocess.CompletedProcess[str]":
        child_env = {**env, "PYTHONPATH": str(stand_ins), "SEEN": str(seen)}
        return subprocess.run(  # noqa: S603 - this repository's own file
            list(argv), input=request, capture_output=True, text=True, env=child_env, check=False
        )

    mlx = transcription.MlxWhisperProvider(
        Path(sys.executable), tmp_path / "model", "mlx-whisper/test", run=run, scratch=tmp_path
    )
    heard = mlx.transcribe(tmp_path / "clip.wav", "Mallick, Corey")

    assert [seg.text for seg in heard.segments] == ["hello there"]
    assert [word.text for word in heard.segments[0].words] == ["hello", "there"]
    assert heard.duration_s == 2.0
    assert mlx.last_run is not None and mlx.last_run.peak_memory_gb == 2.5
    options = json.loads(seen.read_text())
    assert options["path_or_hf_repo"] == str(tmp_path / "model")
    assert options["word_timestamps"] is True
    assert options["condition_on_previous_text"] is False
    assert options["initial_prompt"] == "Mallick, Corey"
    assert options["verbose"] is None


# --- which engine ------------------------------------------------------------------


def model(memory_gb: float = 3.0) -> speech_engine.SpeechModel:
    return speech_engine.SpeechModel(
        uuid.uuid4(),
        "mlx-whisper/0.4.3/demo@5555555",
        memory_gb,
        Path("python"),
        Path("m"),
        "0.4.3",
    )


def chosen(**more: Any) -> speech_engine.Choice:
    given: dict[str, Any] = {
        "on": "automatic",
        "compute": "cpu",
        "model": model(),
        "problem": None,
        "budgets": BUDGETS,
        "now": NOON,
        "paused": False,
        "loaded_gb": 0.0,
    }
    return speech_engine.choose(**{**given, **more})


def test_an_install_that_sets_nothing_transcribes_as_it_always_has() -> None:
    assert chosen(model=None).engine == "processor"
    assert chosen(model=None, compute="cuda").engine == "cuda"


def test_the_processor_is_the_processor_whatever_else_is_true() -> None:
    assert chosen(on="processor").engine == "processor"
    assert chosen(on="processor", compute="cuda").engine == "processor"


def test_the_graphics_chip_is_used_when_the_model_fits_the_budget_in_force() -> None:
    for on in ("automatic", "graphics"):
        choice = chosen(on=on)
        assert choice.engine == "mlx" and choice.model is not None
    too_big_by_day = chosen(on="graphics", model=model(20.0))
    assert too_big_by_day.engine == "processor"
    assert "more than the budget in force (16 GB)" in too_big_by_day.reason
    assert chosen(on="graphics", model=model(20.0), now=NIGHT).engine == "mlx"


def test_a_pause_holds_the_graphics_chip_and_not_the_transcript() -> None:
    paused = chosen(on="graphics", paused=True)
    assert paused.engine == "processor" and "paused" in paused.reason


def test_automatic_counts_what_the_looker_or_editor_has_loaded() -> None:
    crowded = chosen(loaded_gb=14.0)
    assert crowded.engine == "processor" and "is loaded" in crowded.reason
    assert chosen(loaded_gb=12.0).engine == "mlx"
    assert chosen(loaded_gb=14.0, now=NIGHT).engine == "mlx"
    # "Graphics chip" is the owner's word: it is used under the rules every
    # model runs by (its own need against the budget), whatever is loaded.
    assert chosen(on="graphics", loaded_gb=14.0).engine == "mlx"


def test_a_model_that_cannot_run_gives_its_reason() -> None:
    choice = chosen(model=None, problem="MLX Whisper is not installed yet.", on="graphics")
    assert choice.engine == "processor" and choice.reason == "MLX Whisper is not installed yet."


# --- through the page ----------------------------------------------------------------


def whisper_pages() -> list[dict[str, Any]]:
    common = {"private": False, "disabled": False, "gated": False}
    return [
        {
            **common,
            "id": WHISPER,
            "author": "mlx-community",
            "sha": WHISPER_BUILD,
            "lastModified": "2026-10-01T00:00:00.000Z",
            "library_name": "mlx",
            "pipeline_tag": "automatic-speech-recognition",
            "tags": ["mlx", "whisper", "license:mit", f"base_model:{WHISPER_BASE}"],
            "cardData": {"base_model": WHISPER_BASE, "license": "mit"},
            "config": {},
            "siblings": [
                {"rfilename": "README.md", "size": 600},
                {"rfilename": "config.json", "size": 300},
                {
                    "rfilename": "weights.safetensors",
                    "size": 1_600_000_000,
                    "lfs": {"sha256": "5a" * 32, "size": 1_600_000_000},
                },
            ],
        },
        {
            **common,
            "id": WHISPER_BASE,
            "author": "openai",
            "sha": "6" * 40,
            "lastModified": "2026-09-01T00:00:00.000Z",
            "library_name": "transformers",
            "pipeline_tag": "automatic-speech-recognition",
            "tags": ["transformers", "whisper", "license:mit"],
            "cardData": {"license": "mit"},
            "config": {},
            "siblings": [{"rfilename": "README.md", "size": 600}],
        },
    ]


async def with_whisper(place: Site, *, installed: bool = True) -> str:
    """A Mac with MLX Whisper among its kinds and a speech model downloaded."""
    place.kinds["mlx-whisper"] = MlxWhisper()
    for payload in whisper_pages():
        place.hub.payloads[payload["id"]] = payload
    place.hub.shrink(WHISPER)
    makers = ["google", "allenai", "nvidia", "apple", "openai"]
    saved = await place.client.put(f"{URL}/publishers", json={"makers": makers})
    assert saved.status_code == 200, saved.text
    if installed:
        runtimes.install(MlxWhisper(), WHISPER_VERSION, place.runtimes, run=installer())
        runtimes.activate(place.runtimes, "mlx-whisper", WHISPER_VERSION)
    build = place.hub.payloads[WHISPER]["sha"]
    return await place.installed(WHISPER, build)


def fake_child(monkeypatch: pytest.MonkeyPatch, child: Child) -> None:
    monkeypatch.setattr(
        transcription.MlxWhisperProvider.__init__, "__kwdefaults__", {"run": child, "scratch": None}
    )


def no_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The sample is "cut" without ffmpeg; what was asked for is recorded."""
    cut: list[str] = []

    def sample(src: Path, dst: Path, seconds: int) -> None:
        cut.append(f"{src.name}:{seconds}")
        dst.write_bytes(b"RIFF")

    def tone(dst: Path, seconds: int) -> None:
        cut.append(f"tone:{seconds}")
        dst.write_bytes(b"RIFF")

    monkeypatch.setattr(ffmpeg, "speech_sample", sample)
    monkeypatch.setattr(ffmpeg, "speech_tone", tone)
    return cut


async def a_clip_with_sound(place: Site) -> uuid.UUID:
    """The newest clip in the catalogue, with its proxy on this machine."""
    async with place.factory() as db:
        library = Library(name="GELCO", root_path=str(place.tmp))
        db.add(library)
        await db.flush()
        clip = Asset(
            library_id=library.id,
            relative_path="Interview/MVI_5249.MP4",
            filename="MVI_5249.MP4",
            extension="mp4",
            media_type="video",
            size_bytes=1,
            mtime=datetime(2026, 12, 10),  # noqa: DTZ001 - as the scanner stores it
            audio_codec="aac",
            video_codec="h264",
            processing_status="ready",
        )
        db.add(clip)
        await db.commit()
        proxy = shots.proxy_path(get_settings().data_dir, clip.id)
        proxy.parent.mkdir(parents=True, exist_ok=True)
        proxy.write_bytes(b"proxy")
        return clip.id


async def test_a_speech_model_is_checked_by_the_same_publisher_rules(site: Site) -> None:
    site.kinds["mlx-whisper"] = MlxWhisper()
    for payload in whisper_pages():
        site.hub.payloads[payload["id"]] = payload
    refused = (await site.client.post(f"{URL}/preflight", json={"name": WHISPER})).json()
    assert refused["ok"] is False  # its maker is not on the list yet
    assert any("openai" in problem for problem in refused["problems"]), refused["problems"]

    await site.client.put(
        f"{URL}/publishers", json={"makers": ["google", "allenai", "nvidia", "apple", "openai"]}
    )
    card = (await site.client.post(f"{URL}/preflight", json={"name": WHISPER})).json()
    assert card["ok"] is True, card
    assert card["runtime"]["name"] == "mlx-whisper" and card["takes"] == ["audio"]


async def test_a_speech_model_is_never_given_a_role(site: Site) -> None:
    model_id = await with_whisper(site)
    listed = next(row for row in (await site.overview())["models"] if row["id"] == model_id)
    assert listed["takes"] == ["audio"] and listed["runtime"] == "mlx-whisper"
    assert listed["role_problems"] == {
        "looker": "It does not read pictures.",
        "editor": "It does not take text.",
    }
    for role in ROLES:
        given = await site.client.put(f"{URL}/roles/{role}", json={"model_id": model_id})
        assert given.status_code == 409, given.text
    runtime = next(
        row for row in (await site.overview())["runtimes"] if row["name"] == "mlx-whisper"
    )
    assert runtime["speech"] is True and runtime["label"] == "MLX Whisper"


async def test_the_two_settings_are_saved_and_refused_in_words(site: Site) -> None:
    before = await site.overview()
    assert before["settings"]["speech_on"] == "automatic"
    assert before["settings"]["speech_model_id"] is None
    assert before["speech"]["engine"] == "processor"
    assert before["speech"]["reason"] == speech_engine.NO_MODEL

    bad = await site.client.put(f"{URL}/settings", json={"speech_on": "the cloud"})
    assert bad.status_code == 400 and message(bad) == api.BAD_SPEECH_ON
    gone = await site.client.put(f"{URL}/settings", json={"speech_model_id": str(uuid.uuid4())})
    assert gone.status_code == 400 and message(gone) == api.NO_SUCH_SPEECH_MODEL
    looker = await site.installed()
    wrong = await site.client.put(f"{URL}/settings", json={"speech_model_id": looker})
    assert wrong.status_code == 400 and message(wrong) == speech_engine.NOT_A_SPEECH_MODEL

    model_id = await with_whisper(site)
    saved = await site.client.put(
        f"{URL}/settings", json={"speech_on": "graphics", "speech_model_id": model_id}
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["speech_on"] == "graphics"
    assert saved.json()["settings"]["speech_model_id"] == model_id
    assert (await site.events())[-1] == "local_models.settings_updated"

    now = (await site.overview())["speech"]
    assert now["engine"] == "mlx"
    assert now["reason"].startswith("Speech to text runs on the Apple graphics chip with ")

    cleared = await site.client.put(f"{URL}/settings", json={"speech_model_id": ""})
    assert cleared.json()["settings"]["speech_model_id"] is None
    assert (await site.overview())["speech"]["engine"] == "processor"


async def test_the_sentence_says_why_the_graphics_chip_is_not_used(site: Site) -> None:
    model_id = await with_whisper(site, installed=False)
    await site.client.put(f"{URL}/settings", json={"speech_model_id": model_id})
    assert (await site.overview())["speech"] == {
        "engine": "processor",
        "reason": "MLX Whisper is not installed yet. Install it under Software.",
        "processor": "faster-whisper/small",
        "processor_problem": None,
        "test": None,
        "redo": None,
        "redo_result": None,
        "compare": None,
        "compare_result": None,
    }
    runtimes.install(MlxWhisper(), WHISPER_VERSION, site.runtimes, run=installer())
    runtimes.activate(site.runtimes, "mlx-whisper", WHISPER_VERSION)
    assert (await site.overview())["speech"]["engine"] == "mlx"

    await site.needs(model_id, 20.0)
    assert "more than the budget in force (8 GB)" in (await site.overview())["speech"]["reason"]
    await site.needs(model_id, 3.0)

    await site.client.put(f"{URL}/settings", json={"paused": True})
    assert "paused" in (await site.overview())["speech"]["reason"]
    await site.client.put(f"{URL}/settings", json={"paused": False})

    await site.client.put(f"{URL}/publishers", json={"makers": ["google"]})
    assert (await site.overview())["speech"]["reason"].startswith(
        "The speech-to-text model is no longer approved: "
    )
    await site.client.put(f"{URL}/publishers", json={"makers": ["google", "openai"]})

    site.machine = "x86_64"
    assert (await site.overview())["speech"][
        "reason"
    ] == "MLX models need a Mac with Apple silicon."


async def test_a_speech_models_test_runs_it_on_a_minute_of_the_newest_clip(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id = await with_whisper(site)
    clip = await a_clip_with_sound(site)
    child = Child()
    fake_child(monkeypatch, child)
    cut = no_ffmpeg(monkeypatch)

    asked = await site.client.post(f"{URL}/models/{model_id}/test")
    assert asked.status_code == 202, asked.text
    await site.drain()

    test = next(row for row in (await site.overview())["models"] if row["id"] == model_id)["test"]
    assert test["state"] == "done", test
    assert test["kind"] == "speech" and test["engine"] == "mlx"
    assert test["sample"] == {
        "asset_id": str(clip),
        "media_type": "video",
        "filename": "MVI_5249.MP4",
        "label": speech_sample.NEWEST,
    }
    assert test["answer"] == {"heard": "George E. Ley Company built this.", "words": 3}
    assert (test["seconds"], test["load_seconds"]) == (4.5, 1.25)
    assert (test["memory_gb"], test["memory_source"]) == (2.75, "runtime")
    assert test["audio_seconds"] == 61.5
    assert test["runtime"] == "mlx-whisper" and test["runtime_version"] == WHISPER_VERSION
    assert test["written_by"] == f"mlx-whisper/0.4.3/{WHISPER}@{test['model']['revision_short']}"
    assert cut == [f"{clip}.mp4:60"] or cut[0].endswith(":60")
    # The model server was never asked to load it.
    assert site.server.status()["state"] == "idle"
    # What it was seen to use is what the budgets are judged against from now on.
    row = next(found for found in await site.models() if str(found.id) == model_id)
    assert row.measured_memory_gb == 2.75 and row.last_loaded_with == "mlx-whisper/0.4.3"
    _argv, request, _env = child.calls[0]
    assert Path(request["model"]).name and Path(request["model"], "config.json").is_file()


async def test_a_speech_models_test_waits_for_the_window_when_it_only_fits_overnight(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id = await with_whisper(site)
    await site.needs(model_id, 10.1)
    child = Child()
    fake_child(monkeypatch, child)
    no_ffmpeg(monkeypatch)

    asked = await site.client.post(f"{URL}/models/{model_id}/test")
    assert asked.status_code == 202, asked.text
    await site.drain()

    test = next(row for row in (await site.overview())["models"] if row["id"] == model_id)["test"]
    assert test["state"] == "waiting" and "21:30" in test["message"], test
    assert child.calls == []  # nothing was loaded by day


async def test_try_it_on_a_sample_runs_whatever_the_settings_give(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut = no_ffmpeg(monkeypatch)
    processor = Processor()
    monkeypatch.setattr(transcription, "_provider", processor)

    first = await site.client.post(f"{URL}/speech/test")
    assert first.status_code == 202, first.text
    again = await site.client.post(f"{URL}/speech/test")
    assert again.status_code == 409 and message(again) == api.SPEECH_TRY_WAITING
    await site.drain()
    tried = (await site.overview())["speech"]["test"]
    assert tried["state"] == "done", tried
    assert tried["kind"] == "speech" and tried["engine"] == "processor"
    assert tried["engine_reason"] == speech_engine.NO_MODEL
    assert tried["written_by"] == "faster-whisper/small"
    assert tried["sample"]["label"] == speech_sample.TONE and cut == ["tone:10"]
    assert tried["memory_source"] == "process" and tried["memory_gb"] > 0
    assert len(processor.heard) == 1

    model_id = await with_whisper(site)
    await site.client.put(f"{URL}/settings", json={"speech_model_id": model_id})
    child = Child()
    fake_child(monkeypatch, child)
    assert (await site.client.post(f"{URL}/speech/test")).status_code == 202
    await site.drain()
    tried = (await site.overview())["speech"]["test"]
    assert tried["state"] == "done" and tried["engine"] == "mlx"
    assert (tried["seconds"], tried["memory_gb"]) == (4.5, 2.75)
    assert len(processor.heard) == 1  # the processor was not asked this time
    assert "local_models.speech_tried" in await site.events()


async def test_a_try_that_fails_says_so_rather_than_reporting_the_processor(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id = await with_whisper(site)
    await site.client.put(f"{URL}/settings", json={"speech_model_id": model_id})
    no_ffmpeg(monkeypatch)
    fake_child(monkeypatch, Child(code=1, stderr="RuntimeError: metal is not available"))
    await site.client.post(f"{URL}/speech/test")
    await site.drain()
    tried = (await site.overview())["speech"]["test"]
    assert tried["state"] == "failed"
    assert "metal is not available" in tried["message"]


async def test_a_reader_sees_speech_to_text_and_cannot_change_it(site: Site) -> None:
    reader = await site.reader()
    assert (await site.overview(reader))["speech"]["engine"] == "processor"
    assert (await reader.post(f"{URL}/speech/test")).status_code == 403
    assert (await reader.put(f"{URL}/settings", json={"speech_on": "processor"})).status_code == 403
    await reader.aclose()


def test_the_lane_knows_the_try() -> None:
    from framefound.local_models import jobs

    assert "speech_test" in jobs.registered()


# --- the transcription worker --------------------------------------------------------


async def test_the_worker_gives_a_file_to_the_engine_the_page_chose(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from framefound.processing import tasks

    processor = Processor()
    monkeypatch.setattr(transcription, "_provider", processor)
    clip = Asset(id=uuid.uuid4(), filename="MVI_5249.MP4")

    async with site.factory() as db:
        assert await tasks._speech_provider(db, clip) is processor

    model_id = await with_whisper(site)
    await site.client.put(f"{URL}/settings", json={"speech_model_id": model_id})
    monkeypatch.setattr(speech_engine, "kinds", lambda _settings=None: site.kinds)
    monkeypatch.setattr(speech_engine.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(speech_engine.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(speech_engine, "_status", lambda _settings: _no_status())
    child = Child()
    fake_child(monkeypatch, child)

    async with site.factory() as db:
        engine = await tasks._speech_provider(db, clip)
    assert isinstance(engine, transcription.WithFallback)
    heard = engine.transcribe(site.tmp / "clip.wav", "Mallick")
    assert heard.model_name.startswith(f"mlx-whisper/0.4.3/{WHISPER}@")
    assert child.calls[0][1]["hints"] == "Mallick" and processor.heard == []

    await site.client.put(f"{URL}/settings", json={"speech_on": "processor"})
    async with site.factory() as db:
        assert await tasks._speech_provider(db, clip) is processor


async def _no_status() -> None:
    return None


async def test_a_question_that_cannot_be_answered_is_the_processors(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from framefound.processing import tasks

    processor = Processor()
    monkeypatch.setattr(transcription, "_provider", processor)

    async def broken(*_args: Any, **_more: Any) -> Any:
        raise RuntimeError("the settings row could not be read")

    monkeypatch.setattr(speech_engine, "decide", broken)
    async with site.factory() as db:
        assert await tasks._speech_provider(db, Asset(id=uuid.uuid4())) is processor


async def test_in_the_containers_compute_decides_and_the_database_is_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("FRAMEFOUND_RUNTIMES_DIR", raising=False)
    monkeypatch.delenv("FRAMEFOUND_LOCAL_AI_DEMO", raising=False)
    get_settings.cache_clear()
    try:
        choice = await speech_engine.decide(None)  # type: ignore[arg-type]
        assert choice.engine == "processor"
        monkeypatch.setenv("FRAMEFOUND_COMPUTE", "cuda")
        get_settings.cache_clear()
        assert (await speech_engine.decide(None)).engine == "cuda"  # type: ignore[arg-type]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- the sample, with the real ffmpeg -------------------------------------------------


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_the_sample_is_the_first_seconds_as_whisper_wants_them(tmp_path: Path) -> None:
    tone = tmp_path / "tone.wav"
    ffmpeg.speech_tone(tone, 3)
    with wave.open(str(tone)) as read:
        assert (read.getframerate(), read.getnchannels()) == (16000, 1)
        assert read.getnframes() == 3 * 16000
    cut = tmp_path / "cut.wav"
    ffmpeg.speech_sample(tone, cut, 1)
    with wave.open(str(cut)) as read:
        assert (read.getframerate(), read.getnchannels()) == (16000, 1)
        assert read.getnframes() == 16000


async def test_the_stored_settings_load_with_or_without_the_new_keys(site: Site) -> None:
    from framefound.db.models import AppSetting
    from framefound.local_models.settings_store import CONFIG_KEY, load_config

    await site.client.put(f"{URL}/settings", json={"idle_unload_minutes": 7})
    async with site.factory() as db:
        row = await db.get(AppSetting, CONFIG_KEY)
        assert row is not None
        stored = dict(row.value)
        assert stored["speech_on"] == "automatic" and stored["speech_model_id"] == ""
        # A row from before these settings existed.
        for key in ("speech_on", "speech_model_id"):
            stored.pop(key)
        await db.execute(
            update(AppSetting).where(AppSetting.key == CONFIG_KEY).values(value=stored)
        )
        await db.commit()
    async with site.factory() as db:
        config = await load_config(db)
        assert (config.speech_on, config.speech_model_id) == ("automatic", "")
        assert config.idle_unload_minutes == 7
        assert (await db.scalars(select(LocalAiJob))).all() == []
        assert (await db.scalars(select(LocalModel))).all() == []
        assert registry.INSTALLED == "installed"
