"""Putting a transcript's words right after it was made.

Two ways in: one correction to one file (`correct`: "Malik" is "Mallick"
in this interview), and a library's glossary run over the transcripts it
already has (`apply_glossary`). Both report first and change nothing unless
told to apply, and both keep what the recogniser wrote in the segment's
`heard` the first time its text changes.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from framefound.ai.transcription import SpeechSegment
from framefound.config import get_settings
from framefound.db.models import (
    Asset,
    Library,
    Transcript,
    TranscriptReference,
    TranscriptSegment,
)
from framefound.media import glossary
from framefound.media.subtitles import build_vtt
from framefound.processing import derivatives as deriv

MAX_FIND = 200
EXAMPLES = 5


class CannotCorrect(ValueError):
    """The correction cannot be made; the message says why."""


@dataclass(frozen=True)
class Line:
    at_ms: int
    before: str
    after: str


@dataclass
class Report:
    applied: bool
    segments: int = 0
    files: int = 0
    examples: list[Line] = field(default_factory=list)
    # Spelling as written -> how many times it was (or would be) put right.
    counts: dict[str, int] = field(default_factory=dict)
    added_to_glossary: bool = False

    def note(self, at_ms: int, before: str, after: str, changes: list[glossary.Change]) -> None:
        self.segments += 1
        if len(self.examples) < EXAMPLES:
            self.examples.append(Line(at_ms=at_ms, before=before, after=after))
        for change in changes:
            key = f"{change.heard} → {change.term}"
            self.counts[key] = self.counts.get(key, 0) + 1


def _rewrite(segment: TranscriptSegment, text: str) -> None:
    if segment.heard is None:
        segment.heard = segment.text
    segment.text = text


async def _save(db: AsyncSession, transcript: Transcript) -> None:
    """Bring everything built from the segments back in step with them: the
    text search reads, and the subtitle file the player shows."""
    segments = sorted(transcript.segments, key=lambda s: s.start_ms)
    transcript.full_text = " ".join(s.text for s in segments)
    if not segments:
        return
    subtitle = await deriv._upsert(db, transcript.asset_id, "subtitle", "vtt")
    path: Path = deriv._abs(get_settings().data_dir, subtitle)
    cues = [SpeechSegment(s.start_ms / 1000, s.end_ms / 1000, s.text) for s in segments]
    path.write_text(build_vtt(cues), encoding="utf-8")
    await deriv._finish(db, subtitle, path)


def _for_change(asset_id: uuid.UUID) -> Any:
    """A file's transcript with its lines, held for a change.

    The row is locked until the change is committed, and the lines are read
    after the lock is had. Two corrections saved at once each used to read
    the lines before the other's was committed, and whichever finished last
    rebuilt the full text and the subtitles without the other's words.
    """
    return (
        select(Transcript)
        .where(Transcript.asset_id == asset_id)
        .options(selectinload(Transcript.segments))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _transcript(
    db: AsyncSession, asset_id: uuid.UUID, *, change: bool = False
) -> Transcript | None:
    query = (
        _for_change(asset_id)
        if change
        else select(Transcript)
        .where(Transcript.asset_id == asset_id)
        .options(selectinload(Transcript.segments))
    )
    return (await db.execute(query)).scalar_one_or_none()


async def correct(
    db: AsyncSession,
    asset: Asset,
    find: str,
    replace_with: str,
    *,
    apply: bool = False,
    at_ms: int | None = None,
    remember: bool = False,
) -> Report:
    """Replace `find` with `replace_with` in one file's transcript.

    `find` matches whole words, whatever their capitals. `at_ms` narrows it
    to the cue being said at that moment. `remember` also adds the pair to
    the library's glossary, so the next file is spelled right from the
    start. Commits when applied.
    """
    find, replace_with = " ".join(find.split()), " ".join(replace_with.split())
    if not find or not replace_with:
        raise CannotCorrect("Give the words to find and the words to put in their place")
    if len(find) > MAX_FIND or len(replace_with) > MAX_FIND:
        raise CannotCorrect(f"A correction is at most {MAX_FIND} characters each way")
    if find == replace_with:
        raise CannotCorrect("The words to find and their replacement are the same")
    transcript = await _transcript(db, asset.id, change=apply)
    if transcript is None or not transcript.segments:
        raise CannotCorrect("This file has no transcript to correct")

    pair = [glossary.Entry(term=replace_with, heard_as=(find,))]
    report = Report(applied=apply)
    for segment in transcript.segments:
        if at_ms is not None and not (segment.start_ms <= at_ms < max(segment.end_ms, 1)):
            continue
        text, changes = glossary.fix(segment.text, pair)
        if find.casefold() != replace_with.casefold():
            # The replacement's own spelling in other capitals is not what
            # was asked about. (When only the capitals are being corrected,
            # "gelco" to "GELCO", it is exactly what was asked about.)
            changes = [c for c in changes if c.heard.casefold() != replace_with.casefold()]
        if not changes:
            continue
        report.note(segment.start_ms, segment.text, text, changes)
        if apply:
            _rewrite(segment, text)
    if report.segments:
        report.files = 1

    if remember:
        library = await db.get(Library, asset.library_id)
        if library is None:
            raise CannotCorrect("This file's library is gone")
        try:
            merged = glossary.checked([*glossary.entries(library.glossary), *pair])
        except glossary.BadGlossary as err:
            raise CannotCorrect(f"Not added to the glossary: {err}") from err
        report.added_to_glossary = True
        if apply:
            library.glossary = [entry.stored() for entry in merged]

    if apply and (report.segments or remember):
        if report.segments:
            transcript.corrected_at = datetime.now(UTC)
            await _save(db, transcript)
        await db.commit()
    return report


MAX_LINE = 2000


async def rewrite_line(
    db: AsyncSession, asset: Asset, segment_id: uuid.UUID, text: str
) -> TranscriptSegment:
    """Put one line of a transcript as somebody typed it, having listened.

    What the recogniser wrote is kept in the line's `heard` the first time.
    The line's times and its word timings stay as they were heard, as they
    do for `correct`. Commits.
    """
    text = " ".join(text.split())
    if not text:
        raise CannotCorrect("A line cannot be left empty")
    if len(text) > MAX_LINE:
        raise CannotCorrect(f"A line is at most {MAX_LINE} characters")
    transcript = await _transcript(db, asset.id, change=True)
    if transcript is None:
        raise CannotCorrect("This file has no transcript to correct")
    segment = next((s for s in transcript.segments if s.id == segment_id), None)
    if segment is None:
        raise CannotCorrect(
            "That line is not in this file's transcript now. Load the page again: the "
            "transcript may have been made again since."
        )
    if text != segment.text:
        _rewrite(segment, text)
        transcript.corrected_at = datetime.now(UTC)
        await _save(db, transcript)
        await db.commit()
    return segment


async def keep_reference(db: AsyncSession, transcript: Transcript) -> bool:
    """Before a hand-corrected transcript is replaced: keep its lines as the
    clip's reference. False (and nothing kept) when it was never corrected
    or has no words. The caller commits."""
    if transcript.corrected_at is None:
        return False
    segments = (
        await db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.transcript_id == transcript.id)
            .order_by(TranscriptSegment.start_ms, TranscriptSegment.id)
        )
    ).all()
    lines = [[s.start_ms, s.end_ms, s.text] for s in segments if s.text.strip()]
    if not lines:
        return False
    kept = (
        await db.execute(
            select(TranscriptReference).where(TranscriptReference.asset_id == transcript.asset_id)
        )
    ).scalar_one_or_none()
    if kept is None:
        kept = TranscriptReference(asset_id=transcript.asset_id)
        db.add(kept)
    kept.corrected_at = transcript.corrected_at
    kept.written_by = transcript.model_name
    kept.lines = lines
    kept.kept_at = datetime.now(UTC)
    return True


async def apply_glossary(
    db: AsyncSession,
    library: Library,
    *,
    apply: bool = False,
    folder: str | None = None,
) -> Report:
    """Run the library's glossary over the transcripts it already has.
    Subtitle files somebody wrote are left alone. Commits per file when
    applied, so a long run that is stopped keeps what it finished."""
    names = glossary.entries(library.glossary)
    report = Report(applied=apply)
    if not names:
        return report
    wanted = select(Transcript.asset_id).join(Asset, Asset.id == Transcript.asset_id)
    wanted = wanted.where(Asset.library_id == library.id, Transcript.segment_count > 0)
    wanted = wanted.where(~Transcript.model_name.like("sidecar/%"))
    if folder:
        prefix = folder.strip("/").replace("\\", "/")
        wanted = wanted.where(Asset.relative_path.like(prefix.replace("%", r"\%") + "/%"))
    asset_ids = list((await db.execute(wanted.order_by(Asset.relative_path))).scalars())
    for asset_id in asset_ids:
        transcript = await _transcript(db, asset_id)
        if transcript is None:
            continue
        touched = False
        for segment in transcript.segments:
            text, changes = glossary.fix(segment.text, names)
            if not changes:
                continue
            touched = True
            report.note(segment.start_ms, segment.text, text, changes)
            if apply:
                _rewrite(segment, text)
        if touched:
            report.files += 1
            if apply:
                await _save(db, transcript)
                await db.commit()
    return report
