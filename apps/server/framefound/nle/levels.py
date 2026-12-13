"""The level each dialogue piece of a timeline is given.

media/loudness.py does the arithmetic; this reads the segments' loudness out
of the catalogue and, for a stretch nobody has measured yet (a transcript
older than the measure), reads the meter over the proxy there and then and
keeps the answer. So an old interview is levelled the first time it is cut,
with nothing to run beforehand.
"""

import asyncio
import uuid
from collections.abc import Mapping
from pathlib import Path

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from framefound.config import get_settings
from framefound.db.models import Transcript, TranscriptSegment
from framefound.media import cutpoints, loudness

log = structlog.get_logger()

# Sound read either side of what is asked for, so the first and last
# segments have whole readings behind them.
MARGIN_S = 0.5
WHOLE = (0.0, float("inf"))


def _proxy(asset_id: uuid.UUID) -> Path | None:
    from framefound.processing import shots

    proxy = shots.proxy_path(get_settings().data_dir, asset_id)
    return proxy if proxy.is_file() else None


def _meter(asset_id: uuid.UUID, start_s: float, end_s: float) -> list[loudness.Reading] | None:
    """The meter's readings over that stretch of the asset's proxy; None when
    there is no proxy on this machine or its sound cannot be read."""
    from framefound.processing import ffmpeg

    proxy = _proxy(asset_id)
    if proxy is None:
        return None
    try:
        printed = ffmpeg.loudness_meter(proxy, start_s, end_s - start_s)
    except ffmpeg.FfmpegError:
        return None
    return loudness.readings(printed, start_s)


def _envelope(asset_id: uuid.UUID, start_s: float, end_s: float) -> cutpoints.Envelope | None:
    """The level of the proxy's sound every 20 ms over that stretch; None
    as for `_meter`."""
    from framefound.processing import ffmpeg

    proxy = _proxy(asset_id)
    if proxy is None:
        return None
    try:
        printed = ffmpeg.level_envelope(proxy, start_s, end_s - start_s)
    except ffmpeg.FfmpegError:
        return None
    return cutpoints.envelope(printed, start_s)


def _spoken(seg: TranscriptSegment) -> tuple[float, float]:
    """When the segment's first word starts and its last ends: its word
    times where it has them, its own start and end where it does not."""
    words = seg.words or []
    try:
        return float(words[0][0]) / 1000, float(words[-1][1]) / 1000
    except (IndexError, TypeError, ValueError):
        return seg.start_ms / 1000, seg.end_ms / 1000


