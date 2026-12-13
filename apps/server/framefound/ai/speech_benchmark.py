"""Speech-to-text engines compared on the operator's own clips.

The reference is a transcript somebody corrected by hand
(`transcripts.corrected_at`), or the corrections kept when such a
transcript was made again (`transcript_references`): up to three of the
newest such clips whose proxy is on this machine. Each engine this install can run listens to the
first ten minutes of each clip, exactly as ingest would give it the file
(the library's glossary as hints, then the glossary's corrections), and is
scored against the hand-corrected words for those ten minutes:

    word error rate = (substituted + left out + added) / words in the reference

beside how fast it was (seconds of sound per second of work) and the most
memory it held. Nothing is written to the catalogue.

Two things the figures cannot say for themselves, and the page says them:

- A transcript counts as corrected once any word of it was. The words nobody
  touched are still the words of the engine that first wrote it, so that
  engine starts ahead. The fair reference is one read through against the
  sound.
- Words are compared without case or punctuation, and nothing else is
  evened out: "10" and "ten" are different words.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
import unicodedata
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import speech_engine, speech_sample
from framefound.config import Settings
from framefound.db.models import (
    Asset,
    Library,
    LocalModel,
    Transcript,
    TranscriptReference,
    TranscriptSegment,
)
from framefound.local_models import availability, registry, schedule
from framefound.local_models.kinds import FasterWhisper, MlxWhisper, RuntimeKind
from framefound.local_models.settings_store import load_config
from framefound.media import glossary
from framefound.processing import ffmpeg, shots

KIND = "speech_compare"
SUBJECT = "speech to text on your corrected clips"
MOST_CLIPS = 3
# How much of each clip is listened to: long enough to mean something,
# short enough that the processor finishes three clips in an evening.
LISTEN_S = 600
# Fewer reference words than this is not a measurement.
FEWEST_WORDS = 30
# How many of an engine's commonest mistakes the result keeps.
MISSES_KEPT = 12
# How much of what an engine wrote on one clip the result keeps: ten minutes
# of fast speech is about 1,800 words.
HEARD_KEPT = 16000
# Newest corrected clips looked through for ones whose proxy is here.
_CANDIDATES = 30

NO_CLIPS = (
    "No clip with a hand-corrected transcript has a proxy on this machine. Correct a "
    "transcript on the clip's own page (Correct, beside the transcript), then compare."
)
PROCESSOR = "The processor (faster-whisper)"

_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


# --- scoring --------------------------------------------------------------------------


def words(text: str) -> list[str]:
    """`text` as the words that are compared: lower case, no punctuation,
    an apostrophe kept inside a word ("don't"), accents as written."""
    plain = unicodedata.normalize("NFKC", text).lower().replace("’", "'")
    return _WORD.findall(plain)


@dataclass(frozen=True)
class Score:
    """One engine against one reference."""

    words: int  # in the reference
    substituted: int
    left_out: int
    added: int
    # (reference word, what was written or "" when it was left out), commonest first.
    misses: tuple[tuple[str, str, int], ...] = ()

    @property
    def errors(self) -> int:
        return self.substituted + self.left_out + self.added

    @property
    def rate(self) -> float | None:
        """The word error rate, 0 to 1 and beyond (an engine that adds a
        great deal can exceed 1); None with no reference words."""
        return self.errors / self.words if self.words else None


def score(reference: str, heard: str) -> Score:
    """`heard` against `reference`, word by word (the least edits that turn
    one into the other)."""
    ref, hyp = words(reference), words(heard)
    rows, cols = len(ref) + 1, len(hyp) + 1
    # One byte a cell says which way the cheapest path came: 0 a match or a
    # substitution (diagonal), 1 a word left out (up), 2 a word added (left).
    came = [bytearray(cols) for _ in range(rows)]
    before = list(range(cols))
    for col in range(1, cols):
        came[0][col] = 2
    for row in range(1, rows):
        here = [row] + [0] * (cols - 1)
        came[row][0] = 1
        word = ref[row - 1]
        for col in range(1, cols):
            swap = before[col - 1] + (word != hyp[col - 1])
            drop = before[col] + 1
            add = here[col - 1] + 1
            best = min(swap, drop, add)
            here[col] = best
            came[row][col] = 0 if best == swap else 1 if best == drop else 2
        before = here
    substituted = left_out = added = 0
    missed: Counter[tuple[str, str]] = Counter()
    row, col = len(ref), len(hyp)
    while row or col:
        way = came[row][col]
        if way == 0:
            if ref[row - 1] != hyp[col - 1]:
                substituted += 1
                missed[(ref[row - 1], hyp[col - 1])] += 1
            row, col = row - 1, col - 1
        elif way == 1:
            left_out += 1
            missed[(ref[row - 1], "")] += 1
            row -= 1
        else:
            added += 1
            col -= 1
    commonest = sorted(missed.items(), key=lambda item: (-item[1], item[0]))[:MISSES_KEPT]
    return Score(
        words=len(ref),
        substituted=substituted,
        left_out=left_out,
        added=added,
        misses=tuple((wanted, written, count) for (wanted, written), count in commonest),
    )


def together(scores: Sequence[Score]) -> Score:
    """Several clips as one figure: every word counts once, so a long clip
    weighs more than a short one."""
    missed: Counter[tuple[str, str]] = Counter()
    for one in scores:
        for wanted, written, count in one.misses:
            missed[(wanted, written)] += count
    commonest = sorted(missed.items(), key=lambda item: (-item[1], item[0]))[:MISSES_KEPT]
    return Score(
        words=sum(one.words for one in scores),
        substituted=sum(one.substituted for one in scores),
        left_out=sum(one.left_out for one in scores),
        added=sum(one.added for one in scores),
        misses=tuple((wanted, written, count) for (wanted, written), count in commonest),
    )


# --- what is compared -----------------------------------------------------------------


@dataclass(frozen=True)
class Clip:
    asset_id: uuid.UUID
    filename: str
    proxy: Path
    reference: str
    seconds: float  # of sound listened to
    written_by: str  # the engine whose words the reference began as
    glossary: list[glossary.Entry] = field(default_factory=list)


@dataclass(frozen=True)
class Entrant:
    """An engine in the comparison, or one left out and why."""

    name: str
    choice: speech_engine.Choice | None
    left_out: str | None = None
    model_id: uuid.UUID | None = None


def _reference(lines: Sequence[tuple[int, int, str]], length_s: float) -> tuple[str, float]:
    """The corrected words of a clip's first `LISTEN_S` seconds, and how
    much of its sound they cover."""
    limit = LISTEN_S * 1000
    lines = [line for line in lines if line[0] < limit]
    listened = min(length_s, float(LISTEN_S))
    # A line still being said at the limit is not in the reference, so
    # its sound is not listened to either: the sound stops where the
    # first such line starts. Its words would otherwise count as added.
    over = [start for start, end, _text in lines if end > limit]
    if over:
        listened = min(listened, min(over) / 1000)
        lines = [line for line in lines if line[1] <= min(over)]
    return " ".join(text.strip() for _s, _e, text in lines if text.strip()), listened


async def clips(db: AsyncSession, settings: Settings) -> list[Clip]:
    """The newest clips whose words somebody corrected by hand and whose
    proxy is here, each with the corrected words of its first `LISTEN_S`
    seconds. The corrections are a transcript's own, or the ones kept when
    a corrected transcript was made again (`transcript_references`); a
    clip with both is read from its transcript, the newer of the two."""
    candidates: list[tuple[datetime, Asset, Library, str, list[tuple[int, int, str]]]] = []
    seen: set[uuid.UUID] = set()
    rows = (
        await db.execute(
            select(Transcript, Asset, Library)
            .join(Asset, Asset.id == Transcript.asset_id)
            .join(Library, Library.id == Asset.library_id)
            .where(Transcript.corrected_at.is_not(None))
            .order_by(Transcript.corrected_at.desc(), Transcript.id)
            .limit(_CANDIDATES)
        )
    ).all()
    for transcript, asset, library in rows:
        segments = (
            await db.scalars(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.transcript_id == transcript.id,
                    TranscriptSegment.start_ms < LISTEN_S * 1000,
                )
                .order_by(TranscriptSegment.start_ms, TranscriptSegment.id)
            )
        ).all()
        seen.add(asset.id)
        assert transcript.corrected_at is not None
        candidates.append(
            (
                transcript.corrected_at,
                asset,
                library,
                transcript.model_name,
                [(seg.start_ms, seg.end_ms, seg.text) for seg in segments],
            )
        )
    kept = (
        await db.execute(
            select(TranscriptReference, Asset, Library)
            .join(Asset, Asset.id == TranscriptReference.asset_id)
            .join(Library, Library.id == Asset.library_id)
            .order_by(TranscriptReference.corrected_at.desc(), TranscriptReference.id)
            .limit(_CANDIDATES)
        )
    ).all()
    for reference, asset, library in kept:
        if asset.id in seen:
            continue
        lines = [
            (int(line[0]), int(line[1]), str(line[2]))
            for line in reference.lines
            if isinstance(line, list) and len(line) == 3
        ]
        candidates.append((reference.corrected_at, asset, library, reference.written_by, lines))

    def newest_first(row: tuple[datetime, Asset, Library, str, Any]) -> tuple[float, str]:
        at = row[0] if row[0].tzinfo is not None else row[0].replace(tzinfo=UTC)
        return (-at.timestamp(), str(row[1].id))

    found: list[Clip] = []
    for _at, asset, library, written_by, lines in sorted(candidates, key=newest_first):
        if len(found) == MOST_CLIPS:
            break
        proxy = shots.proxy_path(settings.data_dir, asset.id)
        if not await asyncio.to_thread(proxy.is_file):
            continue
        length = float(asset.duration_s) if asset.duration_s else float(LISTEN_S)
        reference_text, listened = _reference(lines, length)
        if len(words(reference_text)) < FEWEST_WORDS:
            continue
        found.append(
            Clip(
                asset_id=asset.id,
                filename=asset.filename,
                proxy=proxy,
                reference=reference_text,
                seconds=listened,
                written_by=written_by,
                glossary=glossary.entries(library.glossary),
            )
        )
    return found


async def entrants(
    db: AsyncSession,
    settings: Settings,
    *,
    now: datetime,
    known: Mapping[str, RuntimeKind] | None = None,
    system: str | None = None,
    machine: str | None = None,
) -> list[Entrant]:
    """Every engine this install can run now: the processor as it is set
    (or, in a container, whatever the install runs), then each other
    installed speech model, on the processor or the graphics chip as its
    kind has it. One that cannot run now is listed with the reason, not
    dropped."""
    if availability(settings).mode != "ready":
        choice = await speech_engine.decide(db, settings, now=now)
        return [Entrant(speech_engine.written_by(choice, settings), choice)]
    config = await load_config(db)
    own, _problem = await speech_engine.processor_model(
        db, config, settings, known=known, system=system, machine=machine
    )
    processor = speech_engine.Choice("processor", speech_engine.ASKED_PROCESSOR, processor=own)
    found = [
        Entrant(
            speech_engine.written_by(processor, settings),
            processor,
            model_id=None if own is None else own.id,
        )
    ]
    models: Sequence[LocalModel] = (
        await db.scalars(
            select(LocalModel)
            .where(
                LocalModel.runtime.in_((MlxWhisper.name, FasterWhisper.name)),
                LocalModel.state == registry.INSTALLED,
            )
            .order_by(LocalModel.runtime.desc(), LocalModel.repo_id, LocalModel.revision)
        )
    ).all()
    for model in models:
        if model.runtime == FasterWhisper.name:
            if own is not None and model.id == own.id:
                continue  # already first in the list, as the processor's own
            other, why = await speech_engine.processor_model(
                db,
                replace(config, speech_processor_model_id=str(model.id)),
                settings,
                known=known,
                system=system,
                machine=machine,
            )
            if other is None:
                # Only the reason: "until then the processor uses…" is about
                # ingest, not about a comparison.
                reason = (why or speech_engine.MODEL_GONE).split(" Until then ")[0]
                found.append(Entrant(model.repo_id, None, reason, model.id))
            else:
                found.append(
                    Entrant(
                        other.name,
                        speech_engine.Choice(
                            "processor", f"{other.name} on the processor.", processor=other
                        ),
                        model_id=model.id,
                    )
                )
            continue
        ready, problem = await speech_engine.chosen_model(
            db,
            replace(config, speech_model_id=str(model.id)),
            settings,
            known=known,
            system=system,
            machine=machine,
        )
        if ready is None:
            found.append(
                Entrant(model.repo_id, None, problem or speech_engine.MODEL_GONE, model.id)
            )
            continue
        fits = schedule.decide(ready.memory_gb, now, config.budgets(), paused=config.paused)
        if not fits.run:
            found.append(Entrant(ready.name, None, fits.message, model.id))
            continue
        found.append(
            Entrant(
                ready.name,
                speech_engine.Choice("mlx", f"{ready.name} on the Apple graphics chip.", ready),
                model_id=model.id,
            )
        )
    return found


async def no_longer(db: AsyncSession, entrant: Entrant, *, now: datetime) -> str | None:
    """Why an engine admitted when the comparison began may not start
    another listen now, or None. Only a model on the graphics chip is held
    by the budget and by a pause; the processor is held by neither."""
    choice = entrant.choice
    if choice is None or choice.engine != "mlx" or choice.model is None:
        return None
    config = await load_config(db)
    fits = schedule.decide(choice.model.memory_gb, now, config.budgets(), paused=config.paused)
    return None if fits.run else fits.message


# --- the run --------------------------------------------------------------------------


def _hear(
    entrant: Entrant, clip: Clip, wav: Path, settings: Settings, scratch: Path
) -> dict[str, Any]:
    """One engine on one clip, as ingest would give it the file. Blocking."""
    assert entrant.choice is not None
    measured = speech_sample.listen_to(
        entrant.choice, settings, wav, scratch, glossary.hints(clip.glossary)
    )
    text, _changes = glossary.fix(str(measured["text"]), clip.glossary)
    found = score(clip.reference, text)
    # Start to finish for every engine, so the speeds are of the same thing:
    # a model loaded for this clip is part of what the clip cost.
    seconds = float(measured["wall_seconds"] or 0.0)
    return {
        "asset_id": str(clip.asset_id),
        "filename": clip.filename,
        "words": found.words,
        "substituted": found.substituted,
        "left_out": found.left_out,
        "added": found.added,
        "rate": found.rate,
        "seconds": seconds,
        "audio_seconds": clip.seconds,
        "load_seconds": measured["load_seconds"],
        "memory_gb": measured["memory_gb"],
        "memory_source": measured["memory_source"],
        # What it wrote, glossary applied as ingest applies it: how a name
        # was heard is read here, not guessed from the counts.
        "heard": text[:HEARD_KEPT],
        "_score": found,
    }


def _cut(clip: Clip, wav: Path) -> None:
    try:
        ffmpeg.speech_sample(clip.proxy, wav, clip.seconds)
    except ffmpeg.FfmpegError as err:
        raise speech_sample.SampleFailed(
            f"The sound of {clip.filename} could not be read: {err}"
        ) from None


def summary(name: str, heard: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """An engine's row: its clips, and all of them as one figure."""
    scores = [one.pop("_score") for one in heard]
    total = together(scores)
    seconds = sum(float(one["seconds"]) for one in heard)
    audio = sum(float(one["audio_seconds"]) for one in heard)
    loads = [float(one["load_seconds"]) for one in heard if one["load_seconds"] is not None]
    memories = [float(one["memory_gb"]) for one in heard if one["memory_gb"] is not None]
    sources = {str(one["memory_source"]) for one in heard if one["memory_source"]}
    return {
        "name": name,
        "left_out": None,
        "words": total.words,
        "errors": total.errors,
        "rate": total.rate,
        "seconds": seconds,
        "audio_seconds": audio,
        # Seconds of sound for each second of work: 12 is twelve times real time.
        "speed": audio / seconds if seconds > 0 else None,
        # How much of `seconds` was loading the model, where the engine says.
        "load_seconds": sum(loads) if loads else None,
        "memory_gb": max(memories) if memories else None,
        "memory_source": sources.pop() if len(sources) == 1 else None,
        "misses": [
            {"wanted": wanted, "written": written, "count": count}
            for wanted, written, count in total.misses
        ],
        "clips": list(heard),
    }


