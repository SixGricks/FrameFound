"""Quotes: whole spoken sentences, ready to choose from and to cut.

Finding a line used to mean searching transcripts and then reading them,
cue by cue, to see where a sentence began and ended. That reading is what
costs. Here a transcript is turned into its sentences once
(nle/selects.py `sentences`), and each is given with what choosing needs:
where to cut in and out (the stored cut points, media/cutpoints.py), how
long it runs, how loud it is, and who said it when a name is on the line
(media/who_spoke.py).

Two questions are answered:

- `find`: the sentences that say something, or that one person said.
- `digest`: one short entry for an interview: how much is said, who by,
  and its few strongest lines.

"Strongest" is a rule, not a judgement (`worth`): a whole sentence of a
length that makes a soundbite, said without a filler at the front. No
model is asked. It will rank a dull complete sentence above a brilliant
broken one, so it is for skimming, not for choosing blind.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Person, Transcript, TranscriptSegment, catalogued
from framefound.media import who_spoke
from framefound.nle import selects as nle

# A soundbite, in seconds. Shorter is a word; longer is a speech.
MIN_S = 1.5
MAX_S = 25.0
# The length a line is best at, in words: about six seconds of talking.
BEST_WORDS = 18
_FILLERS = ("um", "uh", "er", "so", "and", "but", "well", "like", "you know", "i mean", "yeah")
_WORD = re.compile(r"[a-z0-9']+")
_ENDS = (".", "!", "?", '."', '!"', '?"')


@dataclass(frozen=True)
class Quote:
    asset_id: uuid.UUID
    filename: str
    in_s: float
    out_s: float
    text: str
    speaker: str | None = None
    loudness_lufs: float | None = None
    # How many of the words asked for it says; 0 when none were asked.
    matched: int = 0

    @property
    def length_s(self) -> float:
        return round(self.out_s - self.in_s, 2)


@dataclass
class Digest:
    asset_id: uuid.UUID
    filename: str
    duration_s: float | None
    sentences: int
    spoken_s: float
    # Names on lines somebody confirmed, with how many sentences each.
    speakers: list[tuple[str, int]] = field(default_factory=list)
    best: list[Quote] = field(default_factory=list)


def words_of(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def worth(text: str, length_s: float) -> float:
    """How good a soundbite a sentence looks, 0 to 1, by rule alone."""
    said = words_of(text)
    if not said or not MIN_S <= length_s <= MAX_S:
        return 0.0
    score = 1.0 - min(abs(len(said) - BEST_WORDS) / BEST_WORDS, 1.0) * 0.6
    stripped = text.strip()
    if not stripped.endswith(_ENDS):
        score -= 0.35  # trails off, or was cut by the recogniser
    if not stripped[:1].isupper():
        score -= 0.15  # starts in the middle of something
    lowered = stripped.lower()
    if any(lowered.startswith(f + " ") or lowered.startswith(f + ",") for f in _FILLERS):
        score -= 0.2
    if len(said) < 5:
        score -= 0.3
    return max(score, 0.0)


def _word_times(words: list[list[Any]] | None) -> list[tuple[float, float]] | None:
    if not words:
        return None
    try:
        return [(float(w[0]) / 1000, float(w[1]) / 1000) for w in words]
    except (TypeError, ValueError, IndexError):
        return None


def sentences_of(
    asset_id: uuid.UUID,
    filename: str,
    rows: list[TranscriptSegment],
    names: dict[uuid.UUID, str],
) -> list[Quote]:
    """One clip's transcript as sentences, each with its cut points, and
    the loudness and speaker of the line it came from."""
    segments = [
        nle.Segment(
            row.start_ms / 1000,
            row.end_ms / 1000,
            row.text,
            None if row.cut_in_ms is None else row.cut_in_ms / 1000,
            None if row.cut_out_ms is None else row.cut_out_ms / 1000,
            _word_times(row.words),
        )
        for row in rows
    ]
    out: list[Quote] = []
    at = 0
    for piece in nle.sentences(segments):
        # The line this sentence came from: the last one starting at or
        # before its middle. Sentences come in the order of the lines.
        middle = (piece.start_s + piece.end_s) / 2
        while at + 1 < len(rows) and rows[at + 1].start_ms / 1000 <= middle:
            at += 1
        row = rows[at]
        text = piece.text.strip()
        if not text:
            continue
        speaker = None
        if row.speaker_state == who_spoke.CONFIRMED and row.speaker_person_id is not None:
            speaker = names.get(row.speaker_person_id)
        out.append(
            Quote(
                asset_id,
                filename,
                round(piece.cut_in_s if piece.cut_in_s is not None else piece.start_s, 2),
                round(piece.cut_out_s if piece.cut_out_s is not None else piece.end_s, 2),
                text,
                speaker,
                row.loudness_lufs,
            )
        )
    return out


async def _names(db: AsyncSession) -> dict[uuid.UUID, str]:
    rows = await db.execute(select(Person.id, Person.name).where(Person.name != ""))
    return {person_id: name for person_id, name in rows}


def people_called(names: dict[uuid.UUID, str], said_by: str) -> set[uuid.UUID]:
    """The named people a `said_by` means: the exact name whatever its
    capitals, failing that every name that contains it."""
    wanted = said_by.strip().lower()
    exact = {pid for pid, name in names.items() if name.lower() == wanted}
    return exact or {pid for pid, name in names.items() if wanted in name.lower()}


async def _rows(
    db: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[TranscriptSegment]]:
    found: dict[uuid.UUID, list[TranscriptSegment]] = {}
    if not asset_ids:
        return found
    rows = await db.execute(
        select(Transcript.asset_id, TranscriptSegment)
        .join(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
        .where(Transcript.asset_id.in_(asset_ids))
        .order_by(Transcript.asset_id, TranscriptSegment.start_ms)
    )
    for asset_id, segment in rows:
        found.setdefault(asset_id, []).append(segment)
    return found


def _scope(stmt: Any, library_id: uuid.UUID | None, folder: str | None) -> Any:
    stmt = stmt.where(Asset.availability == "online", catalogued())
    if library_id is not None:
        stmt = stmt.where(Asset.library_id == library_id)
    if folder and folder.strip("/ "):
        stmt = stmt.where(Asset.relative_path.ilike(folder.strip("/ ") + "/%"))
    return stmt


async def find(
    db: AsyncSession,
    query: str | None = None,
    *,
    said_by: str | None = None,
    library_id: uuid.UUID | None = None,
    folder: str | None = None,
    min_s: float = MIN_S,
    max_s: float = MAX_S,
    limit: int = 12,
) -> list[Quote]:
    """Sentences that say `query`, or that `said_by` said, best first.

    With a query: the sentences that say the most of its words, a better
    soundbite first among equals. Without one: that person's sentences by
    `worth` alone. A sentence outside `min_s` to `max_s` is left out."""
    names = await _names(db)
    who: set[uuid.UUID] | None = None
    if said_by and said_by.strip():
        who = people_called(names, said_by)
        if not who:
            return []
    wanted = [w for w in words_of(query or "") if len(w) > 1]

    hits = select(Transcript.asset_id, Asset.filename).join(Asset, Asset.id == Transcript.asset_id)
    hits = hits.join(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
    hits = _scope(hits, library_id, folder)
    if who is not None:
        hits = hits.where(
            TranscriptSegment.speaker_person_id.in_(who),
            TranscriptSegment.speaker_state == who_spoke.CONFIRMED,
        )
    if wanted:
        from sqlalchemy import or_

        hits = hits.where(or_(*(TranscriptSegment.text.ilike(f"%{w}%") for w in wanted)))
    # Clips, not lines: a clip's sentences are worked out together.
    clips = dict((await db.execute(hits.distinct().limit(200))).all())
    by_clip = await _rows(db, list(clips))

    found: list[Quote] = []
    for asset_id, rows in by_clip.items():
        for quote in sentences_of(asset_id, clips[asset_id], rows, names):
            if not min_s <= quote.length_s <= max_s:
                continue
            if who is not None and (
                quote.speaker is None or not any(names.get(pid) == quote.speaker for pid in who)
            ):
                continue
            matched = 0
            if wanted:
                said = set(words_of(quote.text))
                matched = sum(1 for w in wanted if w in said or any(s.startswith(w) for s in said))
                if matched == 0:
                    continue
            found.append(
                Quote(
                    quote.asset_id,
                    quote.filename,
                    quote.in_s,
                    quote.out_s,
                    quote.text,
                    quote.speaker,
                    quote.loudness_lufs,
                    matched,
                )
            )
    found.sort(key=lambda q: (-q.matched, -worth(q.text, q.length_s), q.filename, q.in_s))
    return found[:limit]


async def digest(
    db: AsyncSession,
    *,
    library_id: uuid.UUID | None = None,
    folder: str | None = None,
    asset_id: uuid.UUID | None = None,
    best: int = 3,
    limit: int = 20,
    min_sentences: int = 3,
) -> list[Digest]:
    """One entry for each clip with something said in it, the newest first:
    how much is said, who by, and its few strongest sentences."""
    stmt = select(Asset.id, Asset.filename, Asset.duration_s).join(
        Transcript, Transcript.asset_id == Asset.id
    )
    stmt = _scope(stmt, library_id, folder).where(Transcript.segment_count > 0)
    if asset_id is not None:
        stmt = stmt.where(Asset.id == asset_id)
    stmt = stmt.order_by(Asset.captured_at.desc().nulls_last(), Asset.filename).limit(limit * 3)
    clips = (await db.execute(stmt)).all()
    names = await _names(db)
    by_clip = await _rows(db, [clip_id for clip_id, _, _ in clips])

    out: list[Digest] = []
    for clip_id, filename, duration_s in clips:
        said = sentences_of(clip_id, filename, by_clip.get(clip_id, []), names)
        if len(said) < min_sentences and asset_id is None:
            continue
        speakers: dict[str, int] = {}
        for quote in said:
            if quote.speaker:
                speakers[quote.speaker] = speakers.get(quote.speaker, 0) + 1
        ranked = sorted(said, key=lambda q: (-worth(q.text, q.length_s), q.in_s))
        strongest = [q for q in ranked[:best] if worth(q.text, q.length_s) > 0]
        out.append(
            Digest(
                clip_id,
                filename,
                duration_s,
                len(said),
                round(sum(q.length_s for q in said), 1),
                sorted(speakers.items(), key=lambda kv: (-kv[1], kv[0])),
                sorted(strongest, key=lambda q: q.in_s),
            )
        )
        if len(out) >= limit:
            break
    return out
