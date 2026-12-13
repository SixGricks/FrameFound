"""Speech transcription provider interface + local faster-whisper backend.

The provider contract is deliberately tiny: a path in, timestamped segments
out. Diarization, word alignment, and cloud backends can implement the same
protocol later without touching callers.
"""

import json
import math
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import structlog

from framefound.ai.runtime import models_dir
from framefound.config import get_settings

log = structlog.get_logger()

# Hallucination guards, tuned against real music-bed audio.
MIN_AVG_LOGPROB = -1.0
MAX_NO_SPEECH_PROB = 0.6
# Whisper's own "this decode failed" signal: text that compresses this well
# may be a repetition loop ("the the the ..."). It is only a hint, never a
# verdict on its own — see keep_segment.
MAX_COMPRESSION_RATIO = 2.4

# Phrases Whisper is known to invent over room tone and music beds — it
# learned them from the closing credits of subtitled video. Nobody on an
# auction floor or a property walk-through says them, so a cue that is
# nothing else is dropped outright, however confident the model claims to be.
HALLUCINATED_PHRASES = frozenset(
    {
        "thank you for watching",
        "thanks for watching",
        "thank you so much for watching",
        "please subscribe",
        "like and subscribe",
        "please like and subscribe",
        "subtitles by the amara org community",
        "transcription by castingwords",
        "subtitles by",
    }
)


def _normalised(text: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in text.lower()).split())


def keep_segment(
    text: str,
    avg_logprob: float | None,
    no_speech_prob: float | None,
    compression_ratio: float | None = None,
) -> bool:
    """Whether a decoded cue is speech someone actually said.

    Silence is Whisper's rule, not either signal alone: a cue is treated as
    invented only when it is *both* probably-not-speech and low-confidence.
    Dropping on either one threw away real dialogue — an auctioneer over a
    generator, a seller with an accent — which is exactly the talking the
    catalogue exists to find.

    Repetition follows the same rule. faster-whisper measures the
    compression ratio over the whole ~30 s decoded window, keeps the window
    when no temperature brings it under 2.4, and stamps that ratio on every
    cue cut from it. An auctioneer's chant ("fifty, fifty, now fifty-five,
    fifty-five...") compresses past 2.4 however clearly it was heard, so
    dropping on the ratio alone erased the bid calling — and any ordinary
    speech sharing its window. A loop the model was also unsure of goes.
    """
    clean = text.strip()
    if len(clean) <= 1:
        return False
    if _normalised(clean) in HALLUCINATED_PHRASES:
        return False
    unsure = avg_logprob is not None and avg_logprob <= MIN_AVG_LOGPROB
    if unsure and compression_ratio is not None and compression_ratio > MAX_COMPRESSION_RATIO:
        return False
    silent = no_speech_prob is not None and no_speech_prob >= MAX_NO_SPEECH_PROB
    return not (unsure and silent)


@dataclass(frozen=True)
class Word:
    """One spoken word and when it was said. `text` is as the recogniser
    wrote it; glossary fixes are made to the segment's text, not here."""

    start_s: float
    end_s: float
    text: str


@dataclass(frozen=True)
class SpeechSegment:
    start_s: float
    end_s: float
    text: str
    confidence: float | None = None
    # Empty when the source has no word timing (an imported subtitle file,
    # or an engine that does not give it).
    words: tuple[Word, ...] = ()


@dataclass(frozen=True)
class TranscriptionResult:
    language: str
    language_probability: float
    duration_s: float
    model_name: str
    segments: list[SpeechSegment] = field(default_factory=list)


class TranscriptionProvider(Protocol):
    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        """`hints` is a line of names the speakers are likely to say (a
        library's glossary); an engine that cannot use it ignores it."""
        ...


class TranscriptionUnavailable(RuntimeError):
    """The configured provider cannot run on this host/installation."""


def _words(raw: object) -> tuple[Word, ...]:
    found = []
    for word in raw if isinstance(raw, list | tuple) else ():
        text = str(getattr(word, "word", "")).strip()
        start, end = getattr(word, "start", None), getattr(word, "end", None)
        if text and start is not None and end is not None:
            found.append(Word(start_s=float(start), end_s=max(float(start), float(end)), text=text))
    return tuple(found)


# The faster-whisper provider whose weights are loaded, by device.
_loaded: dict[str, "FasterWhisperProvider"] = {}


