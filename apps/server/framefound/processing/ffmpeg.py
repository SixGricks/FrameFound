"""FFmpeg invocations for derivative generation.

Safety rules as in probe.py: argv arrays only, hard timeouts, no shell.
NVENC (and VideoToolbox, on a macOS worker) is auto-detected once per
process and falls back to x264 silently — hardware is an accelerator, never
a requirement.
"""

import functools
import shutil
import subprocess
import sys
from pathlib import Path

import structlog

from framefound.config import get_settings

log = structlog.get_logger()

POSTER_TIMEOUT_S = 120
WAVEFORM_TIMEOUT_S = 300
PROXY_TIMEOUT_S = 4 * 3600  # long-form sermons/auctions at CPU speed

# Stills are read end to end, and library storage is usually a network
# share. Deliberately pessimistic: a floor of 2 MB/s leaves headroom under
# the 5.2 MB/s measured on the reference SMB mount, so a slow evening on
# the network does not turn into a failed thumbnail.
SLOW_STORAGE_BPS = 2 * 1024 * 1024
MAX_STILL_TIMEOUT_S = 30 * 60


class FfmpegError(RuntimeError):
    pass


# What `_run` says when ffmpeg failed and no better verdict (damaged file,
# out of memory, too slow) applies: the one failure worth a second encoder.
COULD_NOT_PROCESS = "The file could not be processed"


def _with_thread_cap(argv: list[str]) -> list[str]:
    """Cap threads for both the decoder and the encoder.

    FFmpeg defaults to every core, which starves the API and the database on a
    shared host. FRAMEFOUND_FFMPEG_THREADS=0 restores the default for machines
    with cores to spare.

    `-threads` is a *per-file* option, not a global one: before `-i` it
    configures the decoder, before the output path it configures the encoder.
    This originally set only the first, so x264 kept running a thread per core
    — measured on the reference deployment as 810 MB peak for one 1080p
    slideshow slide against 470 MB with the encoder actually capped, because
    each encoder thread carries its own lookahead queue of decoded frames. That
    is most of the distance to the worker's memory limit, paid on every proxy
    transcode, with the setting appearing to be in force.

    Both positions are set, so the name means what it says.
    """
    threads = get_settings().ffmpeg_threads
    if threads <= 0 or "-threads" in argv or len(argv) < 2:
        return argv
    # Last element is the output path by convention across every caller here;
    # output options belong before it.
    return [argv[0], "-threads", str(threads), *argv[1:-1], "-threads", str(threads), argv[-1]]


def _run(argv: list[str], timeout_s: int) -> None:
    if shutil.which("ffmpeg") is None:
        raise FfmpegError("ffmpeg is not installed")
    argv = _with_thread_cap(argv)
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=timeout_s, check=False
        )
    except subprocess.TimeoutExpired as err:
        raise FfmpegError("Processing took too long and was stopped") from err
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", errors="replace")[-400:]
        log.warning(
            "ffmpeg.failed", argv0=argv[:6], returncode=completed.returncode, stderr_tail=tail
        )
        # A negative return code means a signal. Empty stderr alongside it is
        # the OOM killer: ffmpeg never got to say anything. Reporting that as
        # "could not be processed" sends the operator hunting for a corrupt
        # file when the answer is that the frame did not fit in the container.
        if completed.returncode < 0 and not tail.strip():
            raise FfmpegError(
                "Ran out of memory. This file is too large to process within "
                "the worker's memory limit."
            )
        damage = damage_verdict(tail)
        if damage:
            raise FfmpegError(damage)
        raise FfmpegError(COULD_NOT_PROCESS)


# Signatures that are a verdict about the *file*, not about our processing of
# it. Found in deployment: 21 assets in one library were interrupted recordings
# — a drone battery dying mid-flight, a card pulled before the container was
# finalised — and reporting them as "could not be processed" told the operator
# nothing they could act on. These files will not open in Premiere either, and
# some are recoverable with a repair tool, so saying so plainly matters.
DAMAGE_SIGNATURES = (
    ("moov atom not found", "unfinished"),
    ("Invalid data found when processing input", "unreadable"),
    ("could not find codec parameters", "unreadable"),
    ("Format not recognised", "unreadable"),
)


