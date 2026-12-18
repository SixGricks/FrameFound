"""A cut you can watch: render a rough cut to one MP4, on this machine.

A rough cut is an XML file for Premiere. Until it is opened there nobody
can see it, and a client cannot see it at all. This lays the cut's pieces
end to end from the proxies FrameFound already made and writes one small
MP4: a preview to watch or send, not a finished export. Proxy quality,
straight cuts, 1280 by 720.

**Each piece is encoded by itself and the pieces are stitched without
re-encoding** (the concat demuxer, `-c copy`), for the reason
media/render.py gives for slideshows: one filter graph over every input
buffers them all, and memory then grows with the length of the cut. A
piece is one input and one encoder; the stitch decodes nothing. So every
piece is written to the same shape: the same size, frame rate, pixel
format, and a 48 kHz stereo sound track, silent where the piece has no
sound or is played at another speed.

**Captions and name lines** are burned into each piece as it is encoded,
when asked for: the transcript's lines that fall inside the piece, and
the speaker's name for the first seconds of a piece whose lines somebody
named (media/who_spoke.py). Both need an ffmpeg built with libass; a
build without it says so and the render is refused rather than made
without them.

The originals are not read and nothing in the catalogue changes. The
render is kept in the data folder, one per cut version, and is replaced
when asked for again.
"""

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Cut, CutPiece, Person, Transcript, TranscriptSegment
from framefound.media import who_spoke
from framefound.media.render import concat_list
from framefound.processing import ffmpeg
from framefound.processing import shots as shot_paths
from framefound.processing.derivatives import derivative_relpath
from framefound.storage import stores

log = structlog.get_logger()

WIDTH, HEIGHT, FPS = 1280, 720, 30
# A preview, not a programme.
MAX_PIECES = 150
MAX_SECONDS = 15 * 60
# One piece: a proxy seek and a short encode.
PIECE_TIMEOUT_S = 600
# A render nobody has heard from for this long is called stopped.
STALE = timedelta(minutes=45)
# A name line stays up this long, or for the piece if that is shorter.
NAME_SECONDS = 3.5

NONE, QUEUED, WORKING, DONE, FAILED = "none", "queued", "working", "done", "failed"


class CannotRender(Exception):
    """The reason, in words for the operator."""


@dataclass(frozen=True)
class Caption:
    start_s: float  # in the piece's own time, after any speed change
    end_s: float
    text: str


@dataclass(frozen=True)
class Clip:
    src: Path
    in_s: float
    out_s: float
    speed: float = 1.0
    gain_db: float | None = None
    is_still: bool = False
    captions: tuple[Caption, ...] = ()
    name: str | None = None

    @property
    def length_s(self) -> float:
        """How long the piece runs in the cut."""
        return max((self.out_s - self.in_s) / (self.speed or 1.0), 0.0)


@dataclass
class Status:
    state: str = NONE
    message: str = ""
    captions: bool = False
    names: bool = False
    pieces: int = 0
    pieces_done: int = 0
    duration_s: float = 0.0
    bytes: int = 0
    asked_at: str | None = None
    finished_at: str | None = None
    # Clips left out because they are no longer in the catalogue.
    left_out: list[str] = field(default_factory=list)


# ----------------------------------------------------------------- the files


def folder(data_dir: Path) -> Path:
    return data_dir / "renders" / "cuts"


def video_path(data_dir: Path, cut_id: uuid.UUID) -> Path:
    return folder(data_dir) / f"{cut_id}.mp4"


def _status_path(data_dir: Path, cut_id: uuid.UUID) -> Path:
    return folder(data_dir) / f"{cut_id}.json"


def write_status(data_dir: Path, cut_id: uuid.UUID, status: Status) -> None:
    folder(data_dir).mkdir(parents=True, exist_ok=True)
    path = _status_path(data_dir, cut_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(status)), encoding="utf-8")
    os.replace(tmp, path)


def read_status(data_dir: Path, cut_id: uuid.UUID, now: datetime | None = None) -> Status:
    path = _status_path(data_dir, cut_id)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        status = Status(**{k: v for k, v in raw.items() if k in Status.__dataclass_fields__})
    except (OSError, ValueError, TypeError):
        return Status()
    if status.state == DONE and not video_path(data_dir, cut_id).is_file():
        return Status()
    if status.state in (QUEUED, WORKING) and status.asked_at:
        try:
            asked = datetime.fromisoformat(status.asked_at)
        except ValueError:
            asked = None
        if asked is not None and (now or datetime.now(UTC)) - asked > STALE:
            status.state = FAILED
            status.message = (
                "Nothing has been heard from this render for 45 minutes. It was not "
                "picked up, or the worker stopped. Ask for it again."
            )
    return status


