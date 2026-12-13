"""A selects reel: search hits turned into moments an editor reviews and cuts.

Between `build_bin` (whole clips, nothing chosen) and `build_rough_cut` (an
edit someone already made) sits the step an editor does by hand after a
search: scrub each hit, find where the soundbite starts and ends or where the
shot of the mainline trench is, and string those moments out to look at. This
does that step, and hands Premiere one FCP7 XML with:

1. **a bin of the source clips**, each with a marker at every selected moment
   whose comment says why it was picked — the sentence that was said, the
   tag, or `visual: <query>`;
2. **a "Selects" sequence** of the moments end to end, each with handles
   (a second either side, clamped to the clip) and the same marker on it.
   Moments of one clip that would overlap are one piece of the sequence,
   and each keeps its own marker at its own time.

Never a rendered file: every piece points at the original on the share, so
the editor trims, re-cuts and grades from full quality.

Everything here is arithmetic on rows already fetched; `api/v1/selects.py`
does the fetching for the web UI, the panel and the MCP connector alike.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import pairwise
from pathlib import PurePosixPath
from typing import Literal

from framefound.media.cutpoints import cut_points
from framefound.nle.fcp7 import Clip, Cut, Marker, build_project, picture_end_s

Order = Literal["rank", "captured"]
# What was taken around the time asked for: the sentence being said there,
# the shot on screen, the range the caller gave, or a photograph's hold.
Took = Literal["sentence", "shot", "range", "photo"]

DEFAULT_HANDLES_S = 1.0
DEFAULT_MAX_PICTURE_S = 8.0  # a shot found by what it shows
DEFAULT_MAX_SPEECH_S = 20.0  # a soundbite, completed to its sentence
DEFAULT_STILL_S = 4.0  # a GELCO masterpiece photograph on screen
NO_SCENES_HALF_S = 3.0  # ±3 s around the frame when a clip has no detected cuts
# Speech pauses longer than this are a new thought, not the same sentence.
SENTENCE_GAP_S = 1.5
_ENDS_SENTENCE = re.compile(r"[.!?…][\"'”’)\]]*\s*$")
# Inside a segment: a stop, any closing quote, then the space before more words.
_STOP = re.compile(r"[.!?…]+[\"'”’)\]]*\s+")
# Words whose full stop does not end a sentence. Two sentences left in one
# piece is no worse than it was; "St. Andrews" cut in two starts a select in
# the middle of a name. "No." is one of them only before a figure ("No. 4"):
# anywhere else it is an answer, and a sentence.
_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "st", "mt", "vs", "co", "inc", "jr", "sr"})
_OPENERS = "\"'“‘([¿¡"
# A line that stops on one of these marks, or on a word that leaves it
# unfinished, carries on, whatever the next line starts with. The second row
# is the prepositions that take an object, which is where a name comes next
# ("thank you to" / "Brian and the whole crew."). A sentence can end on one
# of those ("that is who we went with"); the select is then a sentence
# longer, which is better than a sentence cut in half.
_CARRIES_ON = re.compile(
    r"(?:[,;:\-–—]|\b(?:a|an|the|and|or|but|of|at|my|your|our|their|his|its"
    r"|to|with|for|from|by|than))\s*$",
    re.IGNORECASE,
)
# "I" has a capital wherever it stands, so it is no sign of a new sentence.
_FIRST_PERSON = re.compile(r"I(?:['’]\w+)?(?!\w)")
_WORD = re.compile(r"[^\W_]+")
# A time this far before a line starts, or less, is taken to be that start,
# rounded on its way here (`starting_at`).
ROUNDED_BY_MS = 50


# --- moments ----------------------------------------------------------------


@dataclass
class Segment:
    start_s: float
    end_s: float
    text: str
    # Where to cut into and out of the line, in the gaps either side of it
    # (media/cutpoints.py); None where that has not been worked out.
    cut_in_s: float | None = None
    cut_out_s: float | None = None
    # Each word's (start, end) in seconds, when the transcript kept them.
    words: Sequence[tuple[float, float]] | None = None


@dataclass
class Moment:
    """One stretch of one clip worth looking at, and why.

    `in_s`/`out_s` are the moment itself, in seconds of the source; handles
    are added when the sequence is built, so merging and ordering never see
    them. `at_s` is where the marker goes: where the words start, or the
    frame that was found.

    `asked_s` is the time that was asked for, as it was sent. For a
    soundbite that is anywhere inside it or just before it; for a search
    hit put on the sentence that says the query, it is the hit's own time.
    The answer gives it back beside the in and out that were taken (`took`
    says how, `said` the words), so whoever asked can compare the two
    without opening the XML.

    A moment that `merge` made holds the moments it was made from in
    `parts`; each of them keeps its own marker.
    """

    asset_id: str
    in_s: float
    out_s: float
    reason: str
    rank: int
    at_s: float = 0.0
    is_still: bool = False
    reasons: list[str] = field(default_factory=list)
    asked_s: float | None = None
    took: Took = "range"
    said: str | None = None
    parts: list["Moment"] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.reasons:
            self.reasons = [self.reason]


def _sentence_starts(text: str) -> list[int]:
    """Where each written sentence of `text` starts, as offsets into it.

    A sentence ends at a full stop, question mark, exclamation mark or
    ellipsis that a space and then a capital letter or a figure follow.

    A full stop is part of a name, and ends nothing, after an initial
    ("George E. Ley", "J. Smith said"), inside initials ("U.S. Open"),
    after a short title ("St. Andrews") and in "No. 4". An initial is one
    capital letter other than "I", with a capitalised word or nothing
    before it. Any single letter used to count, and "no" with or without a
    figure, so "It was just Brian and I.", "That was plan B." and "I said
    no." did not end, and the sentence after came with them.

    An ellipsis is a speaker trailing off, which is not always the end of
    the sentence: "So... I think the crew did a great job" and "in March
    and... Brian came out" are one sentence each. It ends one unless "I"
    follows, which has its capital anywhere, or the words before it stop
    on one that leaves a line unfinished (`_CARRIES_ON`).
    """
    starts = [0]
    for stop in _STOP.finditer(text):
        following = text[stop.end() :].lstrip(_OPENERS)
        if not following or not (following[0].isupper() or following[0].isdigit()):
            continue
        mark = stop.group().rstrip().rstrip("\"'”’)]")
        said = text[: stop.start()]
        if mark == ".":
            words = said.split()
            word = (words or [""])[-1].lstrip(_OPENERS)
            ahead = words[-2].lstrip(_OPENERS) if len(words) > 1 else ""
            initial = (
                len(word) == 1
                and word.isupper()
                and word != "I"
                and (not ahead or ahead[0].isupper())
            )
            numbered = word.lower() == "no" and following[0].isdigit()
            if initial or numbered or "." in word or word.lower() in _ABBREVIATIONS:
                continue
        elif not mark.strip(".…") and (_FIRST_PERSON.match(following) or _CARRIES_ON.search(said)):
            continue
        starts.append(stop.end())
    return starts


def sentences(segments: list[Segment]) -> list[Segment]:
    """The transcript one written sentence at a time.

    The transcriber cuts where the speaker pauses, so one segment can hold
    the end of one sentence and all of the next ("The rain came in April.
    Your crew kept on going."). A moment in the second sentence was given
    the whole segment, and so started with the first.

    Where the segment kept its word times, and has as many as its text
    has words, a sentence runs from the gap before its first word to the
    gap after its last (`cut_points`). Where it did not (an older
    transcript, a subtitle file, a text the glossary changed the word
    count of), a sentence is given the share of its segment's time that
    its share of the characters comes to. At speaking pace that is right
    to a few tenths of a second, which the handles cover.

    The segment's own cut points stay with its first and last sentence.
    """
    pieces: list[Segment] = []
    for segment in segments:
        text = segment.text.strip()
        starts = _sentence_starts(text)
        if len(starts) == 1:
            pieces.append(segment)
            continue
        length_s = segment.end_s - segment.start_s
        offsets = [*starts, len(text)]
        said = [text[offsets[n] : offsets[n + 1]].strip() for n in range(len(starts))]
        timed = segment.words or ()
        counts = [len(words.split()) for words in said]
        last = len(said) - 1
        if timed and sum(counts) == len(timed) and all(counts):
            at = 0
            for position, (words, count) in enumerate(zip(said, counts, strict=True)):
                mine = timed[at : at + count]
                before = timed[at - 1][1] if at else None
                after = timed[at + count][0] if at + count < len(timed) else None
                in_s, out_s = cut_points(mine[0][0], mine[-1][1], before, after)
                pieces.append(
                    Segment(
                        segment.start_s if position == 0 else in_s,
                        segment.end_s if position == last else out_s,
                        words,
                        segment.cut_in_s if position == 0 else None,
                        segment.cut_out_s if position == last else None,
                        mine,
                    )
                )
                at += count
            continue
        # To the millisecond, which is as fine as the transcript itself is.
        edges = [round(segment.start_s + length_s * at / len(text), 3) for at in starts]
        edges.append(segment.end_s)
        for position, words in enumerate(said):
            pieces.append(
                Segment(
                    edges[position],
                    edges[position + 1],
                    words,
                    segment.cut_in_s if position == 0 else None,
                    segment.cut_out_s if position == last else None,
                )
            )
    return pieces


def _early_ms(segment: Segment, at_s: float) -> int:
    """How long after `at_s` the segment starts, in whole milliseconds.
    16.15 - 16.1 is a hair under 0.05 as floats, and is 50 here."""
    return round(segment.start_s * 1000) - round(at_s * 1000)


def starting_at(segments: list[Segment], at_s: float) -> int | None:
    """The segment `at_s` is the start of, when it is the start of one.

    A hit's time is the start of the line that matched, but it does not
    always arrive to the millisecond. A search answer printed it to a tenth
    of a second (16.14 s as "16.1"), and whoever passes a time on may round
    it as well. Rounded down, the time is still inside the line before, and
    that line was taken. So a time is a line's start when it is that start
    to the millisecond, or when it is up to 0.05 s before it, which is as
    far as rounding to a tenth can move it.
    """
    early = [_early_ms(seg, at_s) for seg in segments]
    if 0 in early:
        return early.index(0)
    return next((i for i, ms in enumerate(early) if 0 < ms <= ROUNDED_BY_MS), None)


def spoken_at(segments: list[Segment], at_s: float) -> int | None:
    """The segment being said at `at_s`, or the next to start within a
    second of it. A time just short of a segment's start is that start,
    rounded (`starting_at`), and means that segment.

    A segment's end can run past the start of the next one. Where two hold
    the time, the one that started later is the one being said: the first
    of them was taken, so a moment at the very start of a sentence got the
    sentence before it.
    """
    start = starting_at(segments, at_s)
    if start is not None and _early_ms(segments[start], at_s) > 0:
        return start
    holding = [i for i, seg in enumerate(segments) if seg.start_s <= at_s < seg.end_s]
    if holding:
        return max(holding, key=lambda i: (segments[i].start_s, i))
    for index, seg in enumerate(segments):
        if 0 <= seg.start_s - at_s <= 1.0:
            return index
    return None


def names_said(segments: list[Segment]) -> frozenset[str]:
    """The words a transcript writes with a capital in the middle of a
    line: its people, courses, companies and months.

    The first word of a line has a capital whatever it is, and so does a
    word after a full stop, the first word inside quotation marks, and
    "I"; none of those says anything. A word with a full stop of its own
    in the middle of a line is a title or an initial ("Mr.", "No. 4") and
    is left out too. `segments` are a sentence each (`sentences`).
    """
    names: set[str] = set()
    for segment in segments:
        words = segment.text.split()
        for position, (before, word) in enumerate(pairwise(words), start=1):
            last = position == len(words) - 1
            if _ENDS_SENTENCE.search(before) or word[0] in _OPENERS:
                continue
            if not last and _ENDS_SENTENCE.search(word):
                continue
            found = _WORD.match(word)
            if found and found.group()[0].isupper() and found.group() != "I":
                names.add(found.group())
    return frozenset(names)


def _opens_sentence(text: str, before: str, names: frozenset[str] = frozenset()) -> bool:
    """Whether `text` starts a new sentence although `before`, the line
    ahead of it, has no full stop: it does when it starts with a capital.

    The transcriber leaves the full stop off often enough, and with only
    the full stop to go by a select ran back through the sentence before
    ("so that was the hardest part of it" / "Thank you to every one of
    you."). Three things are not a start. A capital after a line that is
    plainly unfinished: it stops on a comma, a dash, or a word like "the",
    "and", "at" or "to" ("I just want to say thank you to" / "Brian and
    the whole crew."). "I". And a name: a word this transcript also writes
    with a capital in the middle of a line (`names`), so "The first job we
    did in" / "Coatesville was the mainline." is one sentence when someone
    says "out at Coatesville" anywhere in the clip.

    A name the transcript never has mid-line, after a line that gives no
    sign of carrying on, still reads as a start ("and then we called" /
    "Brian to come out."). The select is then the second half of the
    sentence, which holds the moment that was asked for.
    """
    words = text.lstrip(" \t\n" + _OPENERS)
    if not words or not words[0].isupper():
        return False
    if _CARRIES_ON.search(before) or _FIRST_PERSON.match(words):
        return False
    first = _WORD.match(words)
    return first is None or first.group() not in names


def speech_span(
    segments: list[Segment],
    hit: int,
    max_s: float = DEFAULT_MAX_SPEECH_S,
    at_s: float | None = None,
    names: frozenset[str] | None = None,
) -> tuple[float, float, str]:
    """The soundbite around segment `hit`: its whole sentence, at most `max_s`.

    Whisper cuts its segments where the audio pauses, not where sentences
    end, so the hit is often half a sentence ("…the mainline was the first
    thing we"). Neighbours are taken in while the hit's sentence is still
    open — backwards while the previous segment did not end one, forwards
    while the last one taken does not — and while the speaker has not
    paused long enough to have moved on. A neighbour that starts a
    sentence of its own (`_opens_sentence`) is where this one stops, in
    either direction. The cap wins over the sentence: a superintendent who
    talks in one forty-second breath gets twenty, from the start of it, or
    around `at_s` where that is further in than the cap reaches.

    `names` is `names_said(segments)`, for a caller that takes several
    soundbites from one transcript and has worked it out already.
    """
    if names is None:
        names = names_said(segments)
    first = last = hit
    start, end = segments[hit].start_s, segments[hit].end_s
    while first > 0:
        before = segments[first - 1]
        if (
            _ENDS_SENTENCE.search(before.text)
            or _opens_sentence(segments[first].text, before.text, names)
            or segments[first].start_s - before.end_s > SENTENCE_GAP_S
            or end - before.start_s > max_s
        ):
            break
        first -= 1
        start = before.start_s
    while last + 1 < len(segments) and not _ENDS_SENTENCE.search(segments[last].text):
        after = segments[last + 1]
        if (
            _opens_sentence(after.text, segments[last].text, names)
            or after.start_s - segments[last].end_s > SENTENCE_GAP_S
            or after.end_s - start > max_s
        ):
            break
        last += 1
        end = after.end_s
    if end - start > max_s:
        if at_s is not None and at_s >= start + max_s:
            # Cut from its start, the soundbite would stop before the moment
            # it was chosen for.
            start = min(max(at_s - max_s / 2, start), end - max_s)
        end = start + max_s
    # An end that is still a line's own end moves to that line's cut point:
    # into the gap beside it, not onto the first or last sound. An end the
    # cap made is in the middle of a breath and stays where the cap put it.
    opening, closing = segments[first], segments[last]
    if start == opening.start_s and opening.cut_in_s is not None and opening.cut_in_s < end:
        start = opening.cut_in_s
    if end == closing.end_s and closing.cut_out_s is not None and closing.cut_out_s > start:
        end = closing.cut_out_s
    text = " ".join(s.text.strip() for s in segments[first : last + 1] if s.text.strip())
    return start, end, text


def scene_groups(rows: Iterable[tuple[int, int | None]]) -> tuple[list[list[int]], bool]:
    """Sampled frames `(ts_ms, scene_number)` grouped into shots, and whether
    any scene detection ran at all.

    With detection, a range starts only at a detected cut (and at the first
    frame, the opening shot before any cut); the interval ticks stored
    between cuts with scene_number None fall inside the shot they were
    sampled from. Keying ticks by row index instead, in the same set as the
    scene numbers, let the tick at row 3 take key 3 and swallow scene 3 — one
    "scene" ran straight across a hard cut. Without detection, each sampled
    frame stands for the stretch up to the next one.
    """
    rows = list(rows)
    numbered = any(scene is not None for _, scene in rows)
    groups: list[list[int]] = []
    for ts_ms, scene in rows:
        if not groups or not numbered or scene is not None:
            groups.append([int(ts_ms)])
        else:
            groups[-1].append(int(ts_ms))
    return groups, numbered


def scene_ranges(groups: list[list[int]], duration_s: float | None) -> list[tuple[float, float]]:
    """Each group as (start_s, end_s): to the next group, or to the end."""
    ranges = []
    for position, sampled in enumerate(groups):
        start_ms = sampled[0]
        end_ms = (
            groups[position + 1][0]
            if position + 1 < len(groups)
            else int((duration_s or start_ms / 1000) * 1000)
        )
        ranges.append((start_ms / 1000, max(end_ms, start_ms) / 1000))
    return ranges


def picture_span(
    at_s: float,
    scenes: list[tuple[float, float]],
    detected: bool,
    duration_s: float | None,
    max_s: float = DEFAULT_MAX_PICTURE_S,
) -> tuple[float, float]:
    """The shot a visual or tag hit belongs to: the detected scene holding
    the frame, at most `max_s` of it centred on the frame. A clip with no
    scene detection gets ±3 s around the frame."""
    end_of_clip = duration_s if duration_s and duration_s > 0 else None
    if detected:
        for start, end in scenes:
            if start <= at_s < end or (end == start == at_s):
                break
        else:
            start, end = at_s - NO_SCENES_HALF_S, at_s + NO_SCENES_HALF_S
    else:
        start, end = at_s - NO_SCENES_HALF_S, at_s + NO_SCENES_HALF_S
    start = max(0.0, start)
    if end_of_clip is not None:
        end = min(end, end_of_clip)
    if end - start > max_s:
        # Centred on the frame, slid back inside the scene where the frame
        # sits near one of its ends.
        half = max_s / 2
        lo, hi = start, end
        start = min(max(at_s - half, lo), hi - max_s)
        end = start + max_s
    return start, max(end, start)


def merge(moments: list[Moment], handles_s: float = DEFAULT_HANDLES_S) -> list[Moment]:
    """One moment where two of the same clip would overlap once handled.

    Two hits a few seconds apart in one interview would otherwise put the
    same words on the timeline twice, the second time starting a second
    before the first ended. Merged, the moment spans both and keeps the
    better rank. Its `reason` names them all, for the select's name and the
    answer.

    Its `parts` are the moments it was made from, in the order of their
    markers, and each gets the marker it would have had alone: its own
    time, its own name, its own reason. There was one marker, on one of
    them, with every reason strung together in its comment, and the other
    moments were not marked at all.
    """
    by_asset: dict[str, list[Moment]] = {}
    for moment in moments:
        by_asset.setdefault(moment.asset_id, []).append(moment)
    merged: list[Moment] = []
    for group in by_asset.values():
        group.sort(key=lambda m: (m.in_s, m.out_s))
        current = _whole(group[0])
        for moment in group[1:]:
            if moment.is_still or moment.in_s - handles_s <= current.out_s + handles_s:
                current.rank = min(current.rank, moment.rank)
                current.out_s = max(current.out_s, moment.out_s)
                current.reasons += [r for r in moment.reasons if r not in current.reasons]
                current.reason = " / ".join(current.reasons)
                current.parts += moment.parts or [moment]
            else:
                merged.append(_marked(current))
                current = _whole(moment)
        merged.append(_marked(current))
    return merged


def _whole(moment: Moment) -> Moment:
    """A moment to merge others into, which starts as itself alone."""
    return replace(moment, reasons=list(moment.reasons), parts=list(moment.parts) or [moment])


def _marked(moment: Moment) -> Moment:
    """`moment` with its parts in the order of their markers and none
    twice. Two hits in one sentence both become that sentence: the same
    marker, which is wanted once. The first of the parts is where the
    merged moment is said to be."""
    parts: dict[tuple[int, str], Moment] = {}
    for part in sorted(moment.parts, key=lambda m: (m.at_s, m.rank)):
        parts.setdefault((round(part.at_s * 1000), part.reason), part)
    moment.parts = list(parts.values())
    moment.at_s, moment.asked_s = moment.parts[0].at_s, moment.parts[0].asked_s
    return moment


def ordered(
    moments: list[Moment],
    order: Order = "rank",
    captured: Callable[[str], datetime | None] | None = None,
) -> list[Moment]:
    """Search rank (the order the hits were found in), or capture time — a
    year-end video runs January to December. Undated clips go last, in rank
    order, rather than pretending to a date."""
    if order == "captured" and captured is not None:

        def key(m: Moment) -> tuple[int, float, float, int]:
            when = captured(m.asset_id)
            stamp = when.timestamp() if when is not None else 0.0
            return (when is None, stamp, m.in_s, m.rank)

        return sorted(moments, key=key)
    return sorted(moments, key=lambda m: (m.rank, m.in_s))


# --- naming -----------------------------------------------------------------

_DAY_FOLDER = re.compile(r"^(\d{4})[ ._-](\d{1,2})[ ._-](\d{1,2})$")
_YEAR_FOLDER = re.compile(r"^(19|20)\d{2}$")


def shoot_date(relative_path: str, captured_at: datetime | None = None) -> str | None:
    """The shoot's date: `Course / 2025 10 28 / …` names it; newer shoots
    filed as `Course / 2026 / Drone / …` leave it to the camera's clock."""
    folders = PurePosixPath(relative_path).parts[:-1]
    for part in folders:
        found = _DAY_FOLDER.match(part)
        if found:
            year, month, day = found.groups()
            return f"{year}-{int(month):02d}-{int(day):02d}"
    if captured_at is not None:
        return captured_at.date().isoformat()
    for part in folders:
        if _YEAR_FOLDER.match(part):
            return part
    return None


def short_reason(reason: str, words: int = 6, chars: int = 40) -> str:
    text = " ".join(reason.split())
    cut = " ".join(text.split(" ")[:words])
    if len(cut) > chars:
        cut = cut[:chars].rsplit(" ", 1)[0] or cut[:chars]
    return cut + ("…" if cut != text else "")


def select_name(relative_path: str, captured_at: datetime | None, reason: str) -> str:
    """`Pete Dye 2025-10-28 – the mainline was the first…`: where and when it
    was shot (the library's first folder is the course), then why it is here."""
    parts = PurePosixPath(relative_path).parts
    course = parts[0] if len(parts) > 1 else PurePosixPath(relative_path).stem
    where_when = " ".join(x for x in (course, shoot_date(relative_path, captured_at)) if x)
    return f"{where_when} – {short_reason(reason)}"


def safe_filename(title: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "-" for ch in title).strip()
    return f"{safe or 'selects'} selects.xml"


# --- the document -------------------------------------------------------------


@dataclass
class Source:
    """What the document needs to know about one clip."""

    asset_id: str
    clip: Clip  # path already translated for the workstation
    relative_path: str
    captured_at: datetime | None
    is_still: bool


def build_selects_xml(
    title: str,
    moments: list[Moment],
    sources: dict[str, Source],
    *,
    handles_s: float = DEFAULT_HANDLES_S,
    gains: Sequence[float | None] | None = None,
) -> str:
    """The bin (each source once, a marker per moment) and the Selects
    sequence (each moment with its handles), in one FCP7 document. A
    merged moment is one piece of the sequence with a marker for each of
    the moments in it, the same markers its clip has in the bin. `gains`
    is a level in decibels for each moment's piece, or None for no level."""
    clips: dict[str, Clip] = {}
    cuts: list[Cut] = []
    for number, moment in enumerate(moments):
        gain = gains[number] if gains is not None else None
        source = sources[moment.asset_id]
        markers = [
            Marker(
                name=select_name(source.relative_path, source.captured_at, part.reason),
                seconds=0.0 if source.is_still else part.at_s,
                comment=part.reason,
            )
            for part in moment.parts or [moment]
        ]
        if moment.asset_id not in clips:
            clips[moment.asset_id] = replace(source.clip, markers=[])
        clips[moment.asset_id].markers.extend(markers)
        if source.is_still:
            hold_s = moment.out_s - moment.in_s
            cuts.append(Cut(source.clip, 0.0, hold_s, is_still=True, markers=markers))
            continue
        # Where the picture ends, which a file's own count of frames puts a
        # little before or after what its duration says.
        end_of_clip = picture_end_s(source.clip)
        in_s = max(0.0, moment.in_s - handles_s)
        out_s = moment.out_s + handles_s
        if end_of_clip:
            out_s = min(out_s, end_of_clip)
        cuts.append(Cut(source.clip, in_s, out_s, markers=markers, gain_db=gain))
    label = f"{title.strip() or 'FrameFound'} selects"
    return build_project(label, label, list(clips.values()), label, cuts)
