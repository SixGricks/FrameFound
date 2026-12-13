"""Try speech to text on a sample: the measured time and memory (ADR-0027).

Two buttons end here. A speech model's own Test runs that model on the
graphics chip whatever the settings say; "Try it on a sample" under Speech
to text runs whichever engine the settings would give the next file. Both
listen to the first minute of the newest clip somebody speaks in (failing
that, the newest with sound) whose proxy is on this machine, and both write
nothing to the catalogue.
"""

import asyncio
import resource
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import speech_engine, transcription
from framefound.config import Settings
from framefound.db.models import Asset, Transcript, catalogued
from framefound.processing import ffmpeg, shots

SAMPLE_S = 60
TONE_S = 10
NEWEST = "The first minute of the newest clip with sound"
SPOKEN = "The first minute of the newest clip with speech in it"
# A clip counts as having speech when its transcript has this many lines:
# a few words over music is not something to judge an engine by.
_SPOKEN_LINES = 8
CHOSEN = "The first minute of the clip you chose"
TONE = "A ten-second tone FrameFound made (no clip with sound has a proxy on this machine yet)"
NO_SUCH_CLIP = "That clip is no longer in the catalogue."
# How many of the newest clips are looked at for one whose proxy is here.
_CANDIDATES = 12
# What a result keeps of what was heard.
HEARD_LENGTH = 600


class SampleFailed(RuntimeError):
    """The sample could not be made or listened to; the message says why."""


@dataclass(frozen=True)
class SpeechSample:
    asset_id: uuid.UUID | None
    label: str
    media_type: str | None = None
    filename: str | None = None


async def _proxy_of(settings: Settings, asset_id: uuid.UUID) -> Path | None:
    path = shots.proxy_path(settings.data_dir, asset_id)
    return path if await asyncio.to_thread(path.is_file) else None


async def pick(
    db: AsyncSession, settings: Settings, asset_id: uuid.UUID | None
) -> tuple[SpeechSample, Path | None]:
    """The clip a try listens to, and its proxy; no path means the tone."""
    if asset_id is not None:
        asset = await db.get(Asset, asset_id)
        if asset is None:
            raise SampleFailed(NO_SUCH_CLIP)
        proxy = await _proxy_of(settings, asset.id)
        if proxy is None or asset.audio_codec is None:
            raise SampleFailed(f"{asset.filename} has no proxy with sound on this machine.")
        return SpeechSample(asset.id, CHOSEN, asset.media_type, asset.filename), proxy
    # A clip somebody is known to speak in, when there is one: on the Mac
    # mini the newest clip with sound was half a minute of music.
    spoken = await db.execute(
        select(Asset.id, Asset.filename)
        .join(Transcript, Transcript.asset_id == Asset.id)
        .where(
            Asset.media_type == "video",
            Asset.audio_codec.is_not(None),
            Transcript.segment_count >= _SPOKEN_LINES,
            catalogued(),
        )
        .order_by(Asset.first_indexed_at.desc())
        .limit(_CANDIDATES)
    )
    for found_id, filename in spoken.all():
        proxy = await _proxy_of(settings, found_id)
        if proxy is not None:
            return SpeechSample(found_id, SPOKEN, "video", filename), proxy
    newest = await db.execute(
        select(Asset.id, Asset.filename)
        .where(
            Asset.media_type == "video",
            Asset.audio_codec.is_not(None),
            catalogued(),
        )
        .order_by(Asset.first_indexed_at.desc())
        .limit(_CANDIDATES)
    )
    for found_id, filename in newest.all():
        proxy = await _proxy_of(settings, found_id)
        if proxy is not None:
            return SpeechSample(found_id, NEWEST, "video", filename), proxy
    return SpeechSample(None, TONE, None, None), None


def _peak_rss_gb() -> float | None:
    """The most memory this process has held, in GB (macOS counts bytes, Linux KB)."""
    try:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (OSError, ValueError):
        return None
    scale = 1 if sys.platform == "darwin" else 1024
    return peak * scale / 1e9 if peak > 0 else None


