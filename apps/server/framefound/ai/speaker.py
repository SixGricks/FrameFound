"""The Speaker: a script goes in, a WAV in a generated voice comes out (ADR-0029).

A third role beside the Looker and the Editor, and unlike them it has no
server: the installed program's own Python is run once for each script
(`kokoro_child.py`), is given a model file and a voice file as paths, and
can fetch nothing. The model is installed, approved and held to the memory
budgets like every other model on the AI models page.

Three rules are kept here and nowhere else:

- **Every file is marked synthetic.** `speak` returns the sound only as
  bytes that already carry the mark (`synthetic_wav.marked`), and `record`
  writes the catalogue row in the same step as the file. There is no
  switch.
- **A voice is used under a licence that is on record.** A built-in voice
  is part of its model and is used under the model's licence, which the
  row keeps. A cloned voice does not exist yet; when it does it will need
  a stored consent note before it can be chosen.
- **Local only.** Nothing here calls a paid service. Cloud voices, when
  they come, are separate engines behind the spend ledger and its cap.
"""

import asyncio
import json
import math
import os
import platform
import subprocess  # noqa: S404 - runs the installed program's own Python on our own file
import tempfile
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import synthetic_wav
from framefound.config import Settings
from framefound.db.models import LocalModel, SpokenAudio
from framefound.local_models import availability, library, registry, runtimes
from framefound.local_models.kinds import (
    VOICE_LANGUAGES,
    RuntimeKind,
    kinds,
    voice_label,
)
from framefound.local_models.settings_store import LocalModelsConfig

CHILD = Path(__file__).with_name("kokoro_child.py")
# A page of script is read in well under a minute; a child still running
# after this long has hung.
TIMEOUT_S = 900.0
# The longest script read in one go. A full narration is a few thousand
# characters; this is room for a long one without an accident filling a disk.
MAX_SCRIPT = 20_000
SLOWEST, FASTEST = 0.5, 2.0
DEFAULT_VOICE = "af_heart"

# What "Try it on a sample" reads: a place name, a number, a date and an
# auction term, so the things a narration trips on are all heard at once.
SAMPLE_SCRIPT = (
    "This is a synthetic voice, made on this Mac by FrameFound. Forty-two acres in "
    "Caernarvon Township, with a bank barn and two tobacco sheds, sell at absolute "
    "auction on Saturday, March 14th, at 10 a.m."
)

NO_MODEL = "No model is chosen for the Speaker. Add one under AI models and choose it here."
MODEL_GONE = "The model chosen for the Speaker is no longer installed."
NOT_A_SPEAKER = "The model chosen for the Speaker is not one that reads text aloud."
NOT_HERE = "This install has no software that runs models, so nothing can be read aloud here."
NO_SCRIPT = "There is nothing to read: the script is empty."
TOO_LONG = f"The script is longer than {MAX_SCRIPT:,} characters. Read it in parts, one file each."
NO_SUCH_VOICE = "The model has no voice of that name."
BAD_SPEED = f"The speed is a number from {SLOWEST} (slow) to {FASTEST} (fast); 1 is normal."

# What the child is given of this process's environment (kinds.PASSED_ON's rule).
_PASSED_ON = ("PATH", "HOME", "TMPDIR", "USER", "LANG", "LC_ALL")

Runner = Callable[
    [Sequence[str], str, Mapping[str, str], float], "subprocess.CompletedProcess[str]"
]


class SpeakerFailed(RuntimeError):
    """The script could not be read; the message is the sentence to show."""


@dataclass(frozen=True)
class Voice:
    id: str  # the name inside the model: "af_heart"
    label: str  # "Heart, American, female"
    language: str  # what the program is told: "en-us" or "en-gb"


@dataclass(frozen=True)
class Ready:
    """A Speaker model ready to run: its program, its files and its voices."""

    id: uuid.UUID
    name: str  # "publisher/name@abc1234"
    repo_id: str
    revision: str
    variant: str
    licence: str
    memory_gb: float
    python: Path
    weights: Path
    voices_dir: Path
    engine: str  # "kokoro-onnx/0.6.1"
    voices: tuple[Voice, ...]

    def voice(self, wanted: str) -> Voice | None:
        return next((one for one in self.voices if one.id == wanted), None)


