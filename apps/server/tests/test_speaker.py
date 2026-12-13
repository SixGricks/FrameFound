"""The Speaker: a script read aloud, and the mark every such file carries (ADR-0029).

A model that reads text aloud is added, checked and downloaded like every
other model (the `kokoro-onnx` kind). Its voices are `.bin` files, a suffix
every other model is refused for: these tests hold the exception to voices
by name and size. What it makes is a WAV that says, in its own metadata and
in a row of the catalogue, that it is a synthetic voice; nothing here can
make one that does not.

No real model is run here: the program is stood in for by a function that
writes a second of silence where it was told to.
"""

import io
import json
import struct
import uuid
import wave
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
import test_local_models_api as page_tests
from sqlalchemy import select
from test_local_models_api import URL, Site, installer

from framefound.ai import speaker, synthetic_wav
from framefound.config import get_settings
from framefound.db.models import Library, LocalAiJob, SpokenAudio
from framefound.local_models import files, kinds, runtimes
from framefound.local_models.hub import RepoFile, RepoInfo
from framefound.local_models.kinds import (
    FasterWhisper,
    KokoroOnnx,
    LlamaCpp,
    MlxVlm,
    MlxWhisper,
    OnnxSearch,
)

site = page_tests.site

KOKORO = "onnx-community/Kokoro-82M-demo-ONNX"
KOKORO_BASE = "hexgrad/Kokoro-82M-demo"
BUILD = "6" * 40
VERSION = "0.6.1"
SPEAKER = f"{URL}/speaker"
REAL = {
    MlxVlm.name: MlxVlm(),
    LlamaCpp.name: LlamaCpp(),
    MlxWhisper.name: MlxWhisper(),
    FasterWhisper.name: FasterWhisper(),
    OnnxSearch.name: OnnxSearch(),
    KokoroOnnx.name: KokoroOnnx(),
}
ONNX_HEAD = b"\x08\x08" + b"\x00" * 100
# One voice: 510 rows of 256 numbers.
VOICE_BYTES = 510 * files.VOICE_ROW_BYTES


def listed(*, without: tuple[str, ...] = (), extra: tuple[RepoFile, ...] = ()) -> Any:
    found = (
        RepoFile("config.json", 2000, None, "c" * 40),
        RepoFile("tokenizer.json", 3000, None, "e" * 40),
        RepoFile("onnx/model.onnx", 326_000_000, "a" * 64, None),
        RepoFile("onnx/model_q8f16.onnx", 86_000_000, "9" * 64, None),
        RepoFile("voices/af_heart.bin", VOICE_BYTES, "8" * 64, None),
        RepoFile("voices/bm_george.bin", VOICE_BYTES, "7" * 64, None),
        RepoFile("voices/zf_xiaobei.bin", VOICE_BYTES, "6" * 64, None),
        RepoFile("README.md", 900, None, "d" * 40),
        *extra,
    )
    return tuple(file for file in found if file.path not in without)


def page(
    found: Any = None,
    *,
    pipeline: str = "text-to-speech",
    repo_id: str = KOKORO,
    custom_code: bool = False,
) -> tuple[RepoInfo, files.FilePlan]:
    found = listed() if found is None else found
    info = RepoInfo(
        repo_id=repo_id,
        revision=BUILD,
        publisher="onnx-community",
        private=False,
        disabled=False,
        gated="",
        bases=(KOKORO_BASE,),
        licence="apache-2.0",
        licence_name="",
        licence_url=None,
        library="transformers.js",
        pipeline=pipeline,
        tags=("onnx", "text-to-speech"),
        custom_code=custom_code,
        modified_at=None,
        files=found,
    )
    return info, files.plan_files(found)


