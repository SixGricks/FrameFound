"""Transcribe one file with MLX Whisper. Run by MLX Whisper's own Python.

FrameFound never imports MLX: this file is handed to the interpreter of the
environment the AI models page installed (`<runtimes>/mlx-whisper/<version>/
venv`), and imports nothing of FrameFound's. It reads one JSON request on
standard input and writes one JSON answer to the file the request names —
not to standard output, which the libraries are free to print on.

The request: `audio` (a file ffmpeg can read), `model` (a folder; never a
name, so nothing is fetched), `out` (where the answer goes), and optionally
`hints` (a line of names) and `language`.

The answer: `language`, `duration_s`, `load_seconds`, `seconds`,
`peak_memory_gb` (None when this MLX cannot say) and `segments`, each with
`start`, `end`, `text`, `avg_logprob`, `no_speech_prob`, `compression_ratio`
and `words` (`start`, `end`, `word`).
"""

import json
import sys
import time
from typing import Any

# Silence longer than this beside a doubtful cue is skipped rather than
# written down: MLX Whisper has no voice detector of its own, and this is
# its guard against words invented over music and room tone.
SILENCE_S = 2.0


def _peak_gb(mx: Any) -> float | None:
    """The most memory MLX held, in GB. Its name has moved between versions."""
    for owner in (mx, getattr(mx, "metal", None)):
        read = getattr(owner, "get_peak_memory", None)
        if read is None:
            continue
        try:
            return float(read()) / 1e9
        except Exception:  # noqa: S112 - an older MLX: try the other name
            continue
    return None


def _number(value: Any) -> float | None:
    """A plain float for the answer file (the library's own may be an array's)."""
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def main() -> int:
    request = json.load(sys.stdin)
    import mlx.core as mx  # type: ignore[import-not-found]
    from mlx_whisper.audio import SAMPLE_RATE, load_audio  # type: ignore[import-not-found]
    from mlx_whisper.transcribe import (  # type: ignore[import-not-found]
        ModelHolder,
        transcribe,
    )

    audio = load_audio(request["audio"])
    started = time.monotonic()
    # Loaded apart from the listening so the two times can be told apart; the
    # call below finds it already held.
    ModelHolder.get_model(request["model"], mx.float16)
    loaded = time.monotonic()
    options: dict[str, Any] = {
        "path_or_hf_repo": request["model"],
        "verbose": None,
        "word_timestamps": True,
        # As the processor engine: a repetition is not fed back in.
        "condition_on_previous_text": False,
        "hallucination_silence_threshold": SILENCE_S,
    }
    if request.get("hints"):
        options["initial_prompt"] = request["hints"]
    if request.get("language"):
        options["language"] = request["language"]
    heard = transcribe(audio, **options)
    done = time.monotonic()
    answer = {
        "language": heard.get("language") or "",
        "duration_s": len(audio) / SAMPLE_RATE,
        "load_seconds": loaded - started,
        "seconds": done - loaded,
        "peak_memory_gb": _peak_gb(mx),
        "segments": [
            {
                "start": float(seg["start"]),
                "end": float(seg["end"]),
                "text": str(seg["text"]),
                "avg_logprob": _number(seg.get("avg_logprob")),
                "no_speech_prob": _number(seg.get("no_speech_prob")),
                "compression_ratio": _number(seg.get("compression_ratio")),
                "words": [
                    {"start": float(w["start"]), "end": float(w["end"]), "word": str(w["word"])}
                    for w in seg.get("words") or ()
                ],
            }
            for seg in heard.get("segments") or ()
        ],
    }
    with open(request["out"], "w", encoding="utf-8") as out:
        json.dump(answer, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