class FasterWhisperProvider:
    """Local CTranslate2-based Whisper. Model weights download on first use
    into the models volume; int8 on CPU, float16 on CUDA."""

    def __init__(
        self,
        model_size: str,
        device: str,
        download_root: str | None = None,
        name: str | None = None,
    ) -> None:
        # A size faster-whisper knows by name ("small"), which it downloads
        # itself on first use; or the folder of a model downloaded through
        # the AI models page, with `name` as what a transcript records.
        self._model_size = model_size
        self._name = name or f"faster-whisper/{model_size}"
        self._device = device
        self._download_root = download_root or models_dir()
        self._model: object | None = None

    def release(self) -> None:
        """Let go of the loaded weights; the next file loads them again."""
        self._model = None

    def warm(self) -> float | None:
        """Load the weights now if they are not held: the seconds that took,
        or None when they were already loaded."""
        if self._model is not None:
            return None
        started = time.monotonic()
        self._load()
        return time.monotonic() - started

    def _load(self) -> object:
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as err:
                raise TranscriptionUnavailable(
                    "Speech recognition is not installed on this server"
                ) from err
            compute = "float16" if self._device == "cuda" else "int8"
            log.info("transcription.loading_model", model=self._model_size, device=self._device)
            # One set of weights per device in a process: the built-in size
            # and a model chosen on the AI models page are separate providers,
            # and the one no longer used must not stay in the Mac's memory.
            held = _loaded.get(self._device)
            if held is not None and held is not self:
                held.release()
            _loaded[self._device] = self
            self._model = WhisperModel(
                self._model_size,
                device=self._device,
                compute_type=compute,
                download_root=self._download_root,
                # Leave cores for the API/UI on shared hosts; raise with hardware.
                cpu_threads=get_settings().whisper_threads,
                num_workers=1,
            )
        return self._model

    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        model = self._load()
        options: dict[str, object] = {
            # Beam search is the accuracy Whisper is benchmarked at; on a CPU
            # it costs several times the greedy decode, so it is a GPU luxury.
            "beam_size": 5 if self._device == "cuda" else 1,
            # Whisper invents dialogue from music beds and room tone. Silero
            # VAD skips non-speech audio outright, which both removes the
            # hallucinations and shortens the work (seen on stock music in a
            # real library).
            "vad_filter": True,
            "condition_on_previous_text": False,  # stops repetition loops
            # Each word's own start and end: selects and cuts are trimmed to
            # the gap between words rather than to a cue's edge.
            "word_timestamps": True,
        }
        if hints:
            # The library's names. Given as hotwords rather than an initial
            # prompt because a prompt is forgotten after the first 30 s
            # window when the previous text is not carried forward, and
            # hotwords are shown to the model again for every window.
            options["hotwords"] = hints
        try:
            segments_iter, info = model.transcribe(str(source), **options)  # type: ignore[attr-defined]
        except TypeError:
            # A faster-whisper from before hotwords existed. The names then
            # reach the first window only, which is better than not at all.
            if "hotwords" not in options:
                raise
            options["initial_prompt"] = options.pop("hotwords")
            segments_iter, info = model.transcribe(str(source), **options)  # type: ignore[attr-defined]
        segments = [
            SpeechSegment(
                start_s=float(seg.start),
                end_s=float(seg.end),
                text=seg.text.strip(),
                confidence=float(seg.avg_logprob) if seg.avg_logprob is not None else None,
                words=_words(getattr(seg, "words", None)),
            )
            for seg in segments_iter
            if keep_segment(
                seg.text,
                seg.avg_logprob,
                seg.no_speech_prob,
                getattr(seg, "compression_ratio", None),
            )
        ]
        return TranscriptionResult(
            language=info.language,
            language_probability=float(info.language_probability),
            duration_s=float(info.duration),
            model_name=self._name,
            segments=segments,
        )


# --- MLX Whisper: the Apple graphics chip ------------------------------------------

# The file MLX Whisper's own Python is given (it imports nothing of ours).
MLX_CHILD = Path(__file__).with_name("mlx_whisper_child.py")
# Speech is listened to many times faster than it was said; a child still
# running after this long has hung, and the file goes to the processor.
MLX_TIMEOUT_S = 3600.0

# What a child process is given of this one's environment: enough to find
# ffmpeg and a home, and none of framefound.env (kinds.PASSED_ON's rule).
_PASSED_ON = ("PATH", "HOME", "TMPDIR", "USER", "LANG", "LC_ALL")

MlxRunner = Callable[
    [Sequence[str], str, Mapping[str, str], float], "subprocess.CompletedProcess[str]"
]


@dataclass(frozen=True)
class MlxRun:
    """What one run of MLX Whisper measured, beside the words."""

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


def _mlx_words(raw: object) -> tuple[Word, ...]:
    found = []
    for word in raw if isinstance(raw, list) else ():
        if not isinstance(word, dict):
            continue
        text = str(word.get("word", "")).strip()
        start, end = _finite(word.get("start")), _finite(word.get("end"))
        if text and start is not None and end is not None:
            found.append(Word(start_s=start, end_s=max(start, end), text=text))
    return tuple(found)


def read_mlx_answer(answer: Mapping[str, Any], model_name: str) -> TranscriptionResult:
    """The child's answer as the one transcript form, through the same guards
    against invented speech as the processor engine's."""
    segments = []
    for seg in answer.get("segments") or ():
        if not isinstance(seg, dict):
            continue
        start, end = _finite(seg.get("start")), _finite(seg.get("end"))
        text = str(seg.get("text", ""))
        if start is None or end is None:
            continue
        logprob = _finite(seg.get("avg_logprob"))
        if not keep_segment(
            text, logprob, _finite(seg.get("no_speech_prob")), _finite(seg.get("compression_ratio"))
        ):
            continue
        segments.append(
            SpeechSegment(
                start_s=start,
                end_s=max(start, end),
                text=text.strip(),
                confidence=logprob,
                words=_mlx_words(seg.get("words")),
            )
        )
    return TranscriptionResult(
        language=str(answer.get("language") or "en"),
        # MLX Whisper names the language and not how sure it was.
        language_probability=0.0,
        duration_s=_finite(answer.get("duration_s")) or 0.0,
        model_name=model_name,
        segments=segments,
    )


