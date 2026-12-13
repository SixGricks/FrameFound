"""Which engine writes down the speech of the next file (ADR-0027).

Two settings on the AI models page decide it: where speech-to-text runs
(Automatic, the processor, or the graphics chip) and, on a Mac, which MLX
Whisper model the graphics chip is given. This module turns them, and what
is true of the machine at that moment, into one `Choice` with a sentence
saying why — the same sentence the page shows and the log keeps.

The rules:

- **Processor**: faster-whisper, int8. What every install did before.
- **Graphics chip**: on an NVIDIA install (`FRAMEFOUND_COMPUTE=cuda`),
  faster-whisper on the card. On a Mac with Apple silicon, the chosen MLX
  Whisper model — under the rules every local model runs by: not while
  local AI is paused, and only when it fits the memory budget in force.
- **Automatic** (the default): as Graphics chip, and on a Mac it also counts
  the model the Looker or Editor has loaded at that moment: the two must fit
  the budget together. With no speech model chosen it is the processor, so
  an install that sets nothing behaves as it always has.

The processor's own model is a third setting: a CTranslate2 build of
Whisper downloaded through the page, which the processor (and an NVIDIA
card) is then given in place of the size named in `framefound.env`. When
that model cannot be used the size from `framefound.env` is, with the
reason on the page. It is not held to the memory budgets, which are for
the graphics chip: the processor is what is left when those say no.

Whenever the graphics chip may not be used the answer is the processor,
never "wait": a clip without its words is worse than a slower transcript.
The processor is also behind the graphics chip for every file
(`transcription.WithFallback`).
"""

import asyncio
import platform
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import transcription
from framefound.config import Settings, get_settings
from framefound.db.models import LocalModel
from framefound.local_models import availability, library, registry, runtimes, schedule
from framefound.local_models.kinds import FasterWhisper, MlxWhisper, RuntimeKind, kinds
from framefound.local_models.settings_store import LocalModelsConfig, load_config

log = structlog.get_logger()

On = Literal["automatic", "processor", "graphics"]
ON: tuple[str, ...] = ("automatic", "processor", "graphics")
Engine = Literal["processor", "cuda", "mlx"]

ENGINE_TITLES: dict[str, str] = {
    "processor": "the processor",
    "cuda": "the NVIDIA graphics card",
    "mlx": "the Apple graphics chip",
}

ASKED_PROCESSOR = "Speech to text is set to the processor."
NO_MODEL = "No speech-to-text model is chosen, so the processor is used."
NO_GRAPHICS = "This install has no graphics chip FrameFound can use, so the processor is used."
NOT_A_SPEECH_MODEL = "The model chosen for speech to text is not a speech-to-text model."
MODEL_GONE = "The model chosen for speech to text is no longer installed."
ON_THE_PROCESSOR = (
    "That model runs on the processor. Choose it as the processor's model, not the graphics chip's."
)
ON_THE_CHIP = (
    "That model runs on the Apple graphics chip. Choose it as the graphics chip's model, "
    "not the processor's."
)


@dataclass(frozen=True)
class SpeechModel:
    """A speech model ready to run: the MLX Whisper model the graphics chip
    would be given, or the CTranslate2 one the processor would."""

    id: uuid.UUID
    name: str  # what a transcript's `model_name` records
    memory_gb: float
    python: Path
    folder: Path
    runtime_version: str


@dataclass(frozen=True)
class Choice:
    engine: Engine
    # One sentence: why this engine, for the page and the log.
    reason: str
    model: SpeechModel | None = None
    # The model the processor (or an NVIDIA card) is given: behind the
    # graphics chip, and whenever the engine is not the graphics chip. None
    # is the size named in framefound.env.
    processor: SpeechModel | None = None
    # Why the model chosen for the processor is not being used; None when it
    # is, or when none is chosen.
    processor_problem: str | None = None