@dataclass(frozen=True)
class Spoken:
    """One reading: the marked file's bytes and what was measured."""

    wav: bytes
    audio_seconds: float
    seconds: float | None
    load_seconds: float | None
    peak_memory_gb: float | None


def _run_child(
    argv: Sequence[str], request: str, env: Mapping[str, str], timeout: float
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(  # noqa: S603 - our own file, run by the installed runtime's Python
        list(argv),
        input=request,
        capture_output=True,
        text=True,
        env=dict(env),
        timeout=timeout,
        check=False,
    )


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def voices_in(folder: Path) -> tuple[Voice, ...]:
    """The voices a model's folder holds that are offered, by name."""
    found = []
    try:
        names = sorted(path.stem for path in folder.glob("*.bin") if path.is_file())
    except OSError:
        return ()
    for name in names:
        label = voice_label(name)
        if label is not None:
            language = "en-gb" if VOICE_LANGUAGES[name[0]] == "British" else "en-us"
            found.append(Voice(name, label, language))
    return tuple(found)


def clean_script(script: str) -> str:
    """The script as it is read, or `SpeakerFailed` with why it cannot be."""
    text = "\n".join(line.strip() for line in script.replace("\r", "").split("\n")).strip()
    if not text:
        raise SpeakerFailed(NO_SCRIPT)
    if len(text) > MAX_SCRIPT:
        raise SpeakerFailed(TOO_LONG)
    return text


def clean_speed(speed: object) -> float:
    value = _finite(speed)
    if value is None or not SLOWEST <= value <= FASTEST:
        raise SpeakerFailed(BAD_SPEED)
    return round(value, 2)


async def ready(
    db: AsyncSession,
    config: LocalModelsConfig,
    settings: Settings,
    *,
    model_id: str | None = None,
    known: Mapping[str, RuntimeKind] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[Ready | None, str | None]:
    """The Speaker's model (or the installed model `model_id`), with its
    program and files; else None and the sentence saying why not."""
    chosen = config.speaker_model_id if model_id is None else model_id
    if not chosen:
        return None, NO_MODEL
    if availability(settings).mode != "ready":
        return None, NOT_HERE
    known = kinds(settings) if known is None else known
    try:
        wanted = uuid.UUID(chosen)
    except ValueError:
        return None, MODEL_GONE
    model = await registry.get_model(db, wanted)
    if model is None or model.state != registry.INSTALLED:
        return None, MODEL_GONE
    kind = known.get(model.runtime)
    if kind is None or not kind.speaks:
        return None, NOT_A_SPEAKER
    unsupported = kind.supported_here(system or platform.system(), machine or platform.machine())
    if unsupported is not None:
        return None, unsupported
    verdict = registry.judged(model, config.lists())
    if not verdict.allowed:
        return None, f"The Speaker's model is no longer approved: {verdict.reason}"
    return await asyncio.to_thread(_on_disk, model, kind, settings)


def _on_disk(
    model: LocalModel, kind: RuntimeKind, settings: Settings
) -> tuple[Ready | None, str | None]:
    try:
        found = runtimes.current_dir(runtimes.root(settings), kind.name)
    except (runtimes.RuntimeProblem, OSError, ValueError) as err:
        return None, str(err)
    if found is None:
        return None, f"{kind.label} is not installed yet. Install it under Software."
    folder, version = found
    python = kind.program(folder)
    if python is None:
        return None, f"{kind.label} {version} is recorded as installed but its files are gone."
    try:
        where = library.serving_dir(registry.snapshot(model), need_local=False, settings=settings)
    except (library.LibraryProblem, ValueError) as err:
        return None, str(err)
    weights = where / "onnx" / f"{model.variant or 'model'}.onnx"
    voices = voices_in(where / "voices")
    if not weights.is_file() or not voices:
        return None, "The Speaker's model is missing files. Remove it and add it again."
    return (
        Ready(
            id=model.id,
            name=f"{model.repo_id}@{model.revision[:7]}",
            repo_id=model.repo_id,
            revision=model.revision,
            variant=model.variant,
            licence=model.licence_name or model.licence,
            memory_gb=registry.memory_gb(model),
            python=python,
            weights=weights,
            voices_dir=where / "voices",
            engine=f"{kind.name}/{version}",
            voices=voices,
        ),
        None,
    )


def speak(
    model: Ready,
    voice: Voice,
    script: str,
    speed: float = 1.0,
    *,
    scratch: Path | None = None,
    run: Runner | None = None,
    now: datetime | None = None,
) -> Spoken:
    """Read `script` in `voice`. Blocking: call it from a thread.

    What comes back is the finished file as bytes, already marked as a
    synthetic voice. The unmarked sound the program wrote never leaves the
    temporary folder it was made in.
    """
    if scratch is not None:
        scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        raw, out = Path(work) / "raw.wav", Path(work) / "answer.json"
        request = json.dumps(
            {
                "model": str(model.weights),
                "voice": str(model.voices_dir / f"{voice.id}.bin"),
                "text": script,
                "speed": speed,
                "language": voice.language,
                "wav": str(raw),
                "out": str(out),
            }
        )
        env = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
        # It is given paths and can fetch nothing.
        env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        try:
            done = (run or _run_child)([str(model.python), str(CHILD)], request, env, TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise SpeakerFailed(f"The Speaker could not be run ({type(err).__name__}).") from err
        if done.returncode != 0:
            tail = (done.stderr or "").strip().splitlines()[-3:]
            raise SpeakerFailed(
                "The Speaker stopped without making a file: " + " | ".join(tail)[:400]
            )
        try:
            answer = json.loads(out.read_text(encoding="utf-8"))
            sound = raw.read_bytes()
        except (OSError, ValueError) as err:
            raise SpeakerFailed("The Speaker left no file to read.") from err
    if not isinstance(answer, dict):
        raise SpeakerFailed("The Speaker's answer was not in the form expected.")
    made = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%d")
    try:
        wav = synthetic_wav.marked(sound, model=model.name, voice=voice.id, made=made)
    except synthetic_wav.NotAWav as err:
        raise SpeakerFailed("The Speaker's file was not a WAV, so it was not kept.") from err
    return Spoken(
        wav=wav,
        audio_seconds=_finite(answer.get("audio_seconds")) or 0.0,
        seconds=_finite(answer.get("seconds")),
        load_seconds=_finite(answer.get("load_seconds")),
        peak_memory_gb=_finite(answer.get("peak_memory_gb")),
    )


def record(
    db: AsyncSession,
    model: Ready,
    voice: Voice,
    spoken: Spoken,
    *,
    script: str,
    speed: float,
    path: str,
    purpose: str,
    title: str = "",
    library_id: uuid.UUID | None = None,
    fallback: bool = False,
    requested_by: uuid.UUID | None = None,
) -> SpokenAudio:
    """The catalogue row for a file that was written: the other half of its
    synthetic mark. Added to the session; the caller commits."""
    row = SpokenAudio(
        purpose=purpose,
        title=title[:200],
        library_id=library_id,
        path=path,
        fallback=fallback,
        size_bytes=len(spoken.wav),
        engine=model.engine,
        model=model.repo_id,
        model_revision=model.revision,
        variant=model.variant,
        voice=voice.id,
        voice_licence=model.licence,
        script=script,
        speed=speed,
        audio_seconds=spoken.audio_seconds,
        seconds=spoken.seconds,
        requested_by=requested_by,
    )
    db.add(row)
    return row


def samples_dir(settings: Settings) -> Path:
    """Where "Try it on a sample" keeps what it read, under the data folder."""
    return settings.data_dir / "speaker" / "samples"


def result(model: Ready, voice: Voice, spoken: Spoken, row: SpokenAudio) -> dict[str, Any]:
    """What a reading measured, in the form a job's result keeps."""
    return {
        "spoken_id": str(row.id),
        "path": row.path,
        "voice": voice.id,
        "voice_label": voice.label,
        "model": model.name,
        "engine": model.engine,
        "audio_seconds": spoken.audio_seconds,
        "seconds": spoken.seconds,
        "load_seconds": spoken.load_seconds,
        "memory_gb": spoken.peak_memory_gb,
        "synthetic": True,
    }