async def run(
    found: Sequence[Clip],
    who: Sequence[Entrant],
    settings: Settings,
    *,
    said: Any = None,
    stopped: Any = None,
) -> dict[str, Any]:
    """Every engine on every clip, one at a time; the job's result.

    `stopped(entrant)` is asked before each listen and gives the reason the
    engine may no longer run (the overnight window ended, local AI was
    paused), or None. Such an engine is left out with that reason.

    `said(done, total, message)` is told before each listen. An engine that
    fails on a clip is recorded as left out with what it said, and the
    others go on: one model that will not load is a finding, not the end."""
    if not found:
        raise speech_sample.SampleFailed(NO_CLIPS)
    scratch = settings.data_dir / "tmp"
    await asyncio.to_thread(scratch.mkdir, parents=True, exist_ok=True)
    running = [one for one in who if one.choice is not None]
    total = len(running) * len(found)
    rows: dict[str, list[dict[str, Any]]] = {one.name: [] for one in running}
    failed: dict[str, str] = {}
    done = 0
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        for index, clip in enumerate(found):
            wav = Path(work) / f"clip-{index}.wav"
            await asyncio.to_thread(_cut, clip, wav)
            for entrant in running:
                if said is not None:
                    await said(done, total, f"{entrant.name} on {clip.filename}")
                done += 1
                if entrant.name in failed:
                    continue
                why = None if stopped is None else await stopped(entrant)
                if why is not None:
                    failed[entrant.name] = why
                    continue
                try:
                    rows[entrant.name].append(
                        await asyncio.to_thread(_hear, entrant, clip, wav, settings, scratch)
                    )
                except speech_sample.SampleFailed as err:
                    failed[entrant.name] = str(err)
            await asyncio.to_thread(wav.unlink, missing_ok=True)
    engines: list[dict[str, Any]] = []
    for one in who:
        why = one.left_out or failed.get(one.name)
        if why is not None:
            engines.append({"name": one.name, "left_out": why, "clips": []})
        else:
            engines.append(summary(one.name, rows[one.name]))
    return {
        "kind": "speech_compare",
        "listen_seconds": LISTEN_S,
        "clips": [
            {
                "asset_id": str(clip.asset_id),
                "filename": clip.filename,
                "words": len(words(clip.reference)),
                "audio_seconds": clip.seconds,
                "written_by": clip.written_by,
                "reference": clip.reference[:HEARD_KEPT],
            }
            for clip in found
        ],
        "engines": engines,
    }