def damage_verdict(stderr_tail: str) -> str | None:
    """A plain-language verdict when ffmpeg says the file itself is broken."""
    lowered = stderr_tail.lower()
    for signature, kind in DAMAGE_SIGNATURES:
        if signature.lower() in lowered:
            if kind == "unfinished":
                return (
                    "This file is damaged: its index is missing, which usually "
                    "means the recording was interrupted before the camera "
                    "finished writing it. It will not open in an editor either. "
                    "Repair tools can sometimes recover the footage."
                )
            return (
                "This file is damaged or in a format ffmpeg cannot read. It is "
                "unlikely to open in an editor either."
            )
    return None


def _encoder_works(codec: str) -> bool:
    """Functionally probe a hardware encoder with a tiny test encode.

    Checking `-encoders` output is NOT sufficient: builds list h264_nvenc
    whenever it was compiled in, even with no NVIDIA GPU present, and then
    fail at open time (found in deployment). VideoToolbox is the same shape:
    listed by every macOS build, usable only where the media engine is."""
    if shutil.which("ffmpeg") is None:
        return False
    try:
        completed = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "nullsrc=s=256x256:d=0.1",
                "-c:v",
                codec,
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        return completed.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@functools.cache
def nvenc_available() -> bool:
    """NVIDIA's encoder, on the server with a GPU passed through."""
    return _encoder_works("h264_nvenc")


@functools.cache
def videotoolbox_available() -> bool:
    """Apple's media engine, on the native Mac install (docs/mac.md)."""
    return sys.platform == "darwin" and _encoder_works("h264_videotoolbox")


def videotoolbox_proxy_args(height: int) -> list[str] | None:
    """FFmpeg video-codec arguments for a proxy made on Apple's media engine.

    The argv slice that replaces libx264's
    `["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]`, or None to
    keep using libx264 on this machine.

    h264_videotoolbox has no CRF. It takes either a constant quality
    (`-q:v 1..100`, Apple silicon only) or a target bitrate (`-b:v`).
    Constant quality tracks the footage like CRF did — a static interior
    gets a small file, a drone pass over trees a big one — where a bitrate
    either starves busy shots (blocky foliage, which the motion analysis
    reads as texture) or wastes space on still ones. So constant quality,
    with no bitrate, at the `proxy_videotoolbox_quality` setting for every
    `height`.
    `-allow_sw 0`: the media engine or nothing, never Apple's own software
    encoder, which is slower than libx264; a file the engine refuses is
    made with libx264 instead (`transcode_proxy`).

    Proxies feed the browser player, contact sheets and the shot motion
    pass; Premiere's own proxies are separate files and unaffected.
    """
    # Constant quality, as the December brief asks for proxies made on the
    # media engine. The default of 60 is a middle value chosen to sit near
    # CRF 23; it has not yet been looked at on real footage (docs/mac.md).
    # FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY=0 goes back to the CPU encoder.
    quality = get_settings().proxy_videotoolbox_quality
    if quality <= 0:
        return None
    return ["-c:v", "h264_videotoolbox", "-q:v", str(min(quality, 100)), "-allow_sw", "0"]


def extract_poster(src: Path, dst: Path, at_seconds: float, max_width: int = 1920) -> None:
    """Grab one representative frame as a JPEG poster.

    JPEG via the built-in mjpeg encoder: ffmpeg routes .webp through
    libwebp_anim, which fails deterministically on some high-resolution
    sources (found in deployment)."""
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, at_seconds):.3f}",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({max_width},iw)':-2",
            "-c:v",
            "mjpeg",
            # 10-bit/4:2:2 sources (ProRes) need explicit conversion to the
            # JPEG-native full-range 4:2:0 format (found in deployment).
            "-pix_fmt",
            "yuvj420p",
            "-qscale:v",
            "3",
            str(dst),
        ],
        POSTER_TIMEOUT_S,
    )
    # A seek past EOF yields zero frames but exit code 0 (image2 muxer writes
    # nothing). Success means a file exists.
    if not dst.is_file() or dst.stat().st_size == 0:
        raise FfmpegError("No frame could be extracted from the video")