def silence(seconds: float = 1.0, rate: int = 24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x01\x00" * int(seconds * rate))
    return out.getvalue()


def sound_of(wav: bytes) -> bytes:
    with wave.open(io.BytesIO(wav), "rb") as handle:
        return handle.readframes(handle.getnframes())


# --- what may come onto the disk ----------------------------------------------------


def test_a_voice_is_kept_by_its_name_and_size_and_no_other_bin_is() -> None:
    others = (
        RepoFile("voices/af_odd.bin", VOICE_BYTES + 1, "5" * 64, None),
        RepoFile("voices/huge_voice.bin", 40_000_000, "4" * 64, None),
        RepoFile("voices.bin", VOICE_BYTES, "3" * 64, None),
        RepoFile("pytorch_model.bin", 300_000_000, "2" * 64, None),
    )
    plan = files.plan_files(listed(extra=others))
    kept = {file.path for file in plan.keep}
    assert {"voices/af_heart.bin", "voices/bm_george.bin", "voices/zf_xiaobei.bin"} <= kept
    assert not kept & {file.path for file in others}
    assert sorted(file.path for file in plan.weights) == [
        "onnx/model.onnx",
        "onnx/model_q8f16.onnx",
    ]
    assert not plan.problems


def test_without_voices_beside_it_the_one_file_model_is_not_kept() -> None:
    # A search model's repository often has an `onnx/model.onnx` too: a
    # copy nobody here runs. Only voices beside it make it a Speaker's.
    plan = files.plan_files(listed(without=tuple(f"voices/{n}.bin" for n in VOICES_LISTED)))
    assert plan.weights == ()


VOICES_LISTED = ("af_heart", "bm_george", "zf_xiaobei")


def test_a_speakers_model_that_does_not_begin_as_onnx_is_thrown_away(tmp_path: Path) -> None:
    path = tmp_path / "model.onnx"
    path.write_bytes(b"\x80\x04\x95" + b"\x00" * 40)
    wrong = files.check_file(path, RepoFile("onnx/model.onnx", 43, None, None))
    assert wrong == "onnx/model.onnx is not an ONNX model, so it was thrown away."


# --- the kind -------------------------------------------------------------------


def test_a_kokoro_build_goes_to_the_speakers_program_with_english_voices_only() -> None:
    info, plan = page()
    kind, support = kinds.choose(info, plan, REAL)
    assert kind is not None and kind.name == "kokoro-onnx"
    assert kind.speaks and not kind.speech and not kind.search
    assert support.ok and support.takes == ("speak",)
    assert [variant.id for variant in support.variants] == ["model", "model_q8f16"]
    full = support.variants[0]
    paths = {file.path for file in full.files}
    assert "onnx/model.onnx" in paths and "onnx/model_q8f16.onnx" not in paths
    assert {"voices/af_heart.bin", "voices/bm_george.bin"} <= paths
    # The install is English only: other languages' voices are not fetched.
    assert "voices/zf_xiaobei.bin" not in paths
    assert full.weights_bytes == 326_000_000
    assert kind.prefer([(variant, "day") for variant in support.variants]) == "model"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"pipeline": "text-generation"}, "does not say it is one"),
        ({"repo_id": "onnx-community/another-voice-ONNX"}, "not a Kokoro model"),
        ({"custom_code": True}, "program code"),
    ],
)
def test_what_the_speakers_program_refuses(change: dict[str, Any], says: str) -> None:
    support = KokoroOnnx().supports(*page(**change))
    assert not support.ok and says in support.note


def test_a_build_with_no_english_voice_is_refused() -> None:
    found = listed(without=("voices/af_heart.bin", "voices/bm_george.bin"))
    support = KokoroOnnx().supports(*page(found))
    assert not support.ok and "no English voice" in support.note


def test_voices_are_named_for_the_page() -> None:
    assert kinds.voice_label("af_heart") == "Heart, American, female"
    assert kinds.voice_label("bm_george") == "George, British, male"
    assert kinds.voice_label("zf_xiaobei") is None
    assert kinds.voice_label("heart") is None


# --- the mark -------------------------------------------------------------------