def without_words(result: Mapping[str, Any]) -> dict[str, Any]:
    """A comparison's result without the words (the reference and what each
    engine wrote): the figures alone, for a page that is read every few
    seconds."""

    def bare(rows: Any) -> list[dict[str, Any]]:
        return [
            {key: value for key, value in row.items() if key not in ("heard", "reference")}
            for row in rows or []
            if isinstance(row, Mapping)
        ]

    engines = [
        {**engine, "clips": bare(engine.get("clips"))}
        for engine in result.get("engines") or []
        if isinstance(engine, Mapping)
    ]
    return {**result, "clips": bare(result.get("clips")), "engines": engines}


def words_heard(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For each clip of a finished comparison: the corrected words, and what
    each engine wrote. A result from before the words were kept gives none."""
    out: list[dict[str, Any]] = []
    for clip in result.get("clips") or []:
        if not isinstance(clip, Mapping):
            continue
        heard = []
        for engine in result.get("engines") or []:
            if not isinstance(engine, Mapping):
                continue
            for row in engine.get("clips") or []:
                if (
                    isinstance(row, Mapping)
                    and row.get("asset_id") == clip.get("asset_id")
                    and isinstance(row.get("heard"), str)
                ):
                    heard.append({"name": str(engine.get("name") or ""), "heard": row["heard"]})
        if heard:
            out.append(
                {
                    "asset_id": clip.get("asset_id"),
                    "filename": clip.get("filename"),
                    "reference": clip.get("reference") or "",
                    "engines": heard,
                }
            )
    return out
