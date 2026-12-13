"""Read one script aloud with Kokoro. Run by the Kokoro program's own Python.

FrameFound never imports this program: this file is handed to the
interpreter of the environment the AI models page installed (`<runtimes>/
kokoro-onnx/<version>/venv`), and imports nothing of FrameFound's. It reads
one JSON request on standard input and writes one JSON answer to the file
the request names, not to standard output, which the libraries are free to
print on.

The request: `model` (the ONNX file), `voice` (one voice's file: rows of 256
numbers, read as plain numbers and never unpickled), `text`, `speed` (0.5 to
2.0), `language` ("en-us" or "en-gb"), `wav` (where the sound goes) and
`out` (where the answer goes). Nothing is fetched: both are paths.

The sound is written as a plain mono 16-bit WAV. FrameFound, not this file,
then marks it as a synthetic voice (ai/synthetic_wav.py).

The answer: `audio_seconds`, `load_seconds`, `seconds`, `sample_rate` and
`peak_memory_gb` (the most memory this process held; None when the system
cannot say).
"""

import json
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

VOICE_WIDTH = 256


def _peak_gb() -> float | None:
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:  # noqa: BLE001 - a system without it: the figure is left out
        return None
    # macOS counts bytes, Linux kilobytes.
    return peak / 1e9 if sys.platform == "darwin" else peak * 1024 / 1e9


def main() -> int:
    request: dict[str, Any] = json.load(sys.stdin)
    import numpy as np

    started = time.monotonic()
    from kokoro_onnx import Kokoro  # type: ignore[import-not-found]

    voice = np.fromfile(request["voice"], dtype=np.float32).reshape(-1, 1, VOICE_WIDTH)
    with tempfile.TemporaryDirectory() as work:
        # The program opens a file of voices when it starts. It is given one
        # that holds this voice alone, made here from the plain numbers.
        voices = Path(work) / "voices.npz"
        np.savez(voices, voice=voice)
        speaker = Kokoro(request["model"], str(voices))
        loaded = time.monotonic()
        sound, rate = speaker.create(
            request["text"],
            voice,
            speed=float(request.get("speed") or 1.0),
            lang=str(request.get("language") or "en-us"),
        )
    done = time.monotonic()
    pcm = (np.clip(sound, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(request["wav"], "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(int(rate))
        out.writeframes(pcm.tobytes())
    answer = {
        "audio_seconds": len(pcm) / float(rate),
        "load_seconds": loaded - started,
        "seconds": done - loaded,
        "sample_rate": int(rate),
        "peak_memory_gb": _peak_gb(),
    }
    with open(request["out"], "w", encoding="utf-8") as handle:
        json.dump(answer, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