def _listen(
    choice: speech_engine.Choice, settings: Settings, proxy: Path | None, scratch: Path
) -> dict[str, Any]:
    """In a thread: cut the sample, run the engine once, measure."""
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        wav = Path(work) / "sample.wav"
        try:
            if proxy is None:
                ffmpeg.speech_tone(wav, TONE_S)
            else:
                ffmpeg.speech_sample(proxy, wav, SAMPLE_S)
        except ffmpeg.FfmpegError as err:
            raise SampleFailed(f"The sample could not be cut: {err}") from None
        measured = listen_to(choice, settings, wav, scratch)
    heard = str(measured.pop("text"))
    return {"heard": heard[:HEARD_LENGTH], **measured}


def listen_to(
    choice: speech_engine.Choice,
    settings: Settings,
    wav: Path,
    scratch: Path,
    hints: str | None = None,
) -> dict[str, Any]:
    """Run the engine once over `wav` and measure it: everything it heard
    (`text`), its word count, and the time and memory it took. Blocking."""
    provider: transcription.TranscriptionProvider
    if choice.engine == "mlx" and choice.model is not None:
        # Without the processor behind it: a try that quietly fell back
        # would report the wrong engine's figures.
        provider = transcription.MlxWhisperProvider(
            choice.model.python, choice.model.folder, choice.model.name, scratch=scratch
        )
    else:
        provider = speech_engine.provider_for(choice, settings)
    # The processor's engine keeps its model between files. Loaded here when
    # it is not held, so the load is told apart from the listening.
    warm = getattr(provider, "warm", None)
    loaded: float | None = None
    started = time.monotonic()
    try:
        if callable(warm):
            loaded = warm()
        heard = provider.transcribe(wav, hints)
    except Exception as err:
        raise SampleFailed(f"It could not listen to the sample: {err}") from err
    wall = time.monotonic() - started
    run = getattr(provider, "last_run", None)
    text = " ".join(seg.text for seg in heard.segments).strip()
    if isinstance(run, transcription.MlxRun):
        seconds, load = run.seconds, run.load_seconds
        memory, source = run.peak_memory_gb, "runtime"
    else:
        # None: the model was already loaded, so nothing was spent on it.
        seconds, load = wall - (loaded or 0.0), loaded
        memory, source = _peak_rss_gb(), "process"
    return {
        "text": text,
        "words": sum(len(seg.words) for seg in heard.segments),
        "audio_seconds": heard.duration_s or None,
        "seconds": seconds if seconds is not None else wall,
        # Start to finish, whatever the engine: loading included when it loaded.
        "wall_seconds": wall,
        "load_seconds": load,
        "memory_gb": memory,
        "memory_source": source if memory is not None else None,
        "written_by": heard.model_name,
    }


async def run(
    db: AsyncSession,
    settings: Settings,
    choice: speech_engine.Choice,
    asset_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """One try, as the job's result: what the page's card shows."""
    sample, proxy = await pick(db, settings, asset_id)
    scratch = settings.data_dir / "tmp"
    measured = await asyncio.to_thread(_listen, choice, settings, proxy, scratch)
    model = choice.model
    return {
        "kind": "speech",
        "sample": {
            "asset_id": None if sample.asset_id is None else str(sample.asset_id),
            "media_type": sample.media_type,
            "filename": sample.filename,
            "label": sample.label,
        },
        "answer": {"heard": measured["heard"], "words": measured["words"]},
        "raw": measured["heard"],
        "structured_ok": True,
        "engine": choice.engine,
        "engine_reason": choice.reason,
        "audio_seconds": measured["audio_seconds"],
        "seconds": measured["seconds"],
        "load_seconds": measured["load_seconds"],
        "memory_gb": measured["memory_gb"],
        "memory_source": measured["memory_source"],
        "written_by": measured["written_by"],
        "runtime": "mlx-whisper" if model is not None and choice.engine == "mlx" else None,
        "runtime_version": model.runtime_version if model is not None else None,
        "demo": False,
    }