def extract_still(src: Path, dst: Path, at_seconds: float) -> None:
    """One frame at full size and full depth, for an editor: a 16-bit TIFF.

    GELCO's drone clips are 10-bit HEVC. A JPEG grab keeps 256 levels a
    channel of their 1,024 (and a first try came out at quality ~75), so a
    sky pushed in Lightroom bands; a 16-bit TIFF keeps them all. Deflate
    compression brings a 4K frame to a few tens of megabytes."""
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-ss",
            f"{max(0.0, at_seconds):.3f}",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb48le",
            "-compression_algo",
            "deflate",
            str(dst),
        ],
        POSTER_TIMEOUT_S,
    )
    if not dst.is_file() or dst.stat().st_size == 0:
        raise FfmpegError("No frame could be extracted from the video")


def downscale_still(src: Path, dst: Path, max_edge: int) -> None:
    """Scale a still image down during decode, writing a JPEG.

    For images Pillow cannot hold in memory — multi-gigabyte 16-bit TIFF
    exports, mainly. FFmpeg scales as it decodes rather than materialising the
    full raster and then copying it.

    JPEG rather than WebP for the same reason as `extract_poster`: ffmpeg
    routes .webp through libwebp_anim, which fails on some high-resolution
    sources. The caller re-encodes this much smaller intermediate.

    The timeout scales with file size. A video poster seeks and reads a few
    megabytes, so a flat two minutes is generous; a still has to be read end
    to end, and library storage is a network share. Measured throughput on the
    reference deployment was 5.2 MB/s over SMB, which puts a 1 GB TIFF at
    three minutes of reading before decoding starts.
    """
    try:
        size_bytes = src.stat().st_size
    except OSError:
        size_bytes = 0
    timeout_s = min(MAX_STILL_TIMEOUT_S, POSTER_TIMEOUT_S + int(size_bytes / SLOW_STORAGE_BPS))

    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale={max_edge}:{max_edge}:force_original_aspect_ratio=decrease",
            "-c:v",
            "mjpeg",
            "-pix_fmt",
            "yuvj420p",
            "-qscale:v",
            "2",
            str(dst),
        ],
        timeout_s,
    )
    if not dst.is_file() or dst.stat().st_size == 0:
        raise FfmpegError("The image could not be decoded")


X264_PROXY_ARGS = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"]


def proxy_args(
    src: Path,
    dst: Path,
    height: int = 1080,
    speech: Path | None = None,
    streams: int = 0,
    cpu: bool = False,
) -> tuple[list[str], str]:
    """ffmpeg argv for a proxy, and the codec it uses.

    With `speech` and at least one audio stream, the same run also writes
    the 16 kHz mono track transcription listens to (as speech_mix_args
    makes it). An original on a network share is then read once for both,
    where it used to be read through a second time for the transcript.
    `cpu`: libx264 whatever this machine has (see transcode_proxy).
    """
    scale = f"scale=-2:'min({height},ih)'"
    apple = videotoolbox_proxy_args(height) if videotoolbox_available() else None
    if cpu:
        codec_args = X264_PROXY_ARGS
        codec = "libx264"
    elif nvenc_available():
        codec_args = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "26"]
        codec = "h264_nvenc"
    elif apple is not None:
        codec_args = apple
        codec = "h264_videotoolbox"
    else:
        codec_args = X264_PROXY_ARGS
        codec = "libx264"
    argv = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    also_speech = speech is not None and streams >= 1
    if also_speech:
        # Two outputs, the speech track first: each says which streams it
        # takes, and the proxy stays the last thing on the line, where the
        # thread cap puts the encoder's `-threads` (_with_thread_cap).
        if streams > 1:
            inputs = "".join(f"[0:a:{i}]" for i in range(streams))
            argv += ["-filter_complex", f"{inputs}{speech_mix(streams)}[speech]"]
        argv += ["-map", "[speech]" if streams > 1 else "0:a:0", "-vn"]
        argv += ["-ac", "1", "-ar", str(SPEECH_SAMPLE_RATE), "-c:a", "pcm_s16le"]
        argv += ["-f", "wav", str(speech)]
        argv += ["-map", "0:v:0", "-map", "0:a:0"]
    argv += ["-vf", scale, *codec_args]
    argv += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    argv += ["-movflags", "+faststart", str(dst)]
    return argv, codec