def forget(data_dir: Path, cut_id: uuid.UUID) -> None:
    """A cut was deleted: its preview goes with it."""
    for path in (video_path(data_dir, cut_id), _status_path(data_dir, cut_id)):
        path.unlink(missing_ok=True)


# ------------------------------------------------------------------ captions


def _ass_time(seconds: float) -> str:
    cs = max(round(seconds * 100), 0)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(text: str) -> str:
    # Braces open an override block and a backslash starts a tag: neither
    # may come from a transcript or a name.
    cleaned = text.replace("\\", "/").replace("{", "(").replace("}", ")")
    return " ".join(cleaned.split())


def ass_for(clip: Clip) -> str:
    """The piece's captions and name line as an ASS subtitle file."""
    head = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {WIDTH}\nPlayResY: {HEIGHT}\n"
        "WrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Caption,Arial,40,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,2.5,0.5,2,80,80,48,1\n"
        "Style: Name,Arial,34,&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,"
        "1,0,0,0,100,100,0,0,3,6,0,1,64,64,150,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events: list[str] = []
    if clip.name:
        end = min(NAME_SECONDS, clip.length_s)
        events.append(
            f"Dialogue: 1,{_ass_time(0)},{_ass_time(end)},Name,,0,0,0,,{_ass_text(clip.name)}"
        )
    for caption in clip.captions:
        events.append(
            f"Dialogue: 0,{_ass_time(caption.start_s)},{_ass_time(caption.end_s)},"
            f"Caption,,0,0,0,,{_ass_text(caption.text)}"
        )
    return head + "\n".join(events) + "\n"


def captions_in(
    lines: list[tuple[float, float, str]], in_s: float, out_s: float, speed: float
) -> tuple[Caption, ...]:
    """The transcript lines (start, end, text, in clip seconds) that fall
    inside a piece, in the piece's own time. A line cut by the piece's edge
    is shown for the part that is in it, if that is long enough to read."""
    found: list[Caption] = []
    rate = speed or 1.0
    for start_s, end_s, text in lines:
        start, end = max(start_s, in_s), min(end_s, out_s)
        if end - start < 0.4 or not text.strip():
            continue
        if (end - start) < (end_s - start_s) * 0.5:
            continue  # less than half of the line is in the piece
        found.append(Caption((start - in_s) / rate, (end - in_s) / rate, text.strip()))
    return tuple(found)


def can_burn_text() -> bool:
    """Was this ffmpeg built with libass?"""
    if shutil.which("ffmpeg") is None:
        return False
    argv = ["ffmpeg", "-hide_banner", "-filters"]
    try:
        listed = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=20, check=False
        ).stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(line.split()[1:2] == ["ass"] for line in listed.splitlines())


# ---------------------------------------------------------------- one piece


def _filter_path(path: Path) -> str:
    """A path as a filter argument: the graph's own separators escaped."""
    text = str(path).replace("\\", "/")
    for mark in ("\\", ":", "'", ",", "[", "]", ";"):
        text = text.replace(mark, "\\" + mark)
    return text