def choose(
    *,
    on: str,
    compute: str,
    model: SpeechModel | None,
    problem: str | None,
    budgets: schedule.Budgets,
    now: datetime,
    paused: bool,
    loaded_gb: float,
) -> Choice:
    """The engine for a file that starts now. Decides; reads and runs nothing.

    `model` is the chosen MLX Whisper model when it can run, else None with
    `problem` saying why not. `loaded_gb` is the memory of whatever model
    the Looker or Editor has loaded at this moment (0 when none).
    """
    if on == "processor":
        return Choice("processor", ASKED_PROCESSOR)
    if compute == "cuda":
        return Choice("cuda", "Speech to text runs on the NVIDIA graphics card.")
    if model is None:
        return Choice("processor", problem or NO_MODEL)
    alone = schedule.decide(model.memory_gb, now, budgets, paused=paused)
    if not alone.run:
        if alone.why == "paused":
            return Choice("processor", "Local AI is paused, so the processor is used.")
        return Choice(
            "processor",
            f"{model.name} needs about {schedule.gb_text(model.memory_gb)} GB, more than the "
            f"budget in force ({schedule.gb_text(schedule.budget_gb(now, budgets))} GB), so "
            "the processor is used.",
        )
    if on == "automatic" and loaded_gb > 0:
        together = model.memory_gb + loaded_gb
        if together > schedule.budget_gb(now, budgets):
            return Choice(
                "processor",
                f"A model using about {schedule.gb_text(loaded_gb)} GB is loaded; with "
                f"{model.name} that is more than the budget in force "
                f"({schedule.gb_text(schedule.budget_gb(now, budgets))} GB), so the processor "
                "is used for now.",
            )
    return Choice(
        "mlx", f"Speech to text runs on the Apple graphics chip with {model.name}.", model
    )


def model_name(model: LocalModel, runtime_version: str, kind: str = MlxWhisper.name) -> str:
    """What a transcript records of a run on a model from the page: engine,
    version, model, build."""
    return f"{kind}/{runtime_version}/{model.repo_id}@{model.revision[:7]}"