def test_the_mark_is_in_the_file_and_the_sound_is_not_touched() -> None:
    plain = silence()
    made = synthetic_wav.marked(
        plain, model="pub/model@abc1234", voice="af_heart", made="2026-12-13"
    )
    mark = synthetic_wav.read_mark(made)
    assert mark is not None and mark.synthetic
    assert mark.comment.startswith(
        "Synthetic voice. Generated by FrameFound with pub/model@abc1234"
    )
    assert mark.software == "FrameFound" and mark.made == "2026-12-13"
    assert "af_heart" in mark.voice and "synthetic" in mark.voice
    assert sound_of(made) == sound_of(plain)
    # The file says how long it is, to the byte.
    assert struct.unpack_from("<I", made, 4)[0] == len(made) - 8
    assert synthetic_wav.read_mark(plain) is None


def test_marking_twice_leaves_one_mark() -> None:
    once = synthetic_wav.marked(silence(), model="m", voice="af_heart", made="2026-12-13")
    twice = synthetic_wav.marked(once, model="m", voice="af_heart", made="2026-12-13")
    assert twice == once and twice.count(b"LIST") == 1


@pytest.mark.parametrize("body", [b"", b"not a wav at all", b"RIFF\x04\x00\x00\x00WAVE"])
def test_what_is_not_a_wav_is_not_marked(body: bytes) -> None:
    with pytest.raises(synthetic_wav.NotAWav):
        synthetic_wav.marked(body, model="m", voice="v", made="2026-12-13")


# --- reading a script ------------------------------------------------------------


class Program:
    """The Speaker's program, stood in for: it writes silence where it was told."""

    def __init__(self, *, fails: str = "", memory: float | None = 0.4) -> None:
        self.asked: list[dict[str, Any]] = []
        self.envs: list[Mapping[str, str]] = []
        self.fails = fails
        self.memory = memory

    def __call__(
        self, argv: Sequence[str], request: str, env: Mapping[str, str], _timeout: float
    ) -> "CompletedProcess[str]":
        assert Path(argv[1]).name == "kokoro_child.py"
        asked = json.loads(request)
        self.asked.append(asked)
        self.envs.append(env)
        if self.fails:
            return CompletedProcess(list(argv), 1, "", f"Traceback\n{self.fails}\n")
        Path(asked["wav"]).write_bytes(silence(2.0))
        Path(asked["out"]).write_text(
            json.dumps(
                {
                    "audio_seconds": 2.0,
                    "load_seconds": 0.5,
                    "seconds": 0.25,
                    "sample_rate": 24000,
                    "peak_memory_gb": self.memory,
                }
            )
        )
        return CompletedProcess(list(argv), 0, "", "")


def a_model(tmp_path: Path) -> speaker.Ready:
    (tmp_path / "voices").mkdir()
    return speaker.Ready(
        id=uuid.uuid4(),
        name="pub/Kokoro@6666666",
        repo_id="pub/Kokoro",
        revision=BUILD,
        variant="model",
        licence="apache-2.0",
        memory_gb=0.5,
        python=tmp_path / "python",
        weights=tmp_path / "onnx" / "model.onnx",
        voices_dir=tmp_path / "voices",
        engine=f"kokoro-onnx/{VERSION}",
        voices=(speaker.Voice("bm_george", "George, British, male", "en-gb"),),
    )


def test_a_reading_comes_back_marked_and_the_program_is_given_only_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "not-for-a-child")
    model, program = a_model(tmp_path), Program()
    spoken = speaker.speak(
        model, model.voices[0], "Good morning.", 1.25, scratch=tmp_path / "work", run=program
    )
    mark = synthetic_wav.read_mark(spoken.wav)
    assert mark is not None and mark.synthetic and "pub/Kokoro@6666666" in mark.comment
    assert (spoken.audio_seconds, spoken.seconds, spoken.load_seconds) == (2.0, 0.25, 0.5)
    assert spoken.peak_memory_gb == 0.4
    (asked,) = program.asked
    assert asked["model"] == str(model.weights)
    assert asked["voice"] == str(tmp_path / "voices" / "bm_george.bin")
    assert asked["text"] == "Good morning." and asked["speed"] == 1.25
    assert asked["language"] == "en-gb"
    assert "FRAMEFOUND_SECRET_KEY" not in program.envs[0]
    assert program.envs[0]["HF_HUB_OFFLINE"] == "1"
    # The unmarked sound was in a folder that is gone.
    assert not Path(asked["wav"]).exists()


