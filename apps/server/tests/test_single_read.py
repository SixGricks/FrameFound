"""One read of each original (phase 2 of the December brief).

A new video on the share was read through three times: once for its proxy,
once for its transcript and once for its frames. The proxy pass now also
writes the 16 kHz speech track, and frames and transcription run after it,
from local files.
"""

import shutil
import subprocess
import wave
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from framefound.ai import transcription as ai_transcription
from framefound.ai.transcription import SpeechSegment, TranscriptionResult
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Library
from framefound.processing import derivatives as deriv
from framefound.processing import ffmpeg
from framefound.processing import tasks as task_module

STAGES = ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames")


class Listener:
    """A speech-to-text provider that records which file it was given."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.heard: list[Path] = []
        self.fail_on = fail_on

    def transcribe(self, source: Path, hints: str | None = None) -> TranscriptionResult:
        self.heard.append(source)
        if self.fail_on is not None and source.name.endswith(self.fail_on):
            raise RuntimeError("not a sound file")
        return TranscriptionResult("en", 0.9, 1.0, "fake", [SpeechSegment(0.0, 1.0, "Hello.")])


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'once.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "single-read-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    get_settings.cache_clear()
    (tmp_path / "data").mkdir()

    sent: dict[str, list[tuple[tuple[Any, ...], dict[str, Any]]]] = {}
    for name in (*STAGES, "analyze_motion"):
        bucket = sent.setdefault(name, [])

        def record(*args: Any, _bucket: list[Any] = bucket, **kwargs: Any) -> None:
            _bucket.append((args, kwargs))

        monkeypatch.setattr(getattr(task_module, name), "delay", record)
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: {})
    monkeypatch.setattr(deriv, "store_ready", lambda _kind: None)
    monkeypatch.setattr(deriv, "ensure_space", lambda _root: None)

    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    root = tmp_path / "lib"
    root.mkdir()
    async with factory() as db:
        library = Library(name="L", root_path=str(root))
        db.add(library)
        await db.commit()
        yield {"db": db, "library": library, "sent": sent, "data": tmp_path / "data"}
    await engine.dispose()
    get_settings.cache_clear()


async def _video(env: dict[str, Any], name: str = "MVI_5249.MP4", **more: Any) -> Asset:
    fields: dict[str, Any] = {"audio_codec": "aac", **more}
    asset = Asset(
        library_id=env["library"].id,
        relative_path=name,
        filename=name,
        extension=name.rsplit(".", 1)[-1].lower(),
        media_type="video",
        size_bytes=10,
        mtime=datetime.now(UTC),
        **fields,
    )
    env["db"].add(asset)
    await env["db"].commit()
    return asset


def _queued(env: dict[str, Any]) -> dict[str, int]:
    return {name: len(env["sent"][name]) for name in STAGES}


# --- the order of the stages --------------------------------------------------


async def test_a_new_video_waits_for_its_proxy_before_frames_and_words(
    env: dict[str, Any],
) -> None:
    asset = await _video(env)

    await task_module._extract(env["db"], asset, env["library"], Path("unused"))
    assert _queued(env) == {
        "generate_derivatives": 1,
        "generate_proxy": 1,
        "transcribe_asset": 0,
        "sample_frames": 0,
    }
    assert env["sent"]["generate_proxy"] == [((str(asset.id),), {"chain": True})]


@pytest.mark.parametrize("case", ["proxies off", "braw", "audio"])
async def test_files_without_a_proxy_pass_are_queued_as_before(
    env: dict[str, Any], case: str
) -> None:
    if case == "proxies off":
        env["library"].generate_proxies = False
        asset = await _video(env)
    elif case == "braw":
        asset = await _video(env, "A001.braw")
    else:
        asset = await _video(env, "memo.wav")
        asset.media_type = "audio"
    await env["db"].commit()

    await task_module._extract(env["db"], asset, env["library"], Path("unused"))
    queued = _queued(env)
    assert queued["transcribe_asset"] == 1
    assert queued["sample_frames"] == (0 if case == "audio" else 1)
    for _args, kwargs in env["sent"]["generate_proxy"]:
        assert kwargs == {}, "only a single-read file is chained"


async def test_frames_and_words_follow_the_proxy(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[bool] = []

    async def made(*_args: Any, speech: bool = False) -> None:
        asked.append(speech)

    monkeypatch.setattr(deriv, "generate_video_proxy", made)
    asset = await _video(env)

    await task_module._proxy(env["db"], asset, env["library"], Path("unused"), chain=True)
    assert asked == [True]
    assert _queued(env)["transcribe_asset"] == 1 and _queued(env)["sample_frames"] == 1


@pytest.mark.parametrize("requested", [False, True])
async def test_a_proxy_remade_later_does_not_transcribe_the_file_again(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, requested: bool
) -> None:
    """The sweeps, Reprocess and the shot backfill all make proxies. None of
    them is the ingest of a new file: no speech track, nothing re-queued."""
    asked: list[bool] = []

    async def made(*_args: Any, speech: bool = False) -> None:
        asked.append(speech)

    monkeypatch.setattr(deriv, "generate_video_proxy", made)
    asset = await _video(env)

    await task_module._proxy(env["db"], asset, env["library"], Path("unused"), requested=requested)
    assert asked == [False]
    assert _queued(env)["transcribe_asset"] == 0 and _queued(env)["sample_frames"] == 0


async def test_a_proxy_that_failed_to_start_is_retried_before_anything_follows(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task retries on an error. Queuing on every attempt would
    transcribe the file once per attempt."""

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("share dropped")

    monkeypatch.setattr(deriv, "generate_video_proxy", broken)
    asset = await _video(env)

    with pytest.raises(OSError):
        await task_module._proxy(env["db"], asset, env["library"], Path("unused"), chain=True)
    assert _queued(env)["transcribe_asset"] == 0 and _queued(env)["sample_frames"] == 0