def transcode_proxy(
    src: Path, dst: Path, height: int = 1080, speech: Path | None = None, streams: int = 0
) -> str:
    """1080p (default) H.264+AAC faststart MP4 proxy. Returns the codec used.
    `speech` and `streams`: see proxy_args."""
    argv, codec = proxy_args(src, dst, height, speech, streams)
    try:
        _run(argv, PROXY_TIMEOUT_S)
    except FfmpegError as err:
        # The media engine refuses a few sources (odd sizes, some 4:2:2 and
        # 10-bit footage); the CPU makes those, slower. A damaged file, one
        # out of memory or one too slow would fail the same way again.
        if codec != "h264_videotoolbox" or str(err) != COULD_NOT_PROCESS:
            raise
        log.warning("proxy.videotoolbox_refused", src=str(src), error=str(err)[:300])
        argv, codec = proxy_args(src, dst, height, speech, streams, cpu=True)
        _run(argv, PROXY_TIMEOUT_S)
    return codec


def render_waveform(src: Path, dst: Path, width: int = 1200, height: int = 160) -> None:
    """Waveform overview image for audio assets."""
    _run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-filter_complex",
            f"aformat=channel_layouts=mono,showwavespic=s={width}x{height}:colors=#4a9eff",
            "-frames:v",
            "1",
            str(dst),
        ],
        WAVEFORM_TIMEOUT_S,
    )


# Speech audio is decoded at the rate Whisper works at; mixing to mono there
# is a few megabytes a minute of WAV rather than the source's full PCM.
SPEECH_SAMPLE_RATE = 16000
SPEECH_TIMEOUT_S = 2 * 3600


def audio_stream_count(src: Path) -> int:
    """How many audio streams the container holds (0 when ffprobe cannot say)."""
    from framefound.processing.probe import _run_json_tool

    if shutil.which("ffprobe") is None:
        return 0
    data = _run_json_tool(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=index",
            "-print_format",
            "json",
            str(src),
        ]
    )
    if not isinstance(data, dict):
        return 0
    return len(data.get("streams") or [])


def speech_mix(streams: int) -> str:
    """The filter that sums `streams` audio streams into one (see
    speech_mix_args for why it is unnormalised and limited)."""
    return f"amix=inputs={streams}:normalize=0,alimiter=limit=0.95:level=0"


def speech_mix_args(src: Path, dst: Path, streams: int) -> list[str]:
    """ffmpeg argv: every audio stream of `src` mixed to 16 kHz mono WAV.

    Whisper's own decoder hears audio stream 0 only. Cinema and broadcast
    cameras record the on-camera mic there and the lavalier or the board
    feed on streams 2 and up, so the person actually speaking was the part
    the transcript left out.
    """
    argv = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn"]
    if streams > 1:
        inputs = "".join(f"[0:a:{i}]" for i in range(streams))
        # normalize=0: the default divides each input by the count, which
        # turns a quiet lav on one of four streams into a whisper. Summing
        # at unity has the opposite failure: cameras often carry one mic on
        # CH1 and a safety copy on CH2, so a hot PA feed of the auctioneer
        # added to itself goes past full scale and hard-clips in the s16 WAV
        # Whisper hears. The limiter, still in float, catches only those
        # peaks; level=0 stops it adding make-up gain to everything else.
        argv += ["-filter_complex", f"{inputs}{speech_mix(streams)}[speech]"]
        argv += ["-map", "[speech]"]
    else:
        argv += ["-map", "0:a:0"]
    argv += ["-ac", "1", "-ar", str(SPEECH_SAMPLE_RATE), "-c:a", "pcm_s16le", str(dst)]
    return argv