def test_a_program_that_stops_says_why(tmp_path: Path) -> None:
    model = a_model(tmp_path)
    with pytest.raises(speaker.SpeakerFailed, match="ValueError: bad voice"):
        speaker.speak(model, model.voices[0], "Hello.", run=Program(fails="ValueError: bad voice"))


def test_a_script_is_tidied_and_its_limits_are_said() -> None:
    assert speaker.clean_script("  One. \r\n  Two.  \n") == "One.\nTwo."
    with pytest.raises(speaker.SpeakerFailed, match="empty"):
        speaker.clean_script(" \n ")
    with pytest.raises(speaker.SpeakerFailed, match="longer than"):
        speaker.clean_script("a" * (speaker.MAX_SCRIPT + 1))
    assert speaker.clean_speed(1.234) == 1.23
    for wrong in (0.2, 3, "fast", None, True):
        with pytest.raises(speaker.SpeakerFailed):
            speaker.clean_speed(wrong)


# --- through the page ------------------------------------------------------------


def kokoro_page() -> dict[str, Any]:
    def big(name: str, size: int, digest: str) -> dict[str, Any]:
        return {"rfilename": name, "size": size, "lfs": {"sha256": digest * 32, "size": size}}

    return {
        "private": False,
        "disabled": False,
        "gated": False,
        "id": KOKORO,
        "author": "onnx-community",
        "sha": BUILD,
        "lastModified": "2026-10-01T00:00:00.000Z",
        "library_name": "transformers.js",
        "pipeline_tag": "text-to-speech",
        "tags": ["onnx", "text-to-speech", "license:apache-2.0", f"base_model:{KOKORO_BASE}"],
        "cardData": {"base_model": KOKORO_BASE, "license": "apache-2.0"},
        "config": {},
        "siblings": [
            {"rfilename": "README.md", "size": 600},
            {"rfilename": "config.json", "size": 300},
            big("onnx/model.onnx", 326_000_000, "6a"),
            big("voices/af_heart.bin", VOICE_BYTES, "6b"),
            big("voices/bm_george.bin", VOICE_BYTES, "6c"),
            big("voices/zf_xiaobei.bin", VOICE_BYTES, "6d"),
        ],
    }


def base_page() -> dict[str, Any]:
    return {
        **kokoro_page(),
        "id": KOKORO_BASE,
        "author": "hexgrad",
        "library_name": "",
        "tags": ["text-to-speech", "license:apache-2.0"],
        "cardData": {"license": "apache-2.0"},
        "siblings": [
            {"rfilename": "README.md", "size": 600},
            {"rfilename": "config.json", "size": 300},
            {
                "rfilename": "kokoro.safetensors",
                "size": 327_000_000,
                "lfs": {"sha256": "6e" * 32, "size": 327_000_000},
            },
        ],
    }


