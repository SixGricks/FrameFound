"""Who is talking: a name on a line of a transcript.

No voice is listened to here. The only evidence is who was on screen while
the words were said, and that is weak: the person in the picture is often
not the person talking. So this module only ever *offers* a name, under a
strict rule, and a line carries a name only when somebody has said yes.

The rule for an offer: every sampled frame while the line is said shows
one named person and nobody else. Frames are sampled seconds apart, so a
line often has none inside it; then the sample before the line and the
sample after it must both show that one person alone. Two people in the
picture, an unnamed face beside the named one, a sample with nobody in it
(the picture cut away), or no sample near enough: no offer.

Nothing is stored for an offer; it is worked out when the clip is read.
What is stored, on the line itself: the person the operator named
(`speaker_person_id`, state ``confirmed``), or that the operator said the
person on screen is not the one talking (state ``refused``), so the same
offer is not made again. The name is read through the person, so a rename
or a merge follows without touching the lines.

Making a transcript again replaces its lines, and the names on them go
with the old lines.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Face, Frame, Person, Transcript, TranscriptSegment

CONFIRMED = "confirmed"
REFUSED = "refused"
OFFERED = "offered"
NONE = "none"

# A frame this close to a line counts as "while it was said".
PAD_MS = 1500
# A line with no frame inside it goes by the sample before and the sample
# after. Each may be this far away at most: half a minute is the cadence of
# an hour-long clip (processing/scenes.py), and past that it says nothing.
MAX_GAP_MS = 30_000
# Faces that count as somebody on screen. A refused face is still a face;
# only the ones too small to tell are left out, as everywhere else.
_NOT_A_FACE = ("small",)


class CannotSay(Exception):
    """The reason, in words for the operator."""


@dataclass(frozen=True)
class Line:
    segment_id: uuid.UUID
    start_ms: int
    state: str  # confirmed | offered | refused | none
    person_id: uuid.UUID | None = None
    name: str | None = None


@dataclass(frozen=True)
class OnScreen:
    person_id: uuid.UUID
    name: str
    frames: int


@dataclass(frozen=True)
class Reading:
    lines: list[Line]
    # Named people seen in this clip, most frames first: the short list to
    # choose from when the offer is wrong.
    people: list[OnScreen]


@dataclass(frozen=True)
class _Shot:
    ts_ms: int
    named: frozenset[uuid.UUID]
    others: int


async def _shots(db: AsyncSession, asset_id: uuid.UUID) -> tuple[list[_Shot], dict[uuid.UUID, str]]:
    """Every sampled frame of the clip, and who is in it. A frame with
    nobody in it is kept: it says the picture was of something else."""
    rows = (
        await db.execute(
            select(Frame.ts_ms, Face.id, Face.person_id, Person.name)
            .outerjoin(Face, and_(Face.frame_id == Frame.id, Face.source.not_in(_NOT_A_FACE)))
            .outerjoin(Person, Person.id == Face.person_id)
            .where(Frame.asset_id == asset_id)
            .order_by(Frame.ts_ms)
        )
    ).all()
    names: dict[uuid.UUID, str] = {}
    named: dict[int, set[uuid.UUID]] = {}
    others: dict[int, int] = {}
    for ts_ms, face_id, person_id, name in rows:
        named.setdefault(ts_ms, set())
        others.setdefault(ts_ms, 0)
        if face_id is None:
            continue
        if person_id is not None and name:
            named[ts_ms].add(person_id)
            names[person_id] = name
        else:
            others[ts_ms] += 1
    return [_Shot(ts, frozenset(named[ts]), others[ts]) for ts in sorted(named)], names


def _around(shots: list[_Shot], start_ms: int, end_ms: int) -> list[_Shot]:
    """The samples that speak for a line: the ones inside it, or failing
    that the one before and the one after. Empty: nothing near enough."""
    inside = [s for s in shots if start_ms - PAD_MS <= s.ts_ms <= end_ms + PAD_MS]
    if inside:
        return inside
    before = [s for s in shots if s.ts_ms < start_ms]
    after = [s for s in shots if s.ts_ms > end_ms]
    either = ([before[-1]] if before else []) + ([after[0]] if after else [])
    if any(
        (start_ms - s.ts_ms if s.ts_ms < start_ms else s.ts_ms - end_ms) > MAX_GAP_MS
        for s in either
    ):
        return []
    return either


def offer_for(shots: list[_Shot], start_ms: int, end_ms: int) -> uuid.UUID | None:
    """The one named person alone on screen around these words, or nobody."""
    seen = _around(shots, start_ms, end_ms)
    if not seen:
        return None
    first = seen[0]
    if first.others or len(first.named) != 1:
        return None
    if any(shot.others or shot.named != first.named for shot in seen[1:]):
        return None
    return next(iter(first.named))


async def _segments(db: AsyncSession, asset_id: uuid.UUID) -> list[TranscriptSegment]:
    rows = await db.execute(
        select(TranscriptSegment)
        .join(Transcript, Transcript.id == TranscriptSegment.transcript_id)
        .where(Transcript.asset_id == asset_id)
        .order_by(TranscriptSegment.start_ms)
    )
    return list(rows.scalars().all())


async def read(db: AsyncSession, asset: Asset) -> Reading:
    segments = await _segments(db, asset.id)
    shots, names = await _shots(db, asset.id)
    said = {s.speaker_person_id for s in segments if s.speaker_person_id is not None}
    missing = said - set(names)
    if missing:
        rows = await db.execute(select(Person.id, Person.name).where(Person.id.in_(missing)))
        names.update({pid: name for pid, name in rows if name})

    lines: list[Line] = []
    for segment in segments:
        person_id = segment.speaker_person_id
        if segment.speaker_state == CONFIRMED and person_id in names:
            assert person_id is not None
            lines.append(Line(segment.id, segment.start_ms, CONFIRMED, person_id, names[person_id]))
        elif segment.speaker_state == REFUSED:
            lines.append(Line(segment.id, segment.start_ms, REFUSED))
        else:
            offered = offer_for(shots, segment.start_ms, segment.end_ms)
            if offered is None:
                lines.append(Line(segment.id, segment.start_ms, NONE))
            else:
                lines.append(Line(segment.id, segment.start_ms, OFFERED, offered, names[offered]))

    counts: dict[uuid.UUID, int] = {}
    for shot in shots:
        for person_id in shot.named:
            counts[person_id] = counts.get(person_id, 0) + 1
    people = [
        OnScreen(person_id, names[person_id], frames)
        for person_id, frames in sorted(counts.items(), key=lambda kv: (-kv[1], names[kv[0]]))
    ]
    return Reading(lines, people)


async def _segment(db: AsyncSession, asset: Asset, segment_id: uuid.UUID) -> TranscriptSegment:
    row = (
        await db.execute(
            select(TranscriptSegment)
            .join(Transcript, Transcript.id == TranscriptSegment.transcript_id)
            .where(Transcript.asset_id == asset.id, TranscriptSegment.id == segment_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise CannotSay("That line is not in this clip's transcript any more. Open the clip again.")
    return row


async def _named(db: AsyncSession, person_id: uuid.UUID) -> Person:
    person = await db.get(Person, person_id)
    if person is None or not person.name:
        raise CannotSay("That person has no name on the People page. Name them there first.")
    return person


async def say(db: AsyncSession, asset: Asset, segment_id: uuid.UUID, person_id: uuid.UUID) -> None:
    """The operator says this person said this line."""
    segment = await _segment(db, asset, segment_id)
    person = await _named(db, person_id)
    segment.speaker_person_id = person.id
    segment.speaker_state = CONFIRMED
    await db.commit()


async def refuse(db: AsyncSession, asset: Asset, segment_id: uuid.UUID) -> None:
    """The person on screen is not the one talking: do not offer again."""
    segment = await _segment(db, asset, segment_id)
    segment.speaker_person_id = None
    segment.speaker_state = REFUSED
    await db.commit()


async def clear(db: AsyncSession, asset: Asset, segment_id: uuid.UUID) -> None:
    """Take the answer off the line; it may be offered a name again."""
    segment = await _segment(db, asset, segment_id)
    segment.speaker_person_id = None
    segment.speaker_state = None
    await db.commit()


async def accept_offers(db: AsyncSession, asset: Asset, person_id: uuid.UUID) -> int:
    """Yes to every line of this clip offered to this person. Lines already
    answered either way are left as they are."""
    await _named(db, person_id)
    reading = await read(db, asset)
    wanted = [
        line.segment_id
        for line in reading.lines
        if line.state == OFFERED and line.person_id == person_id
    ]
    if wanted:
        await db.execute(
            update(TranscriptSegment)
            .where(TranscriptSegment.id.in_(wanted))
            .values(speaker_person_id=person_id, speaker_state=CONFIRMED)
        )
        await db.commit()
    return len(wanted)


# ------------------------------------------- when the people themselves change


async def moved(db: AsyncSession, source_id: uuid.UUID, target_id: uuid.UUID) -> list[str]:
    """A merge: lines said by the one that is going are said by the one that
    stays. Returns the lines moved, for an undo. Does not commit."""
    rows = await db.execute(
        select(TranscriptSegment.id).where(TranscriptSegment.speaker_person_id == source_id)
    )
    ids = list(rows.scalars().all())
    if ids:
        await db.execute(
            update(TranscriptSegment)
            .where(TranscriptSegment.id.in_(ids))
            .values(speaker_person_id=target_id)
        )
    return [str(segment_id) for segment_id in ids]


async def restored(
    db: AsyncSession, segment_ids: list[str], target_id: uuid.UUID, source_id: uuid.UUID
) -> None:
    """An undone merge: the lines that moved go back, unless somebody has
    changed them since. Does not commit."""
    ids = [uuid.UUID(value) for value in segment_ids]
    if ids:
        await db.execute(
            update(TranscriptSegment)
            .where(TranscriptSegment.id.in_(ids), TranscriptSegment.speaker_person_id == target_id)
            .values(speaker_person_id=source_id)
        )


async def forgotten(db: AsyncSession, person_id: uuid.UUID) -> None:
    """A person is forgotten: their name comes off every line. Does not commit."""
    await db.execute(
        update(TranscriptSegment)
        .where(TranscriptSegment.speaker_person_id == person_id)
        .values(speaker_person_id=None, speaker_state=None)
    )