def speech_sample(src: Path, dst: Path, seconds: float) -> None:
    """Write the first `seconds` of `src`'s first audio stream as the 16 kHz
    mono WAV a speech engine is tried on."""
    argv = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-map", "0:a:0"]
    argv += ["-t", str(seconds), "-ac", "1", "-ar", str(SPEECH_SAMPLE_RATE)]
    _run([*argv, "-c:a", "pcm_s16le", str(dst)], SPEECH_TIMEOUT_S)


def speech_tone(dst: Path, seconds: int) -> None:
    """Write a tone of `seconds` as that WAV: something to time an engine on
    when the catalogue has no clip with sound."""
    argv = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi"]
    argv += ["-i", f"sine=frequency=440:duration={seconds}"]
    argv += ["-ac", "1", "-ar", str(SPEECH_SAMPLE_RATE), "-c:a", "pcm_s16le", str(dst)]
    _run(argv, SPEECH_TIMEOUT_S)


def extract_speech_audio(src: Path, dst: Path, streams: int) -> None:
    """Write the mixed speech track for transcription (see speech_mix_args)."""
    _run(speech_mix_args(src, dst, streams), SPEECH_TIMEOUT_S)


LOUDNESS_TIMEOUT_S = 600


def loudness_meter(src: Path, start_s: float | None = None, length_s: float | None = None) -> str:
    """What the EBU R 128 meter reads over `src`'s first audio stream: one
    momentary reading every 100 ms, as ffmpeg prints them (media/loudness.py
    reads the text). `start_s` and `length_s` measure only that stretch, and
    the readings' clock then starts at zero there.

    Only sound is decoded, so an hour of proxy takes seconds.
    """
    if shutil.which("ffmpeg") is None:
        raise FfmpegError("ffmpeg is not installed")
    argv = ["ffmpeg", "-nostdin", "-nostats", "-v", "error"]
    if start_s is not None and start_s > 0:
        argv += ["-ss", f"{start_s:.3f}"]
    if length_s is not None:
        argv += ["-t", f"{length_s:.3f}"]
    argv += ["-i", str(src), "-vn", "-map", "0:a:0"]
    argv += ["-af", "ebur128=metadata=1,ametadata=mode=print:key=lavfi.r128.M:file=-"]
    argv += ["-f", "null", "-"]
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=LOUDNESS_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as err:
        raise FfmpegError("Measuring loudness took too long and was stopped") from err
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", errors="replace")[-400:]
        log.warning("ffmpeg.loudness_failed", returncode=completed.returncode, stderr_tail=tail)
        raise FfmpegError("The sound could not be measured")
    return completed.stdout.decode("utf-8", errors="replace")


def level_envelope(src: Path, start_s: float | None = None, length_s: float | None = None) -> str:
    """The RMS level of `src`'s first audio stream every 20 ms, as ffmpeg
    prints it (media/cutpoints.py reads the text): where a voice starts and
    stops, which a silence detector cannot say under wind or traffic.
    `start_s` and `length_s` as for loudness_meter."""
    if shutil.which("ffmpeg") is None:
        raise FfmpegError("ffmpeg is not installed")
    argv = ["ffmpeg", "-nostdin", "-nostats", "-v", "error"]
    if start_s is not None and start_s > 0:
        argv += ["-ss", f"{start_s:.3f}"]
    if length_s is not None:
        argv += ["-t", f"{length_s:.3f}"]
    argv += ["-i", str(src), "-vn", "-map", "0:a:0"]
    graph = "aresample=16000,asetnsamples=n=320:p=0,astats=metadata=1:reset=1,"
    graph += "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-"
    argv += ["-af", graph, "-f", "null", "-"]
    try:
        completed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=LOUDNESS_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as err:
        raise FfmpegError("Measuring the sound took too long and was stopped") from err
    if completed.returncode != 0:
        tail = completed.stderr.decode("utf-8", errors="replace")[-400:]
        log.warning("ffmpeg.envelope_failed", returncode=completed.returncode, stderr_tail=tail)
        raise FfmpegError("The sound could not be measured")
    return completed.stdout.decode("utf-8", errors="replace")