async def with_kokoro(place: Site, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Program]:
    """The Speaker's program installed, and a model downloaded through the
    page; the model's id and the stand-in that will be run."""
    place.kinds["kokoro-onnx"] = KokoroOnnx()
    for payload in (kokoro_page(), base_page()):
        place.hub.payloads[payload["id"]] = payload
    place.hub.contents[(KOKORO, "onnx/model.onnx")] = ONNX_HEAD
    for name in VOICES_LISTED:
        place.hub.contents[(KOKORO, f"voices/{name}.bin")] = b"\x00" * files.VOICE_ROW_BYTES
    place.hub.shrink(KOKORO)
    saved = await place.client.put(
        f"{URL}/publishers",
        json={
            "makers": ["google", "allenai", "nvidia", "apple", "hexgrad"],
            "converters": ["mlx-community", "onnx-community"],
        },
    )
    assert saved.status_code == 200, saved.text
    runtimes.install(KokoroOnnx(), VERSION, place.runtimes, run=installer())
    runtimes.activate(place.runtimes, "kokoro-onnx", VERSION)
    model_id = await place.installed(KOKORO, BUILD)
    program = Program()
    monkeypatch.setattr(speaker, "_run_child", program)
    return model_id, program


async def a_library(place: Site) -> str:
    root = place.tmp / "share"
    root.mkdir(exist_ok=True)
    async with place.factory() as db:
        library = Library(name="Intel", root_path=str(root))
        db.add(library)
        await db.commit()
        return str(library.id)


async def choose(place: Site, model_id: str, **more: Any) -> dict[str, Any]:
    saved = await place.client.put(f"{SPEAKER}/settings", json={"model_id": model_id, **more})
    assert saved.status_code == 200, saved.text
    found: dict[str, Any] = saved.json()
    return found


async def test_a_script_is_read_into_the_librarys_folder_marked_and_recorded(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)

    before = (await site.client.get(SPEAKER)).json()
    assert before["problem"] == speaker.NO_MODEL and before["voices"] == []
    assert [one["id"] for one in before["models"]] == [model_id]

    state = await choose(site, model_id, voice="bm_george", speed=1.1)
    assert state["problem"] is None
    # The model has a voice in another language; it was not fetched or offered.
    assert [one["id"] for one in state["voices"]] == ["af_heart", "bm_george"]
    assert state["voice"] == "bm_george" and state["speed"] == 1.1

    asked = await site.client.post(
        f"{SPEAKER}/speak",
        json={"script": " Forty-two acres.\n", "library_id": library_id, "title": "Ledgerock VO"},
    )
    assert asked.status_code == 202, asked.text
    await site.drain()

    written = site.tmp / "share" / "_framefound" / "Narration" / "Ledgerock VO.wav"
    mark = synthetic_wav.read_mark(written.read_bytes())
    assert mark is not None and mark.synthetic and KOKORO in mark.comment
    assert program.asked[-1]["text"] == "Forty-two acres." and program.asked[-1]["speed"] == 1.1
    assert program.asked[-1]["voice"].endswith("voices/bm_george.bin")

    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "done", job.message
    assert job.result["synthetic"] is True and job.result["spoken_id"] == str(row.id)
    assert row.path == str(written) and row.purpose == "narration" and not row.fallback
    assert (row.voice, row.model, row.model_revision) == ("bm_george", KOKORO, BUILD)
    assert row.engine == f"kokoro-onnx/{VERSION}" and row.voice_licence == "apache-2.0"
    assert row.script == "Forty-two acres." and row.audio_seconds == 2.0

    after = (await site.client.get(SPEAKER)).json()
    (shown,) = after["spoken"]
    assert shown["synthetic"] is True and shown["library"] == "Intel"
    assert shown["voice_label"] == "George, British, male" and shown["path"] == str(written)
    heard = await site.client.get(f"{SPEAKER}/spoken/{shown['id']}/audio")
    assert heard.status_code == 200 and heard.content == written.read_bytes()


async def test_a_second_reading_of_one_title_never_writes_over_the_first(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, _program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    for _ in range(2):
        asked = await site.client.post(
            f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id, "title": "VO"}
        )
        assert asked.status_code == 202, asked.text
    await site.drain()
    folder = site.tmp / "share" / "_framefound" / "Narration"
    assert sorted(path.name for path in folder.iterdir()) == ["VO (2).wav", "VO.wav"]