@pytest.mark.parametrize("case", ["no room", "switched off"])
async def test_ingest_goes_on_when_no_proxy_will_be_made(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """No room for proxies ends the task quietly, and proxies can be switched
    off while a file waits. Neither may leave it without frames or words."""

    async def full(*_args: Any, **_kwargs: Any) -> None:
        raise deriv.OutOfSpace("proxy store is full")

    monkeypatch.setattr(deriv, "generate_video_proxy", full)
    asset = await _video(env)
    run = task_module._proxy(env["db"], asset, env["library"], Path("unused"), chain=True)
    if case == "no room":
        with pytest.raises(deriv.OutOfSpace):
            await run
    else:
        env["library"].generate_proxies = False
        await run
    assert _queued(env)["transcribe_asset"] == 1 and _queued(env)["sample_frames"] == 1


# --- the speech track ---------------------------------------------------------


def _transcode(written: bytes | None, calls: list[tuple[Path | None, int]]) -> Any:
    def transcode(
        _src: Path, dst: Path, _height: int, speech: Path | None = None, streams: int = 0
    ) -> str:
        calls.append((speech, streams))
        dst.write_bytes(b"proxy")
        if speech is not None and written is not None:
            speech.write_bytes(written)
        return "libx264"

    return transcode


async def test_the_proxy_pass_leaves_the_speech_track_for_transcription(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[Path | None, int]] = []
    monkeypatch.setattr(ffmpeg, "audio_stream_count", lambda _src: 2)
    monkeypatch.setattr(ffmpeg, "transcode_proxy", _transcode(b"RIFFwave", calls))
    asset = await _video(env)

    await deriv.generate_video_proxy(
        env["db"], env["data"], asset, env["library"], Path("clip.mp4"), speech=True
    )
    ready = deriv.speech_path(env["data"], asset.id)
    assert ready.read_bytes() == b"RIFFwave"
    assert [p.name for p in ready.parent.iterdir()] == [ready.name], "no part file is left"
    assert calls[0][0] is not None and calls[0][0].name.endswith(".part")
    assert calls[0][1] == 2


@pytest.mark.parametrize("case", ["not asked", "transcripts off", "silent", "no streams"])
async def test_no_speech_track_is_written_when_nothing_will_read_it(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    calls: list[tuple[Path | None, int]] = []
    monkeypatch.setattr(ffmpeg, "audio_stream_count", lambda _src: 0 if case == "no streams" else 1)
    monkeypatch.setattr(ffmpeg, "transcode_proxy", _transcode(b"RIFFwave", calls))
    if case == "transcripts off":
        env["library"].transcribe_enabled = False
    asset = await _video(env, audio_codec=None if case == "silent" else "aac")

    await deriv.generate_video_proxy(
        env["db"], env["data"], asset, env["library"], Path("clip.mp4"), speech=case != "not asked"
    )
    assert calls[0][0] is None
    assert not deriv.speech_path(env["data"], asset.id).exists()


@pytest.mark.parametrize("case", ["ffmpeg failed", "stopped", "empty"])
async def test_half_a_speech_track_is_never_left_behind(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    def transcode(
        _src: Path, _dst: Path, _height: int, speech: Path | None = None, streams: int = 0
    ) -> str:
        assert speech is not None
        speech.write_bytes(b"" if case == "empty" else b"RIFFha")
        if case == "ffmpeg failed":
            raise ffmpeg.FfmpegError("moov atom not found")
        if case == "stopped":
            raise TimeoutError("ran out of time")
        _dst.write_bytes(b"proxy")
        return "libx264"

    monkeypatch.setattr(ffmpeg, "audio_stream_count", lambda _src: 1)
    monkeypatch.setattr(ffmpeg, "transcode_proxy", transcode)
    asset = await _video(env)

    run = deriv.generate_video_proxy(
        env["db"], env["data"], asset, env["library"], Path("clip.mp4"), speech=True
    )
    if case == "stopped":
        with pytest.raises(TimeoutError):
            await run
    else:
        await run
    folder = deriv.speech_path(env["data"], asset.id).parent
    assert list(folder.iterdir()) == []


def test_speech_tracks_nobody_came_for_are_cleared_after_a_week(tmp_path: Path) -> None:
    import os
    import time

    old, new, other = tmp_path / "old.wav", tmp_path / "new.wav", tmp_path / "notes.txt"
    for path in (old, new, other):
        path.write_bytes(b"x")
    long_ago = time.time() - 8 * 24 * 3600
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))

    assert deriv.drop_stale_speech(tmp_path) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["new.wav", "notes.txt"]
    assert deriv.drop_stale_speech(tmp_path / "missing") == 0


# --- transcription reads it ---------------------------------------------------


async def test_transcription_listens_to_the_local_track_and_removes_it(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    listener = Listener()
    monkeypatch.setattr(ai_transcription, "_provider", listener)

    def never(_src: Path) -> int:
        raise AssertionError("the original on the share was opened")

    monkeypatch.setattr(ffmpeg, "audio_stream_count", never)
    asset = await _video(env)
    ready = deriv.speech_path(env["data"], asset.id)
    ready.parent.mkdir(parents=True)
    ready.write_bytes(b"RIFFwave")

    result = await task_module._transcribe_audio(asset, Path("/share/MVI_5249.MP4"), "Mallick")
    assert result.segments[0].text == "Hello."
    assert listener.heard == [ready]
    assert not ready.exists()


async def test_a_bad_local_track_falls_back_to_the_original(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    listener = Listener(fail_on=".wav")
    monkeypatch.setattr(ai_transcription, "_provider", listener)
    monkeypatch.setattr(ffmpeg, "audio_stream_count", lambda _src: 1)
    asset = await _video(env)
    ready = deriv.speech_path(env["data"], asset.id)
    ready.parent.mkdir(parents=True)
    ready.write_bytes(b"not a wave file")
    original = Path("/share/MVI_5249.MP4")

    result = await task_module._transcribe_audio(asset, original)
    assert result.segments[0].text == "Hello."
    assert listener.heard == [ready, original]
    assert not ready.exists(), "a bad file is not met again on the retry"


async def test_without_a_local_track_the_original_is_read_as_before(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    listener = Listener()
    monkeypatch.setattr(ai_transcription, "_provider", listener)
    monkeypatch.setattr(ffmpeg, "audio_stream_count", lambda _src: 1)
    asset = await _video(env)
    original = Path("/share/MVI_5249.MP4")

    await task_module._transcribe_audio(asset, original)
    assert listener.heard == [original]


# --- the command itself -------------------------------------------------------


def test_one_output_keeps_the_command_proxies_were_always_made_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ffmpeg, "nvenc_available", lambda: False)
    monkeypatch.setattr(ffmpeg, "videotoolbox_available", lambda: False)
    argv, codec = ffmpeg.proxy_args(tmp_path / "a.mov", tmp_path / "a.mp4")
    assert codec == "libx264"
    assert "-map" not in argv and "-filter_complex" not in argv
    assert argv[-1] == str(tmp_path / "a.mp4")
    # Asked for a speech track, but the file has no sound: still one output.
    assert (
        ffmpeg.proxy_args(tmp_path / "a.mov", tmp_path / "a.mp4", 1080, tmp_path / "a.wav", 0)[0]
        == argv
    )


def test_the_thread_cap_reaches_the_proxy_encoder_with_two_outputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`-threads` belongs to the file that follows it. With the speech track
    last on the line the cap landed on a WAV, and x264 took every core."""
    monkeypatch.setattr(ffmpeg, "nvenc_available", lambda: False)
    monkeypatch.setattr(ffmpeg, "videotoolbox_available", lambda: False)
    monkeypatch.setenv("FRAMEFOUND_FFMPEG_THREADS", "2")
    get_settings.cache_clear()
    try:
        proxy, speech = tmp_path / "a.mp4", tmp_path / "a.wav"
        argv, _codec = ffmpeg.proxy_args(tmp_path / "a.mov", proxy, 1080, speech, 2)
        capped = ffmpeg._with_thread_cap(argv)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert capped[-3:] == ["-threads", "2", str(proxy)]
    encoder, wav = capped.index("libx264"), capped.index(str(speech))
    assert wav < encoder < len(capped) - 3, "the proxy's own options sit between the two files"
    assert capped[1:3] == ["-threads", "2"]


def test_the_media_engine_makes_proxies_at_constant_quality(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ffmpeg, "nvenc_available", lambda: False)
    monkeypatch.setattr(ffmpeg, "videotoolbox_available", lambda: True)
    argv, codec = ffmpeg.proxy_args(tmp_path / "a.mov", tmp_path / "a.mp4")
    assert codec == "h264_videotoolbox"
    at = argv.index("h264_videotoolbox")
    assert argv[at + 1 : at + 3] == ["-q:v", "60"]
    assert "-b:v" not in argv

    monkeypatch.setenv("FRAMEFOUND_PROXY_VIDEOTOOLBOX_QUALITY", "0")
    get_settings.cache_clear()
    try:
        assert ffmpeg.proxy_args(tmp_path / "a.mov", tmp_path / "a.mp4")[1] == "libx264"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg"
)
@pytest.mark.parametrize("streams", [1, 2])
def test_one_run_writes_the_proxy_and_the_same_speech_track_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, streams: int
) -> None:
    """Against real ffmpeg: the track written beside the proxy is, sample for
    sample, the one the separate extraction made."""
    monkeypatch.setattr(ffmpeg, "nvenc_available", lambda: False)
    monkeypatch.setattr(ffmpeg, "videotoolbox_available", lambda: False)
    source = tmp_path / "clip.mov"
    make = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=1:s=320x180:r=25"]
    for tone in (440, 880)[:streams]:
        make += ["-f", "lavfi", "-i", f"sine=f={tone}:d=1"]
    make += ["-map", "0"]
    for index in range(streams):
        make += ["-map", str(index + 1)]
    subprocess.run([*make, "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)  # noqa: S603
    assert ffmpeg.audio_stream_count(source) == streams

    proxy, beside, alone = tmp_path / "p.mp4", tmp_path / "beside.wav", tmp_path / "alone.wav"
    ffmpeg.transcode_proxy(source, proxy, 180, beside, streams)
    ffmpeg.extract_speech_audio(source, alone, streams)

    def samples(path: Path) -> tuple[int, int, bytes]:
        with wave.open(str(path)) as sound:
            return sound.getframerate(), sound.getnchannels(), sound.readframes(sound.getnframes())

    assert proxy.stat().st_size > 0
    rate, channels, data = samples(beside)
    assert (rate, channels) == (16000, 1) and len(data) > 0
    assert samples(alone) == (rate, channels, data)


# --- the scanner's repair sweeps ---------------------------------------------


async def _swept(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """What the scanner's two repair sweeps queue, with every queue idle."""
    import sys
    import types

    from framefound.scanner import __main__ as scanner

    queued: dict[str, list[str]] = {}
    stages = types.ModuleType("framefound.processing.tasks")
    for name in (
        "transcribe_asset",
        "generate_derivatives",
        "sample_frames",
        "embed_frames",
        "analyze_motion",
    ):
        setattr(stages, name, types.SimpleNamespace(delay=queued.setdefault(name, []).append))

    async def idle(_name: str) -> bool:
        return False

    async def reachable(_db: Any) -> list[Any]:
        return [env["library"].id]

    with monkeypatch.context() as during:
        during.setitem(sys.modules, "framefound.processing.tasks", stages)
        during.setattr(scanner, "_queue_busy", idle)
        during.setattr(scanner, "_reachable_library_ids", reachable)
        await scanner._requeue_missing_transcripts(env["db"])
        await scanner._requeue_missing_visuals(env["db"])
    return queued


async def _ingested(env: dict[str, Any], hours_ago: float = 3.0) -> Asset:
    """A video whose metadata was read `hours_ago`: ready, with a thumbnail,
    and neither frames nor a transcript yet."""
    from datetime import timedelta

    from framefound.db.models import Derivative, Job

    then = datetime.now(UTC) - timedelta(hours=hours_ago)
    asset = await _video(env, processing_status="ready", first_indexed_at=then, video_codec="h264")
    env["db"].add_all(
        [
            Derivative(
                asset_id=asset.id,
                kind="thumbnail",
                relative_path=f"t/{asset.id}.webp",
                media_format="webp",
                status="ready",
            ),
            Job(
                task_name="extract_metadata",
                asset_id=asset.id,
                status="succeeded",
                started_at=then,
            ),
        ]
    )
    await env["db"].commit()
    return asset


async def _proxy_ran(env: dict[str, Any], asset: Asset, status: str, times: int = 1) -> None:
    from datetime import timedelta

    from framefound.db.models import Job

    for _ in range(times):
        env["db"].add(
            Job(
                task_name="generate_proxy",
                asset_id=asset.id,
                status=status,
                started_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
    await env["db"].commit()


async def test_the_sweeps_leave_a_video_alone_while_its_proxy_is_still_to_come(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ready, no frames, no transcript: what the sweeps look for, and what
    every new video is until its proxy ends. Queued from the sweep it was
    read from the share again, and transcribed a second time when the proxy
    finished. A proxy in a long queue, running, or on its first retries is
    waited for."""
    asset = await _ingested(env)
    assert not any((await _swept(env, monkeypatch)).values())

    await _proxy_ran(env, asset, "running")
    await _proxy_ran(env, asset, "failed", times=2)
    assert not any((await _swept(env, monkeypatch)).values())


@pytest.mark.parametrize("case", ["proxy done", "proxy gave up", "long ago", "no proxies", "braw"])
async def test_the_sweeps_still_catch_a_video_nothing_is_coming_for(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The hold is only for a chain that can still arrive. A proxy that
    finished (and whose enqueue was lost), one that failed every try, a
    file read half a day ago, and files that get no proxy are swept as
    they always were."""
    asset = await _ingested(env, hours_ago=13.0 if case == "long ago" else 3.0)
    if case == "proxy done":
        await _proxy_ran(env, asset, "succeeded")
    elif case == "proxy gave up":
        await _proxy_ran(env, asset, "failed", times=3)
    elif case == "no proxies":
        env["library"].generate_proxies = False
    elif case == "braw":
        asset.extension = "braw"
    await env["db"].commit()

    queued = await _swept(env, monkeypatch)
    assert queued["transcribe_asset"] == [str(asset.id)]
    assert queued["sample_frames"] == [str(asset.id)]