async def chosen_model(
    db: AsyncSession,
    config: LocalModelsConfig,
    settings: Settings,
    *,
    known: Mapping[str, RuntimeKind] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[SpeechModel | None, str | None]:
    """The graphics chip's model under Speech to text, ready to run; else
    None and why not."""
    if not config.speech_model_id:
        return None, NO_MODEL
    return await _ready(
        db,
        config,
        settings,
        config.speech_model_id,
        MlxWhisper.name,
        known=known,
        system=system,
        machine=machine,
    )


async def processor_model(
    db: AsyncSession,
    config: LocalModelsConfig,
    settings: Settings,
    *,
    known: Mapping[str, RuntimeKind] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> tuple[SpeechModel | None, str | None]:
    """The processor's model under Speech to text, ready to run. `(None,
    None)` when none is chosen: the size in framefound.env is then used and
    there is nothing to explain."""
    if not config.speech_processor_model_id or availability(settings).mode != "ready":
        return None, None
    found, problem = await _ready(
        db,
        config,
        settings,
        config.speech_processor_model_id,
        FasterWhisper.name,
        known=known,
        system=system,
        machine=machine,
    )
    if found is None:
        if problem == NO_GRAPHICS:
            problem = "faster-whisper is not among the programs this install can run."
        fallback = f"faster-whisper/{settings.whisper_model}"
        return None, f"{problem} Until then the processor uses {fallback}."
    return found, None


async def _ready(
    db: AsyncSession,
    config: LocalModelsConfig,
    settings: Settings,
    chosen: str,
    kind_name: str,
    *,
    known: Mapping[str, RuntimeKind] | None,
    system: str | None,
    machine: str | None,
) -> tuple[SpeechModel | None, str | None]:
    """The installed model `chosen`, which the program `kind_name` runs,
    with that program and the model's folder; else None and why not."""
    if availability(settings).mode != "ready":
        return None, NO_GRAPHICS
    known = kinds(settings) if known is None else known
    kind = known.get(kind_name)
    if kind is None:
        return None, NO_GRAPHICS
    unsupported = kind.supported_here(
        platform.system() if system is None else system,
        platform.machine() if machine is None else machine,
    )
    if unsupported is not None:
        return None, unsupported
    try:
        model_id = uuid.UUID(chosen)
    except ValueError:
        return None, MODEL_GONE
    model = await registry.get_model(db, model_id)
    if model is None or model.state != registry.INSTALLED:
        return None, MODEL_GONE
    if model.runtime != kind.name:
        return None, NOT_A_SPEECH_MODEL
    verdict = registry.judged(model, config.lists())
    if not verdict.allowed:
        return None, f"The speech-to-text model is no longer approved: {verdict.reason}"

    def on_disk() -> tuple[Path, Path, str] | str:
        try:
            found = runtimes.current_dir(runtimes.root(settings), kind.name)
        except (runtimes.RuntimeProblem, OSError, ValueError) as err:
            return str(err)
        if found is None:
            return f"{kind.label} is not installed yet. Install it under Software."
        folder, version = found
        python = kind.program(folder)
        if python is None:
            return f"{kind.label} {version} is recorded as installed but its files are gone."
        if isinstance(kind, FasterWhisper):
            # It runs inside FrameFound, so what writes a transcript is the
            # package in FrameFound's own environment: after an update that is
            # not the version recorded when Install was pressed.
            running = kind.own_version()
            if running is None:
                return f"{kind.label} is not part of this install."
            version = running
        try:
            where = library.serving_dir(
                registry.snapshot(model), need_local=False, settings=settings
            )
        except (library.LibraryProblem, ValueError) as err:
            return str(err)
        return python, where, version

    seen = await asyncio.to_thread(on_disk)
    if isinstance(seen, str):
        return None, seen
    python, folder, version = seen
    return (
        SpeechModel(
            id=model.id,
            name=model_name(model, version, kind.name),
            memory_gb=registry.memory_gb(model),
            python=python,
            folder=folder,
            runtime_version=version,
        ),
        None,
    )


def _loaded_gb(status: Mapping[str, Any] | None) -> float:
    memory = None if status is None else status.get("memory_gb")
    if isinstance(memory, bool) or not isinstance(memory, int | float):
        return 0.0
    return float(memory) if memory > 0 else 0.0


async def decide(
    db: AsyncSession,
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    server_status: Mapping[str, Any] | None = None,
    ask_server: bool = True,
    known: Mapping[str, RuntimeKind] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> Choice:
    """The engine for a file that starts now, from the stored settings."""
    settings = settings or get_settings()
    if availability(settings).mode != "ready":
        # Containers: there is no AI models page to set anything on, so the
        # install's own `compute` decides, as it always has.
        engine: Engine = "cuda" if settings.compute == "cuda" else "processor"
        return Choice(engine, f"Speech to text runs on {ENGINE_TITLES[engine]}.")
    config = await load_config(db)
    on = config.speech_on if config.speech_on in ON else "automatic"
    model: SpeechModel | None = None
    problem: str | None = None
    if on != "processor" and settings.compute != "cuda":
        model, problem = await chosen_model(
            db, config, settings, known=known, system=system, machine=machine
        )
    status = server_status
    if status is None and ask_server and model is not None and on == "automatic":
        status = await _status(settings)
    picked = choose(
        on=on,
        compute=settings.compute,
        model=model,
        problem=problem,
        budgets=config.budgets(),
        now=now or datetime.now(),  # noqa: DTZ005 - the Mac's wall clock, as the budgets are
        paused=config.paused,
        loaded_gb=_loaded_gb(status),
    )
    own, own_problem = await processor_model(
        db, config, settings, known=known, system=system, machine=machine
    )
    return replace(picked, processor=own, processor_problem=own_problem)


async def _status(settings: Settings) -> Mapping[str, Any] | None:
    from framefound.local_models.ask import server_for

    try:
        return await asyncio.wait_for(asyncio.to_thread(server_for(settings).status), 5.0)
    except Exception:
        # Not knowing what is loaded is not a reason to stop transcribing.
        log.warning("speech.model_server_not_asked", exc_info=True)
        return None


def written_by(choice: Choice, settings: Settings | None = None) -> str:
    """The `model_name` a transcript made by this choice carries."""
    if choice.engine == "mlx" and choice.model is not None:
        return choice.model.name
    if choice.processor is not None:
        return choice.processor.name
    return f"faster-whisper/{(settings or get_settings()).whisper_model}"


def provider_for(
    choice: Choice, settings: Settings | None = None, *, fallback: bool = True
) -> transcription.TranscriptionProvider:
    """The engine a `Choice` names, with the processor behind the graphics
    chip unless `fallback` is off (a redo wants that engine or nothing)."""
    settings = settings or get_settings()
    if choice.engine == "mlx" and choice.model is not None:
        first = transcription.MlxWhisperProvider(
            choice.model.python,
            choice.model.folder,
            choice.model.name,
            scratch=settings.data_dir / "tmp",
        )
        if not fallback:
            return first
        return transcription.WithFallback(first, _on_processor(choice, "cpu"))
    if choice.engine == "cuda":
        return _on_processor(choice, "cuda")
    return _on_processor(choice, "cpu")


def _on_processor(choice: Choice, device: str) -> transcription.TranscriptionProvider:
    """faster-whisper on `device`: with the model chosen on the page when
    there is one, else the size framefound.env names, as it always was."""
    if choice.processor is not None:
        return transcription.chosen_provider(choice.processor.folder, choice.processor.name, device)
    if device == "cuda":
        return transcription.get_transcription_provider()
    return transcription.processor_provider()