async def test_a_share_that_is_away_keeps_the_file_on_the_server_and_says_so(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, _program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    (site.tmp / "share").rmdir()
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id}
    )
    assert asked.status_code == 202, asked.text
    await site.drain()
    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert row.fallback and Path(row.path).is_relative_to(get_settings().data_dir)
    assert not (site.tmp / "share").exists()
    assert "kept on the FrameFound server" in job.result["note"]
    mark = synthetic_wav.read_mark(Path(row.path).read_bytes())
    assert mark is not None and mark.synthetic


async def test_what_the_page_refuses_before_anything_is_read(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)

    nothing_chosen = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id}
    )
    assert nothing_chosen.status_code == 409 and speaker.NO_MODEL in nothing_chosen.text

    await choose(site, model_id)
    for body, status, says in (
        ({"script": "  ", "library_id": library_id}, 400, speaker.NO_SCRIPT),
        ({"script": "Hi.", "library_id": str(uuid.uuid4())}, 404, "not in the catalogue"),
        ({"script": "Hi.", "library_id": library_id, "voice": "zf_xiaobei"}, 400, "no voice"),
        ({"script": "Hi.", "library_id": library_id, "speed": 5}, 400, "speed"),
    ):
        refused = await site.client.post(f"{SPEAKER}/speak", json=body)
        assert refused.status_code == status and says in refused.text, refused.text
    bad_voice = await site.client.put(f"{SPEAKER}/settings", json={"voice": "nobody"})
    assert bad_voice.status_code == 400
    not_a_speaker = await site.client.put(
        f"{SPEAKER}/settings", json={"model_id": await site.installed()}
    )
    assert not_a_speaker.status_code == 409 and speaker.NOT_A_SPEAKER in not_a_speaker.text
    assert program.asked == []
    async with site.factory() as db:
        assert (await db.scalars(select(SpokenAudio))).all() == []


async def test_the_speaker_waits_for_the_memory_budget_like_any_model(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    await site.needs(model_id, 30.0)
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id}
    )
    assert asked.status_code == 202, asked.text
    await site.drain()
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "failed" and "budget" in (job.message or "")
    assert program.asked == []