def piece_argv(clip: Clip, out: Path, with_sound: bool, ass: Path | None = None) -> list[str]:
    """ffmpeg's arguments for one piece. `with_sound`: the source has a
    sound track worth keeping; otherwise the piece is given silence."""
    length = clip.length_s
    keep_sound = with_sound and not clip.is_still and abs(clip.speed - 1.0) < 0.01
    argv = ["ffmpeg", "-y", "-v", "error"]
    if clip.is_still:
        argv += ["-loop", "1", "-t", f"{length:.3f}", "-i", str(clip.src)]
    else:
        argv += [
            "-ss",
            f"{clip.in_s:.3f}",
            "-t",
            f"{clip.out_s - clip.in_s:.3f}",
            "-i",
            str(clip.src),
        ]
    if not keep_sound:
        argv += ["-f", "lavfi", "-t", f"{length:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]

    video = [
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease",
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2",
        "setsar=1",
    ]
    if not clip.is_still and abs(clip.speed - 1.0) >= 0.01:
        video.append(f"setpts=PTS/{clip.speed:.4f}")
    video.append(f"fps={FPS}")
    if ass is not None:
        video.append(f"ass={_filter_path(ass)}")
    video.append("format=yuv420p")
    argv += ["-vf", ",".join(video)]

    if keep_sound:
        sound = ["aresample=48000"]
        if clip.gain_db is not None and abs(clip.gain_db) >= 0.05:
            sound.append(f"volume={clip.gain_db:.2f}dB")
        argv += ["-map", "0:v:0", "-map", "0:a:0", "-af", ",".join(sound)]
    else:
        argv += ["-map", "0:v:0", "-map", "1:a:0"]

    argv += [
        "-t",
        f"{length:.3f}",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-video_track_timescale",
        "30000",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(out),
    ]
    return argv


def stitch_argv(list_path: Path, out: Path) -> list[str]:
    return [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(out),
    ]


Runner = Callable[[list[str], int], None]


def render(
    clips: list[Clip],
    out: Path,
    *,
    run: Runner | None = None,
    sound_in: Callable[[Path], bool] | None = None,
    progress: Callable[[int], None] | None = None,
) -> None:
    """Encode every piece, stitch them, and put the file at `out`. Blocking.
    The file appears at `out` only when it is whole."""
    if not clips:
        raise CannotRender("There is nothing in this cut to render.")
    run = run or ffmpeg._run
    has_sound = sound_in or (lambda src: ffmpeg.audio_stream_count(src) > 0)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ffcut-") as scratch:
        work = Path(scratch)
        made: list[str] = []
        for number, clip in enumerate(clips):
            piece = work / f"p{number:04d}.mp4"
            ass: Path | None = None
            if clip.captions or clip.name:
                ass = work / f"p{number:04d}.ass"
                ass.write_text(ass_for(clip), encoding="utf-8")
            with_sound = False if clip.is_still else has_sound(clip.src)
            run(piece_argv(clip, piece, with_sound, ass), PIECE_TIMEOUT_S)
            made.append(str(piece))
            if progress is not None:
                progress(number + 1)
        playlist = work / "pieces.txt"
        playlist.write_text(concat_list(made), encoding="utf-8")
        whole = work / "whole.mp4"
        run(stitch_argv(playlist, whole), PIECE_TIMEOUT_S)
        tmp = out.with_suffix(".mp4.tmp")
        shutil.copyfile(whole, tmp)
        os.replace(tmp, out)


# -------------------------------------------------------------- the catalogue


@dataclass
class Plan:
    clips: list[Clip]
    duration_s: float
    left_out: list[str]


async def plan(
    db: AsyncSession, data_dir: Path, cut: Cut, *, captions: bool = False, names: bool = False
) -> Plan:
    """What rendering this cut would encode, or the reason it cannot be."""
    pieces = list(
        await db.scalars(
            select(CutPiece).where(CutPiece.cut_id == cut.id).order_by(CutPiece.position)
        )
    )
    if not pieces:
        raise CannotRender("There is nothing in this cut to render.")
    if len(pieces) > MAX_PIECES:
        raise CannotRender(
            f"This cut has {len(pieces)} pieces. A preview is made of {MAX_PIECES} at most."
        )
    ids = {piece.asset_id for piece in pieces if piece.asset_id is not None}
    assets = {asset.id: asset for asset in await db.scalars(select(Asset).where(Asset.id.in_(ids)))}

    lines: dict[uuid.UUID, list[tuple[float, float, str, uuid.UUID | None]]] = {}
    people: dict[uuid.UUID, str] = {}
    if captions or names:
        rows = await db.execute(
            select(Transcript.asset_id, TranscriptSegment)
            .join(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
            .where(Transcript.asset_id.in_(ids))
            .order_by(Transcript.asset_id, TranscriptSegment.start_ms)
        )
        for asset_id, row in rows:
            said_by = row.speaker_person_id if row.speaker_state == who_spoke.CONFIRMED else None
            lines.setdefault(asset_id, []).append(
                (row.start_ms / 1000, row.end_ms / 1000, row.text, said_by)
            )
        if names:
            found = await db.execute(select(Person.id, Person.name).where(Person.name != ""))
            people = {person_id: name for person_id, name in found}

    clips: list[Clip] = []
    left_out: list[str] = []
    no_copy: list[str] = []
    for piece in pieces:
        asset = assets.get(piece.asset_id) if piece.asset_id is not None else None
        if asset is None:
            left_out.append(piece.filename or "a clip")
            continue
        in_s, out_s = piece.in_ms / 1000, piece.out_ms / 1000
        if out_s <= in_s:
            continue
        still = asset.media_type == "image"
        if still:
            src = stores.derivative_path(data_dir, derivative_relpath(asset.id, "preview", "webp"))
        else:
            src = shot_paths.proxy_path(data_dir, asset.id)
        if not src.is_file():
            no_copy.append(asset.filename)
            continue
        speed = piece.speed if piece.speed and piece.speed > 0 else 1.0
        said = lines.get(asset.id, [])
        shown: tuple[Caption, ...] = ()
        name: str | None = None
        if captions and not still:
            shown = captions_in([(s, e, t) for s, e, t, _ in said], in_s, out_s, speed)
        if names and not still:
            inside = {
                who
                for s, e, _, who in said
                if who is not None and min(e, out_s) - max(s, in_s) > 0.4
            }
            # One named speaker in the piece, or no name line at all.
            if len(inside) == 1:
                name = people.get(next(iter(inside)))
        clips.append(Clip(src, in_s, out_s, speed, piece.gain_db, still, shown, name))

    if no_copy:
        listed = ", ".join(sorted(set(no_copy))[:6])
        more = len(set(no_copy)) - 6
        raise CannotRender(
            f"No playable copy has been made yet of: {listed}"
            + (f", and {more} more" if more > 0 else "")
            + ". A preview is made from those copies. The Processing page shows what is waiting."
        )
    if not clips:
        raise CannotRender("None of this cut's clips are in the catalogue any more.")
    duration = sum(clip.length_s for clip in clips)
    if duration > MAX_SECONDS:
        raise CannotRender(
            f"This cut runs {duration / 60:.0f} minutes. A preview is made of "
            f"{MAX_SECONDS // 60} minutes at most."
        )
    if (captions or names) and not can_burn_text():
        raise CannotRender(
            "The ffmpeg on this machine was built without libass, so it cannot draw "
            "captions or names. Ask for the preview without them."
        )
    return Plan(clips, round(duration, 2), left_out)


async def ask(
    db: AsyncSession,
    data_dir: Path,
    cut: Cut,
    *,
    captions: bool = False,
    names: bool = False,
    now: datetime | None = None,
) -> Status:
    """Check the cut can be rendered and note that it was asked for. The
    caller wakes the worker. A render already under way is left to finish."""
    current = read_status(data_dir, cut.id, now)
    if current.state in (QUEUED, WORKING):
        return current
    made = await plan(db, data_dir, cut, captions=captions, names=names)
    status = Status(
        state=QUEUED,
        captions=captions,
        names=names,
        pieces=len(made.clips),
        duration_s=made.duration_s,
        asked_at=(now or datetime.now(UTC)).isoformat(),
        left_out=made.left_out,
    )
    write_status(data_dir, cut.id, status)
    return status


async def run(db: AsyncSession, data_dir: Path, cut_id: uuid.UUID) -> Status:
    """The worker's part: render what was asked for, and say how it went."""
    import asyncio

    status = read_status(data_dir, cut_id)
    if status.state != QUEUED:
        return status
    cut = await db.get(Cut, cut_id)
    if cut is None:
        forget(data_dir, cut_id)
        return Status()
    try:
        made = await plan(db, data_dir, cut, captions=status.captions, names=status.names)
        status.state, status.pieces, status.duration_s = WORKING, len(made.clips), made.duration_s
        status.left_out = made.left_out
        write_status(data_dir, cut_id, status)

        def progress(done: int) -> None:
            status.pieces_done = done
            write_status(data_dir, cut_id, status)

        out = video_path(data_dir, cut_id)
        await asyncio.to_thread(render, made.clips, out, progress=progress)
        status.state, status.bytes = DONE, out.stat().st_size
        status.message = ""
    except CannotRender as err:
        status.state, status.message = FAILED, str(err)
    except ffmpeg.FfmpegError as err:
        status.state, status.message = FAILED, f"The render stopped: {err}"
    except Exception as err:
        log.warning("cut_render.failed", cut_id=str(cut_id), error=str(err), exc_info=True)
        status.state = FAILED
        status.message = "The render stopped on a fault nobody planned for. The log has it."
    status.finished_at = datetime.now(UTC).isoformat()
    write_status(data_dir, cut_id, status)
    return status


def wake(cut_id: uuid.UUID) -> None:
    """Send the worker the cut to render, from a thread of its own: a
    broker that is down must not hold a request (ai/face_recheck.py)."""
    import threading

    threading.Thread(target=_send, args=(cut_id,), name="cut-render-wake", daemon=True).start()


def _send(cut_id: uuid.UUID) -> None:
    try:
        from framefound.processing.tasks import render_cut_preview

        render_cut_preview.apply_async(kwargs={"cut_id": str(cut_id)})
    except Exception as err:
        log.warning("cut_render.unavailable", cut_id=str(cut_id), error=str(err))


def summary(status: Status) -> dict[str, Any]:
    return asdict(status)
