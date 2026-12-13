"""Send selects to Premiere: search hits as a bin with markers plus a string-out.

The arithmetic is in `nle/selects.py`; this module fetches what it needs —
the assets, their transcript segments, their sampled frames, the workstation
path profile — and is shared by three callers that must agree:

- `POST /api/v1/selects`, the web search page's *Send to Premiere*;
- `POST /api/v1/panel/export/selects`, for the Premiere panel (`export` scope);
- the MCP tool `build_selects`, which is how Claude drives it.

Each takes either the moments someone picked or a query to pick them from.
Nothing is rendered and nothing on the share is touched: the XML points at
the originals, at the paths the editing machine sees them by.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import structlog
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.auth.deps import CurrentUser, DbDep
from framefound.db.models import Asset, Frame, Library, Transcript, TranscriptSegment
from framefound.media import loudness
from framefound.nle import levels
from framefound.nle import selects as nle
from framefound.nle.fcp7 import Clip, picture_end_s

log = structlog.get_logger()
router = APIRouter(prefix="/selects", tags=["selects"])

MAX_MOMENTS = 300
MAX_SEARCH_RESULTS = 60
Kind = Literal["speech", "visual", "tag", "name"]


class SelectsError(ValueError):
    """The request cannot become a selects reel; the message says why."""


class MomentIn(BaseModel):
    """One moment to select. Give `at_s` (where the hit is) and FrameFound
    takes the sentence being said there, or the shot on screen; or give
    `in_s` and `out_s` together to choose the range yourself. The answer
    says what was taken for each."""

    id: str = Field(description="Asset id")
    at_s: float | None = Field(
        default=None,
        ge=0,
        description="The hit, seconds into the source, before the clip's end. With in_s and "
        "out_s: where the marker goes, inside that range",
    )
    in_s: float | None = Field(
        default=None, ge=0, description="Start of a range you choose. Give out_s with it"
    )
    out_s: float | None = Field(
        default=None, ge=0, description="End of that range. Give in_s with it"
    )
    kind: Kind | None = Field(
        default=None,
        description="speech: the whole sentence being said at at_s; visual/tag/name: the shot "
        "around at_s. Omitted: speech if words were said at at_s, else the shot.",
    )
    reason: str = Field(default="", max_length=500, description="Becomes the marker comment")


TITLE_MAX = 120


def short_title(raw: str, limit: int = TITLE_MAX) -> str:
    """A title that fits: cut at the last word before `limit`, with an
    ellipsis. The search page titles a reel with its query, which may be
    longer than a bin name should be."""
    text = " ".join(raw.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    head = cut.rsplit(" ", 1)[0] if " " in cut else cut
    return head.rstrip(" ,;:-–") + "…"


class SelectsRequest(BaseModel):
    title: str = Field(default="FrameFound", max_length=TITLE_MAX)
    profile: str = Field(default="", max_length=100)
    query: str = Field(default="", max_length=200)
    library_id: uuid.UUID | None = None
    moments: list[MomentIn] = Field(default_factory=list, max_length=MAX_MOMENTS)
    handles_s: float = Field(default=nle.DEFAULT_HANDLES_S, ge=0, le=10)
    max_moment_s: float = Field(default=nle.DEFAULT_MAX_PICTURE_S, ge=1, le=120)
    max_speech_s: float = Field(default=nle.DEFAULT_MAX_SPEECH_S, ge=2, le=120)
    still_s: float = Field(default=nle.DEFAULT_STILL_S, ge=0.5, le=60)
    order: nle.Order = "rank"
    limit: int = Field(default=25, ge=1, le=MAX_SEARCH_RESULTS)

    @field_validator("title", mode="before")
    @classmethod
    def _fit_title(cls, value: Any) -> Any:
        return short_title(value) if isinstance(value, str) else value


class MarkerOut(BaseModel):
    """One moment in a select, and its marker: what was asked for and what
    was taken for it, so the two can be compared without opening the XML."""

    at_s: float = Field(
        description="The time asked for, seconds into the source, as it was sent (a range "
        "given without one: its in_s; a photo: 0). A search hit that the query placed on a "
        "sentence keeps its own time, the start of its transcript line, which can be before in_s"
    )
    in_s: float = Field(description="Where what was taken for it starts, before handles")
    out_s: float = Field(description="Where it ends, before handles")
    marker_s: float = Field(
        description="Where its marker sits: the start of the sentence, or the frame asked for"
    )
    took: nle.Took = Field(
        description="sentence: the one being said at at_s; shot: the one on screen at at_s; "
        "range: the in_s/out_s given; photo: a still, held"
    )
    reason: str = Field(description="The marker's comment")
    said: str | None = Field(default=None, description="For a sentence: its words")


class SelectOut(BaseModel):
    """One piece of the Selects sequence. `in_s`/`out_s` are what it holds
    before handles; `at_s` is the time asked for (its first moment's, when
    several moments of one clip were close enough to become one piece)."""

    name: str
    filename: str
    at_s: float = Field(
        description="The time asked for, as it was sent. It lies within in_s..out_s, with two "
        "exceptions, both before in_s. A time in the second of silence before a sentence takes "
        "that sentence, and so does a time up to 0.05 s before its start, so a rounded time is "
        "safe. A search hit that the query placed on a sentence keeps the time of its "
        "transcript line"
    )
    in_s: float
    out_s: float
    reason: str
    markers: list[MarkerOut] = Field(
        default_factory=list,
        description="One per moment in this select, in the order they are marked",
    )


class SelectsResult(BaseModel):
    title: str
    filename: str
    profile: str | None
    xml: str = Field(description="FCP7 XML: save as .xml and import into Premiere (or Resolve)")
    selects: list[SelectOut]
    clips: int
    duration_s: float
    unmapped: list[str] = Field(description="No path for this profile: they will import offline")
    offline: list[str] = Field(description="Not on the share now: left out")
    note: str


# --- choosing moments from a search -----------------------------------------------


async def moments_from_search(
    db: AsyncSession, query: str, library_id: uuid.UUID | None, limit: int
) -> list[MomentIn]:
    """The fused search's hits as moments, best first.

    A clip found by what was said gives every matching sentence; one found by
    what it shows gives the best frame's shot; a tag or a name with no frame
    gives the clip's opening shot. Audio-only files are not offered: a select
    is a picture on V1.
    """
    from framefound.api.v1.search import run_search

    found = await run_search(db, query, library_id, min(limit, MAX_SEARCH_RESULTS))
    spoken: dict[uuid.UUID, list[Any]] = {}
    for segment in found.transcript_hits:
        spoken.setdefault(segment.asset_id, []).append(segment)
    moments: list[MomentIn] = []
    for result in found.results:
        if result.media_type == "audio":
            continue
        aid = str(result.asset_id)
        if "transcript" in result.reasons and result.media_type == "video":
            for segment in spoken.get(result.asset_id, []):
                moments.append(MomentIn(id=aid, at_s=segment.start_ms / 1000, kind="speech"))
        elif "visual" in result.reasons:
            moments.append(
                MomentIn(
                    id=aid,
                    at_s=(result.frame_ms or 0) / 1000,
                    kind="visual",
                    reason=f"visual: {query}",
                )
            )
        elif "caption" in result.reasons:
            # The fused moment is the middle of the shot whose caption
            # matched. Without this branch a clip found by its caption alone
            # landed at 0 s labelled as a file-name match.
            moments.append(
                MomentIn(
                    id=aid,
                    at_s=(result.ts_ms or 0) / 1000,
                    kind="visual",
                    reason=f"AI caption: {query}",
                )
            )
        elif result.tag:
            at = (result.frame_ms or 0) / 1000
            moments.append(MomentIn(id=aid, at_s=at, kind="tag", reason=f"tag: {result.tag}"))
        else:
            moments.append(MomentIn(id=aid, at_s=0.0, kind="name", reason=f"name: {query}"))
    return moments


def _query_said(query: str) -> list[str]:
    """The words of a query to look for in a sentence: the ones the
    transcript search itself goes by."""
    from framefound.api.v1.search import _STOPWORDS, _query_words

    return [w for w in _query_words(query) if len(w) >= 3 and w not in _STOPWORDS]


def _said_at(heard: nle.Segment, words: list[str]) -> list[float]:
    """Where in a transcript hit the query was said: the start of each of
    its sentences that holds one of the query's words. When none holds a
    word as it was typed (the search matched another form of it), every
    sentence of the hit, which is the whole segment as before."""
    pieces = nle.sentences([heard])
    matching = [p for p in pieces if any(w in p.text.lower() for w in words)]
    return [piece.start_s for piece in matching or pieces]


def _most_said_at(heard: nle.Segment, words: list[str]) -> float:
    """The one time to give for a transcript hit, where only one can be
    given (a search answer's line): the start of its sentence that holds
    the most of the query's words, the earlier one when two hold as many.
    When none holds a word as it was typed, that is the hit's own start."""
    pieces = nle.sentences([heard])
    return max(pieces, key=lambda p: sum(w in p.text.lower() for w in words)).start_s


def _placed(
    wanted: MomentIn, heard: list[nle.Segment], words: list[str]
) -> list[tuple[MomentIn, float | None]]:
    """A search hit, put on the sentence that says the query. Each moment
    comes back with the time that was sent for it.

    A hit's time is the start of the transcript segment that matched: it is
    what the search page sends. A segment can hold two sentences, and its
    start is in the first, which is not always the one that matched. So a
    spoken moment at a segment's start, in a request that carries the
    query, becomes a moment at each of that segment's sentences that say
    it. A start is told the way `nle.spoken_at` tells one
    (`nle.starting_at`), so a time that was rounded to a tenth of a second
    is placed too. Only a time within half a millisecond of the start was,
    and a search answer printed its times to a tenth.

    Two kinds of moment are left alone. A time inside a segment means the
    sentence being said then. And a moment that carries its own reason was
    chosen by whoever wrote the reason: a query beside it is there to label
    the visual moments, and it moved the spoken one to another sentence, or
    made it two. The search page and `moments_from_search` send a spoken
    hit with no reason.

    The time that was sent is kept because the answer gives it as the time
    asked for. The answer gave the time the hit had been moved to.
    """
    sent = wanted.at_s
    ranged = wanted.in_s is not None and wanted.out_s is not None
    speech = wanted.kind in ("speech", None)
    if not words or sent is None or wanted.reason or ranged or not speech:
        return [(wanted, sent)]
    start = nle.starting_at(heard, sent)
    if start is None:
        return [(wanted, sent)]
    return [(wanted.model_copy(update={"at_s": at}), sent) for at in _said_at(heard[start], words)]


# --- building --------------------------------------------------------------------


@dataclass
class _Loaded:
    asset: Asset
    library: Library


@dataclass
class _Spoken:
    """One clip's transcript a sentence at a time (`nle.sentences`), and the
    names said in it (`nle.names_said`), worked out once for the clip."""

    sentences: list[nle.Segment]
    names: frozenset[str]


async def _load(db: AsyncSession, ids: list[str]) -> dict[str, _Loaded]:
    parsed: dict[str, uuid.UUID] = {}
    for raw in ids:
        try:
            parsed[raw] = uuid.UUID(raw)
        except ValueError as exc:
            raise SelectsError(f"{raw!r} is not an asset id") from exc
    rows = (
        await db.execute(
            select(Asset, Library)
            .join(Library, Library.id == Asset.library_id)
            .where(Asset.id.in_(set(parsed.values())))
        )
    ).all()
    by_id = {asset.id: _Loaded(asset, library) for asset, library in rows}
    missing = [raw for raw, aid in parsed.items() if aid not in by_id]
    if missing:
        raise SelectsError(f"No such asset: {', '.join(missing[:5])}")
    # A paired editing proxy never appears: its original does, at the same
    # moment — they are the same timeline.
    originals = {
        loaded.asset.proxy_of_id
        for loaded in by_id.values()
        if loaded.asset.proxy_of_id is not None and loaded.asset.proxy_of_id not in by_id
    }
    if originals:
        for asset, library in (
            await db.execute(
                select(Asset, Library)
                .join(Library, Library.id == Asset.library_id)
                .where(Asset.id.in_(originals))
            )
        ).all():
            by_id[asset.id] = _Loaded(asset, library)
    out: dict[str, _Loaded] = {}
    for raw, aid in parsed.items():
        loaded = by_id[aid]
        if loaded.asset.proxy_of_id is not None and loaded.asset.proxy_of_id in by_id:
            loaded = by_id[loaded.asset.proxy_of_id]
        out[raw] = loaded
    return out


async def _segments(
    db: AsyncSession, asset_ids: set[uuid.UUID]
) -> dict[uuid.UUID, list[nle.Segment]]:
    if not asset_ids:
        return {}
    rows = (
        await db.execute(
            select(Transcript.asset_id, TranscriptSegment)
            .join(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
            .where(Transcript.asset_id.in_(asset_ids))
            .order_by(Transcript.asset_id, TranscriptSegment.start_ms)
        )
    ).all()
    out: dict[uuid.UUID, list[nle.Segment]] = {}
    for asset_id, seg in rows:
        out.setdefault(asset_id, []).append(
            nle.Segment(
                seg.start_ms / 1000,
                seg.end_ms / 1000,
                seg.text,
                None if seg.cut_in_ms is None else seg.cut_in_ms / 1000,
                None if seg.cut_out_ms is None else seg.cut_out_ms / 1000,
                _word_times(seg.words),
            )
        )
    return out


def _word_times(words: list[list[Any]] | None) -> list[tuple[float, float]] | None:
    """A segment's stored words as (start, end) in seconds; None where it
    has none or they are not as the transcriber writes them."""
    try:
        return [(float(w[0]) / 1000, float(w[1]) / 1000) for w in words or []] or None
    except (IndexError, TypeError, ValueError):
        return None


# How far either side of an asked-for moment the sound is read to find the
# gaps between its words, the first time that stretch of a clip is used.
AROUND_MOMENT_S = 60.0


async def _cut_points_near(db: AsyncSession, usable: list[tuple[int, MomentIn, Asset]]) -> None:
    """Work out, and keep, the cut points of the speech around each moment
    asked for in a video, where nobody has yet (nle/levels.py)."""
    spans: dict[uuid.UUID, tuple[float, float]] = {}
    for _, moment, asset in usable:
        if asset.media_type != "video":
            continue
        times = [t for t in (moment.in_s, moment.at_s, moment.out_s) if t is not None] or [0.0]
        first, last = spans.get(asset.id, (min(times), max(times)))
        spans[asset.id] = (min(first, *times), max(last, *times))
    await levels.heard(
        db, {aid: (a - AROUND_MOMENT_S, b + AROUND_MOMENT_S) for aid, (a, b) in spans.items()}
    )


async def _scenes(
    db: AsyncSession, assets: dict[uuid.UUID, Asset]
) -> dict[uuid.UUID, tuple[list[tuple[float, float]], bool]]:
    if not assets:
        return {}
    rows = (
        await db.execute(
            select(Frame.asset_id, Frame.ts_ms, Frame.scene_number)
            .where(Frame.asset_id.in_(set(assets)))
            .order_by(Frame.asset_id, Frame.ts_ms)
        )
    ).all()
    sampled: dict[uuid.UUID, list[tuple[int, int | None]]] = {aid: [] for aid in assets}
    for asset_id, ts_ms, scene in rows:
        sampled[asset_id].append((int(ts_ms), scene))
    out = {}
    for asset_id, frames in sampled.items():
        groups, detected = nle.scene_groups(frames)
        out[asset_id] = (nle.scene_ranges(groups, assets[asset_id].duration_s), detected)
    return out


def _clip(asset: Asset, path: str) -> Clip:
    """The asset as the writer needs it; a photograph has no length or rate."""
    still = asset.media_type == "image"
    return Clip(
        name=asset.filename,
        path=path,
        duration_s=None if still else asset.duration_s,
        fps=None if still else asset.fps,
        width=asset.width,
        height=asset.height,
        has_audio=not still and asset.audio_codec is not None,
        frame_count=None if still else asset.frame_count,
    )


async def _levels(
    db: AsyncSession,
    final: list[nle.Moment],
    by_id: Mapping[str, Asset],
    library_of: Mapping[uuid.UUID, Library],
) -> list[float | None]:
    """The level for each select: what brings the speech in it to its
    library's dialogue loudness, None where it is not dialogue or the
    library sets no level. The moment itself decides whether it is
    dialogue; the handles either side are not counted against it."""
    spans: dict[uuid.UUID, tuple[float, float]] = {}
    for moment in final:
        asset = by_id[moment.asset_id]
        if asset.media_type != "video" or library_of[asset.id].dialogue_lufs is None:
            continue
        first, last = spans.get(asset.id, (moment.in_s, moment.out_s))
        spans[asset.id] = (min(first, moment.in_s), max(last, moment.out_s))
    heard = await levels.heard(db, spans)
    gains: list[float | None] = []
    for moment in final:
        asset = by_id[moment.asset_id]
        measured = loudness.of_piece(heard.get(asset.id, []), moment.in_s, moment.out_s)
        gains.append(loudness.gain_db(measured, library_of[asset.id].dialogue_lufs))
    return gains


def _when(asset: Asset) -> datetime | None:
    """For ordering by capture: the camera's clock, else the shoot folder's date."""
    if asset.captured_at is not None:
        stamp = asset.captured_at
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
    day = nle.shoot_date(asset.relative_path)
    if day and len(day) == 10:
        return datetime.fromisoformat(day).replace(tzinfo=UTC)
    return None


async def assemble(db: AsyncSession, request: SelectsRequest) -> SelectsResult:
    """The whole hand-off: moments (given, or found by `query`), resolved to
    ranges, merged, ordered, named and written as one FCP7 document."""
    from framefound.api.v1.panel import _profiles, _translate_for

    wanted = list(request.moments)
    found_here = not wanted
    if not wanted:
        if not request.query.strip():
            raise SelectsError("Give moments to select, or a query to find them")
        wanted = await moments_from_search(
            db, request.query.strip(), request.library_id, request.limit
        )
        if not wanted:
            raise SelectsError(f"Nothing in the catalogue matched {request.query.strip()!r}")
    loaded = await _load(db, [m.id for m in wanted])

    offline: list[str] = []
    audio: list[str] = []
    usable: list[tuple[int, MomentIn, Asset]] = []
    for rank, moment in enumerate(wanted):
        asset = loaded[moment.id].asset
        if asset.availability != "online":
            if asset.filename not in offline:
                offline.append(asset.filename)
            continue
        if asset.media_type == "audio":
            if asset.filename not in audio:
                audio.append(asset.filename)
            continue
        usable.append((rank, moment, asset))
    if not usable:
        raise SelectsError(
            "None of those can be selected: "
            + (
                "; ".join(
                    x for x in (_listed("offline", offline), _listed("audio only", audio)) if x
                )
            )
        )

    videos = {asset.id: asset for _, _, asset in usable if asset.media_type == "video"}
    await _cut_points_near(db, usable)
    heard = await _segments(db, set(videos))
    spoken: dict[uuid.UUID, _Spoken] = {}
    for asset_id, lines in heard.items():
        pieces = nle.sentences(lines)
        spoken[asset_id] = _Spoken(pieces, nle.names_said(pieces))
    scenes = await _scenes(db, videos)
    words = _query_said(request.query)

    moments: list[nle.Moment] = []
    past_picture: list[str] = []
    for rank, wanted_moment, asset in usable:
        for placed, sent_s in _placed(wanted_moment, heard.get(asset.id, []), words):
            try:
                moments.append(_resolve(rank, placed, sent_s, asset, spoken, scenes, request))
            except SelectsError:
                # A time the caller gave is the caller's to correct. One the
                # search found (speech after the picture has ended) is left
                # out and said, and the rest of the reel is still built.
                if not found_here:
                    raise
                if asset.filename not in past_picture:
                    past_picture.append(asset.filename)
    if not moments:
        raise SelectsError(
            f"Everything that matched {request.query.strip()!r} is after the end of its "
            f"clip's picture ({', '.join(past_picture[:5])}). Try other words, or give "
            "moments with times inside the clips."
        )

    merged = nle.merge(moments, request.handles_s)
    by_id = {str(asset.id): asset for _, _, asset in usable}
    library_of = {item.asset.id: item.library for item in loaded.values()}
    final = nle.ordered(merged, request.order, lambda aid: _when(by_id[aid]))

    profiles = await _profiles(db, request.profile)
    sources: dict[str, nle.Source] = {}
    unmapped: list[str] = []
    for aid in dict.fromkeys(m.asset_id for m in final):
        asset = by_id[aid]
        library = library_of[asset.id]
        path = _translate_for(asset, profiles) if profiles else None
        if path is None:
            path = f"{library.root_path.rstrip('/')}/{asset.relative_path}"
            unmapped.append(asset.filename)
        sources[aid] = nle.Source(
            asset_id=aid,
            clip=_clip(asset, path),
            relative_path=asset.relative_path,
            captured_at=asset.captured_at,
            is_still=asset.media_type == "image",
        )

    title = request.title.strip() or "FrameFound"
    gains = await _levels(db, final, by_id, library_of)
    xml = nle.build_selects_xml(title, final, sources, handles_s=request.handles_s, gains=gains)
    selects = [
        SelectOut(
            name=nle.select_name(
                by_id[m.asset_id].relative_path, by_id[m.asset_id].captured_at, m.reason
            ),
            filename=by_id[m.asset_id].filename,
            at_s=_asked(m),
            in_s=round(m.in_s, 3),
            out_s=round(m.out_s, 3),
            reason=m.reason,
            markers=[
                MarkerOut(
                    at_s=_asked(part),
                    in_s=round(part.in_s, 3),
                    out_s=round(part.out_s, 3),
                    marker_s=round(part.at_s, 3),
                    took=part.took,
                    reason=part.reason,
                    said=part.said,
                )
                for part in m.parts or [m]
            ],
        )
        for m in final
    ]
    total = sum(m.out_s - m.in_s for m in final)
    note = (
        f"{len(final)} selects from {len(sources)} clips, {total:.1f}s before handles "
        f"({request.handles_s:g}s each side)."
    )
    marked = sum(len(m.parts or [m]) for m in final)
    if marked > len(final):
        note += (
            f" {marked} markers: moments of one clip that would overlap share a select, "
            "and each has its own marker."
        )
    note += levels.summary(
        gains,
        {
            target
            for m, gain in zip(final, gains, strict=True)
            if gain is not None
            and (target := library_of[by_id[m.asset_id].id].dialogue_lufs) is not None
        },
    )
    if past_picture:
        note += (
            f" Left out: matches after the end of the picture in {', '.join(past_picture[:10])}."
        )
    if unmapped:
        note += (
            f" {len(unmapped)} file(s) have no path for "
            + (
                f"profile {request.profile.strip()!r}"
                if request.profile.strip()
                else "any profile (none given)"
            )
            + ": they carry the server's path and will import offline until relinked — "
            + ", ".join(unmapped[:10])
            + "."
        )
    if offline:
        note += f" Left out, not on the share now: {', '.join(offline[:10])}."
    if audio:
        note += f" Left out, audio only: {', '.join(audio[:10])}."
    log.info(
        "selects.built", selects=len(final), clips=len(sources), profile=request.profile or "none"
    )
    return SelectsResult(
        title=title,
        filename=nle.safe_filename(title),
        profile=request.profile.strip() or None,
        xml=xml,
        selects=selects,
        clips=len(sources),
        duration_s=round(total, 3),
        unmapped=unmapped,
        offline=offline,
        note=note,
    )


def _listed(what: str, names: list[str]) -> str:
    return f"{what}: {', '.join(names[:10])}" if names else ""


def _asked(moment: nle.Moment) -> float:
    """The time a moment was asked for at, or where its marker is when it
    was asked for as a range."""
    return round(moment.at_s if moment.asked_s is None else moment.asked_s, 3)


def _resolve(
    rank: int,
    wanted: MomentIn,
    sent_s: float | None,
    asset: Asset,
    spoken: dict[uuid.UUID, _Spoken],
    scenes: dict[uuid.UUID, tuple[list[tuple[float, float]], bool]],
    request: SelectsRequest,
) -> nle.Moment:
    """One asked-for moment as a range of its clip. `sent_s` is the time
    that was sent for it, which is `wanted.at_s` unless the moment is a
    search hit that `_placed` put on a sentence.

    A moment that cannot be honoured is refused. It used to be accepted,
    and the answer then named a time or a range the XML did not hold: a
    time past the end of the clip, a marker outside the range given, and
    `in_s` alone, which was ignored and gave the clip's opening line.
    """
    aid = str(asset.id)
    if asset.media_type == "image":
        return nle.Moment(
            aid, 0.0, request.still_s, wanted.reason or "photo", rank, is_still=True, took="photo"
        )
    # Where the picture ends, so the range reported is the range written.
    duration = picture_end_s(_clip(asset, ""))
    if (wanted.in_s is None) != (wanted.out_s is None):
        given, missing = ("in_s", "out_s") if wanted.out_s is None else ("out_s", "in_s")
        raise SelectsError(
            f"{asset.filename}: {given} ({getattr(wanted, given):g}) was given without {missing}. "
            "Give both to choose the range, or give at_s alone to take the sentence or the "
            "shot at that time."
        )
    if wanted.in_s is not None and wanted.out_s is not None:
        out_s = min(wanted.out_s, duration) if duration else wanted.out_s
        if out_s <= wanted.in_s:
            raise SelectsError(
                f"{asset.filename}: out_s ({out_s:g}) must be after in_s ({wanted.in_s:g})"
                + (f"; the clip is {duration:g}s long" if duration else "")
            )
        at = wanted.at_s if wanted.at_s is not None else wanted.in_s
        if not wanted.in_s <= at <= out_s:
            raise SelectsError(
                f"{asset.filename}: at_s ({at:g}) is outside the range given, "
                f"{wanted.in_s:g} to {out_s:g}s"
                + (f" (the clip ends at {duration:g}s)" if out_s < wanted.out_s else "")
                + ". Give an at_s inside the range, or leave at_s out and the marker goes at in_s."
            )
        return nle.Moment(
            aid,
            wanted.in_s,
            out_s,
            wanted.reason or "selected",
            rank,
            at_s=at,
            asked_s=sent_s,
            took="range",
        )

    at_s = wanted.at_s or 0.0
    # Only where the length is known: a clip without one takes any time.
    if duration and at_s >= duration:
        raise SelectsError(
            f"{asset.filename}: at_s ({at_s:g}) is at or past the end of the clip, which is "
            f"{duration:g}s long. Give a time before that, inside the clip."
        )
    asked = at_s if sent_s is None else sent_s
    heard = spoken.get(asset.id)
    sentences = heard.sentences if heard else []
    hit = nle.spoken_at(sentences, at_s) if wanted.kind in ("speech", None) else None
    if hit is not None:
        names = heard.names if heard else None
        start, end, text = nle.speech_span(sentences, hit, request.max_speech_s, at_s, names)
        if duration and start < duration:
            end = min(end, duration)
        return nle.Moment(
            aid,
            start,
            end,
            wanted.reason or text or "speech",
            rank,
            at_s=start,
            asked_s=asked,
            took="sentence",
            said=text,
        )

    ranges, detected = scenes.get(asset.id, ([], False))
    start, end = nle.picture_span(at_s, ranges, detected, duration, request.max_moment_s)
    if end <= start:  # a clip of unknown length, hit at its very end
        end = start + min(request.max_moment_s, 2 * nle.NO_SCENES_HALF_S)
    default = {
        "visual": f"visual: {request.query.strip()}" if request.query.strip() else "visual",
        "tag": "tag",
        "name": "name",
        "speech": "speech",
    }.get(wanted.kind or "visual", "visual")
    return nle.Moment(
        aid, start, end, wanted.reason or default, rank, at_s=at_s, asked_s=asked, took="shot"
    )


# --- the web endpoint ----------------------------------------------------------------


@router.post("", response_model=SelectsResult)
async def send_selects(body: SelectsRequest, _user: CurrentUser, db: DbDep) -> SelectsResult:
    """Selects for Premiere from the web search page's chosen rows (or a query)."""
    try:
        return await assemble(db, body)
    except SelectsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