async def test_a_speakers_test_reads_the_sample_and_reports_time_and_memory(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    started = await site.client.post(f"{URL}/models/{model_id}/test")
    assert started.status_code == 202, started.text
    await site.drain()
    assert program.asked[-1]["text"] == speaker.SAMPLE_SCRIPT
    shown = next(one for one in (await site.overview())["models"] if one["id"] == model_id)
    test = shown["test"]
    assert test["kind"] == "speak" and test["raw"] == speaker.SAMPLE_SCRIPT
    assert (test["seconds"], test["load_seconds"], test["memory_gb"]) == (0.25, 0.5, 0.4)
    assert test["audio_seconds"] == 2.0 and test["voice"] == "af_heart"
    assert shown["takes"] == ["speak"] and shown["runtime"] == "kokoro-onnx"
    # The sample is a generated voice like any other: marked, and on the list.
    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
    assert str(row.id) == test["spoken_id"] and row.purpose == "sample"
    assert Path(row.path).is_relative_to(get_settings().data_dir / "speaker" / "samples")
    heard = await site.client.get(f"{SPEAKER}/spoken/{row.id}/audio")
    mark = synthetic_wav.read_mark(heard.content)
    assert heard.status_code == 200 and mark is not None and mark.synthetic


async def test_the_sample_is_read_at_the_speed_chosen_on_the_page(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    await choose(site, model_id, speed=1.2)
    assert (await site.client.post(f"{URL}/models/{model_id}/test")).status_code == 202
    await site.drain()
    assert program.asked[-1]["speed"] == 1.2
    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
    assert row.speed == 1.2


async def test_a_reading_keeps_the_model_it_was_asked_of(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job names its model, so the model cannot be removed from under a
    reading, and choosing another for the Speaker does not change one
    already asked for."""
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id}
    )
    assert asked.status_code == 202, asked.text
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
        # The column the page reads before it lets a model be removed.
        assert str(job.model_id) == model_id
    await choose(site, "")
    await site.drain()
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "done", job.message
    assert len(program.asked) == 1


async def test_a_script_asked_for_while_local_ai_is_paused_waits_for_resume(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id}
    )
    assert asked.status_code == 202, asked.text
    assert (await site.client.put(f"{URL}/settings", json={"paused": True})).status_code == 200
    await site.drain()
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "waiting", (job.state, job.message)
    assert program.asked == []
    assert (await site.client.put(f"{URL}/settings", json={"paused": False})).status_code == 200
    site.clock.at += timedelta(hours=1)
    await site.drain()
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "done", job.message
    assert len(program.asked) == 1


async def test_a_file_that_lost_its_mark_is_not_played(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, _program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    await site.client.post(f"{SPEAKER}/speak", json={"script": "Hello.", "library_id": library_id})
    await site.drain()
    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
    # Somebody replaced the file with a recording of the same name.
    Path(row.path).write_bytes(silence())
    refused = await site.client.get(f"{SPEAKER}/spoken/{row.id}/audio")
    assert refused.status_code == 404
    missing = await site.client.get(f"{SPEAKER}/spoken/{uuid.uuid4()}/audio")
    assert missing.status_code == 404


async def test_a_speakers_model_is_never_offered_a_role(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, _program = await with_kokoro(site, monkeypatch)
    given = await site.client.put(f"{URL}/roles/editor", json={"model_id": model_id})
    assert given.status_code in (400, 409), given.text
    overview = await site.overview()
    assert any(one["name"] == "kokoro-onnx" and one["speaks"] for one in overview["runtimes"])


async def test_names_the_glossary_says_how_to_say_are_read_that_way(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One list for a library's names in both directions (ADR-0029): the
    Speaker is given the respelling, and the record keeps the script as it
    was written."""
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    saved = await site.client.patch(
        f"/api/v1/libraries/{library_id}",
        json={
            "glossary": [
                {"term": "Ley", "heard_as": ["Lee"], "say_as": "Lay"},
                {"term": "Brian Ley", "heard_as": [], "say_as": "Bryan Lay"},
                {"term": "GELCO", "heard_as": ["Gelko"], "say_as": "JEL-koh"},
                {"term": "Mallick", "heard_as": ["Malik"]},
            ]
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["glossary"][0] == {"term": "Ley", "heard_as": ["Lee"], "say_as": "Lay"}
    # An entry without one is stored as it always was.
    assert saved.json()["glossary"][3] == {"term": "Mallick", "heard_as": ["Malik"]}

    script = "Brian Ley runs gelco. The Ley family and Mallick built it; Leyland did not."
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": script, "library_id": library_id, "title": "Names"}
    )
    assert asked.status_code == 202, asked.text
    await site.drain()

    assert program.asked[-1]["text"] == (
        "Bryan Lay runs JEL-koh. The Lay family and Mallick built it; Leyland did not."
    )
    async with site.factory() as db:
        (row,) = (await db.scalars(select(SpokenAudio))).all()
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert job.state == "done", job.message
    assert row.script == script
    assert job.result["said_as"] == [
        {"written": "Brian Ley", "said": "Bryan Lay"},
        {"written": "gelco", "said": "JEL-koh"},
        {"written": "Ley", "said": "Lay"},
    ]


async def test_a_script_with_no_glossary_names_is_read_as_written(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_id, program = await with_kokoro(site, monkeypatch)
    library_id = await a_library(site)
    await choose(site, model_id)
    asked = await site.client.post(
        f"{SPEAKER}/speak", json={"script": "Forty-two acres.", "library_id": library_id}
    )
    assert asked.status_code == 202, asked.text
    await site.drain()
    async with site.factory() as db:
        job = (await db.scalars(select(LocalAiJob).where(LocalAiJob.kind == "speak"))).one()
    assert program.asked[-1]["text"] == "Forty-two acres." and job.result["said_as"] == []