async def heard(
    db: AsyncSession,
    spans: Mapping[uuid.UUID, tuple[float, float]],
    *,
    measure: bool = True,
) -> dict[uuid.UUID, list[loudness.Heard]]:
    """Each asset's transcript segments with their loudness and cut points.

    `spans` gives, per asset, the stretch (seconds) that is about to be
    used; segments in it that lack either are measured and kept, in two
    passes over the proxy's sound per asset (the loudness meter, then the
    level every 20 ms). A failure to measure is logged and the segments
    come back unmeasured: a timeline is still built, at the levels the
    clips were recorded at and the times the transcript gives. A failure
    to keep a measurement loses only the keeping.
    """
    if not spans:
        return {}
    rows = (
        await db.execute(
            select(Transcript.asset_id, TranscriptSegment)
            .join(TranscriptSegment, TranscriptSegment.transcript_id == Transcript.id)
            .where(Transcript.asset_id.in_(set(spans)))
            .order_by(Transcript.asset_id, TranscriptSegment.start_ms)
        )
    ).all()
    by_asset: dict[uuid.UUID, list[TranscriptSegment]] = {}
    for asset_id, seg in rows:
        by_asset.setdefault(asset_id, []).append(seg)

    measured: dict[uuid.UUID, dict[str, float | int]] = {}  # segment id -> what to keep
    for asset_id, segments in by_asset.items():
        if not measure:
            break
        first_s, last_s = spans[asset_id]
        missing = [
            (index, seg)
            for index, seg in enumerate(segments)
            if (seg.loudness_lufs is None or seg.cut_in_ms is None)
            and seg.end_ms / 1000 > first_s
            and seg.start_ms / 1000 < last_s
            and seg.end_ms > seg.start_ms
        ]
        if not missing:
            continue
        start_s = max(0.0, missing[0][1].start_ms / 1000 - MARGIN_S)
        end_s = max(seg.end_ms for _, seg in missing) / 1000 + MARGIN_S
        if any(seg.loudness_lufs is None for _, seg in missing):
            meter = await asyncio.to_thread(_meter, asset_id, start_s, end_s)
            for _, seg in missing:
                if meter and seg.loudness_lufs is None:
                    level = loudness.of_span(meter, seg.start_ms / 1000, seg.end_ms / 1000)
                    if level is not None:
                        measured.setdefault(seg.id, {})["loudness_lufs"] = level
        if any(seg.cut_in_ms is None for _, seg in missing):
            # Far enough either side for the background to be judged.
            around = cutpoints.AROUND_S
            envelope = await asyncio.to_thread(
                _envelope, asset_id, max(0.0, start_s - around), end_s + around
            )
            for index, seg in missing:
                if envelope is None or seg.cut_in_ms is not None:
                    continue
                first, last = _spoken(seg)
                before = _spoken(segments[index - 1])[1] if index else None
                after = _spoken(segments[index + 1])[0] if index + 1 < len(segments) else None
                in_s, out_s = cutpoints.cut_points(first, last, before, after, envelope)
                kept = measured.setdefault(seg.id, {})
                kept["cut_in_ms"], kept["cut_out_ms"] = round(in_s * 1000), round(out_s * 1000)
        log.info("loudness.measured", asset_id=str(asset_id), segments=len(missing))
    if measured:
        await _keep(db, measured)
        # The caller's own rows say the same, without being marked changed:
        # what it reads next in this session is what was just measured.
        for segments in by_asset.values():
            for seg in segments:
                for name, value in measured.get(seg.id, {}).items():
                    set_committed_value(seg, name, value)
    return {
        asset_id: [
            loudness.Heard(
                seg.start_ms / 1000,
                seg.end_ms / 1000,
                seg.loudness_lufs,
                None if seg.cut_in_ms is None else seg.cut_in_ms / 1000,
                None if seg.cut_out_ms is None else seg.cut_out_ms / 1000,
            )
            for seg in segments
        ]
        for asset_id, segments in by_asset.items()
    }


async def _keep(db: AsyncSession, measured: Mapping[uuid.UUID, Mapping[str, float | int]]) -> None:
    """Write the measurements in a session of their own, on the caller's
    database. The caller's session is left exactly as it was: nothing of
    its own is committed early, and a write that fails (a lock, a full
    disk) rolls back only this one, where a rollback of the caller's would
    expire every row it holds and stop the timeline being built."""
    try:
        async with AsyncSession(db.bind, expire_on_commit=False) as own:
            for segment_id, values in measured.items():
                await own.execute(
                    update(TranscriptSegment)
                    .where(TranscriptSegment.id == segment_id)
                    .values(**values)
                )
            await own.commit()
    except Exception:
        log.warning("loudness.not_kept", segments=len(measured), exc_info=True)


async def measure_transcript(db: AsyncSession, asset_id: uuid.UUID) -> int:
    """Measure every segment of one asset's transcript that has no loudness
    yet. Returns how many have one afterwards."""
    found = await heard(db, {asset_id: WHOLE})
    return sum(1 for seg in found.get(asset_id, []) if seg.lufs is not None)


def summary(gains: list[float | None], targets: set[float]) -> str:
    """The sentence a builder's answer carries: how many pieces were given a
    level and to what. Empty when none was."""
    set_on = [g for g in gains if g is not None]
    if not set_on:
        return ""
    to = ", ".join(f"{t:g}" for t in sorted(targets, reverse=True))
    at_limit = sum(1 for g in set_on if g in (loudness.MOST_UP_DB, loudness.MOST_DOWN_DB))
    said = f" Dialogue levelled to {to} LUFS on {len(set_on)} of {len(gains)} pieces"
    said += (
        f" ({min(set_on):+g} to {max(set_on):+g} dB)"
        if len(set_on) > 1
        else (f" ({set_on[0]:+g} dB)")
    )
    if at_limit:
        said += f"; {at_limit} needed more than a clip's level allows and stopped at the limit"
    return said + "."