class MlxWhisperProvider:
    """Whisper on the Apple graphics chip, by MLX Whisper's own Python.

    `python` is the interpreter of the installed runtime and `model_dir` the
    model's folder; nothing is imported here and nothing is fetched there
    (the child is offline and is only ever given a folder). `last_run` holds
    what the newest call measured, for "Try it on a sample".
    """

    def __init__(
        self,
        python: Path,
        model_dir: Path,
        model_name: str,
        *,
        run: MlxRunner = _run_child,
        scratch: Path | None = None,
    ) -> None:
        self._python = python
        self._model_dir = model_dir
        self._model_name = model_name
        self._run = run
        self._scratch = scratch
        self.last_run: MlxRun | None = None

    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        import os

        if self._scratch is not None:
            self._scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self._scratch) as work:
            out = Path(work) / "answer.json"
            request = json.dumps(
                {
                    "audio": str(source),
                    "model": str(self._model_dir),
                    "out": str(out),
                    "hints": hints or "",
                }
            )
            env = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
            # It can fetch nothing: a name where a folder belongs fails.
            env.update(
                HF_HUB_OFFLINE="1",
                HF_HUB_DISABLE_TELEMETRY="1",
                HF_HOME=str(Path(work) / "hf-home"),
            )
            try:
                argv = [str(self._python), str(MLX_CHILD)]
                done = self._run(argv, request, env, MLX_TIMEOUT_S)
            except (OSError, subprocess.TimeoutExpired) as err:
                raise TranscriptionUnavailable(
                    f"MLX Whisper could not be run ({type(err).__name__})"
                ) from err
            if done.returncode != 0:
                tail = (done.stderr or "").strip().splitlines()[-3:]
                raise TranscriptionUnavailable(
                    "MLX Whisper stopped without an answer: " + " | ".join(tail)[:400]
                )
            try:
                answer = json.loads(out.read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                raise TranscriptionUnavailable("MLX Whisper left no answer to read") from err
        if not isinstance(answer, dict):
            raise TranscriptionUnavailable("MLX Whisper's answer was not in the form expected")
        self.last_run = MlxRun(
            seconds=_finite(answer.get("seconds")),
            load_seconds=_finite(answer.get("load_seconds")),
            peak_memory_gb=_finite(answer.get("peak_memory_gb")),
        )
        return read_mlx_answer(answer, self._model_name)


class WithFallback:
    """One engine, and the processor behind it.

    Whatever stops the first (its program gone, a model that will not load,
    a hang), the file is still transcribed: a clip without its words is the
    worse outcome, and the transcript's `model_name` says which engine wrote it.
    """

    def __init__(self, first: TranscriptionProvider, then: TranscriptionProvider) -> None:
        self._first = first
        self._then = then

    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        try:
            return self._first.transcribe(source, hints)
        except Exception:
            log.warning("transcription.fell_back_to_processor", exc_info=True)
            return self._then.transcribe(source, hints)


_provider: TranscriptionProvider | None = None
_processor: TranscriptionProvider | None = None


def processor_provider() -> TranscriptionProvider:
    """faster-whisper on the processor (int8), whatever `compute` says. Cached.

    On an install whose `compute` is the processor this is the one provider
    there has always been (`get_transcription_provider`), not a second copy
    of the model beside it.
    """
    global _processor
    if get_settings().compute != "cuda":
        return get_transcription_provider()
    if _processor is None:
        _processor = FasterWhisperProvider(get_settings().whisper_model, "cpu")
    return _processor


# The model chosen on the AI models page for the processor, as loaded: one
# at a time. Choosing another lets go of this one, so two sets of weights
# are never held for the same job.
_chosen: tuple[tuple[str, str, str], TranscriptionProvider] | None = None


def chosen_provider(folder: Path, name: str, device: str = "cpu") -> TranscriptionProvider:
    """faster-whisper on the model in `folder` (downloaded through the AI
    models page), recording `name` on what it writes. Cached, one at a time."""
    global _chosen
    key = (str(folder), name, device)
    if _chosen is None or _chosen[0] != key:
        _chosen = (key, FasterWhisperProvider(str(folder), device, name=name))
    return _chosen[1]


def get_transcription_provider() -> TranscriptionProvider:
    """Provider factory (cached per process). Swappable in tests."""
    global _provider
    if _provider is None:
        settings = get_settings()
        device = "cuda" if settings.compute == "cuda" else "cpu"
        _provider = FasterWhisperProvider(settings.whisper_model, device)
    return _provider
