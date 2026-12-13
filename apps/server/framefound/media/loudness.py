"""How loud the speech in a clip is, and the level that brings it to a target.

A cut made of interviews shot on different days plays at different levels:
on 10 December the new bites read about -18 LUFS where the ones already in
the piece sat near -22, and each had to be matched by hand. So every
transcript segment keeps its own loudness, and the builders set a level on
each dialogue piece that brings it to the library's target.

The measure is ITU-R BS.1770 integrated loudness, taken from ffmpeg's
`ebur128` meter: a 400 ms reading every 100 ms, gated as the standard says
(nothing under -70 LUFS, then nothing more than 10 LU under the mean of what
is left), so the pause between two sentences does not pull a segment down.

Nothing here opens a file or a database; processing/ffmpeg.py runs the meter
and nle/levels.py puts the numbers where they are kept.
"""

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# One reading of the meter covers this much sound, and a new one is taken
# every STEP_S.
WINDOW_S = 0.4
STEP_S = 0.1
ABSOLUTE_GATE = -70.0
RELATIVE_GATE = 10.0
# What Premiere's clip level goes up to (+12 dB), and the most a piece is
# turned down. A piece that asks for more than this is not levelled to the
# target; it gets as far as the limit and the answer says so.
MOST_UP_DB = 12.0
MOST_DOWN_DB = -24.0
# A piece is dialogue when speech fills at least this share of it.
DIALOGUE_SHARE = 0.5
# Closer than this to the target is left alone: nobody hears half a decibel,
# and a timeline full of 0.2 dB adjustments is noise to the editor.
NEAR_ENOUGH_DB = 0.5

_TIME = re.compile(r"pts_time:\s*(-?[0-9.]+)")
_VALUE = re.compile(r"lavfi\.r128\.M=\s*(-?[0-9.]+|-?inf|nan)")


@dataclass(frozen=True)
class Reading:
    """The meter at one moment: the loudness of the WINDOW_S ending at `end_s`."""

    end_s: float
    lufs: float


def readings(printed: str, offset_s: float = 0.0) -> list[Reading]:
    """What `ametadata=mode=print` wrote, as readings on the clip's own clock.

    The meter stamps a reading with the start of its last 100 ms, so the
    window it covers ends STEP_S later. `offset_s` is where in the clip the
    measured stretch began.
    """
    out: list[Reading] = []
    at: float | None = None
    for line in printed.splitlines():
        time = _TIME.search(line)
        if time:
            at = float(time.group(1))
            continue
        value = _VALUE.search(line)
        if value is None or at is None:
            continue
        try:
            lufs = float(value.group(1))
        except ValueError:
            continue
        if math.isfinite(lufs):
            out.append(Reading(round(at + STEP_S + offset_s, 3), lufs))
        at = None
    return out


def _mean(values: Iterable[float]) -> float | None:
    """The mean of loudness values as energy, back in LUFS."""
    powers = [10 ** (v / 10) for v in values]
    if not powers:
        return None
    return 10 * math.log10(sum(powers) / len(powers))


def integrated(values: Sequence[float]) -> float | None:
    """BS.1770 integrated loudness of the meter's readings; None for silence."""
    heard = [v for v in values if v > ABSOLUTE_GATE]
    level = _mean(heard)
    if level is None:
        return None
    return _mean(v for v in heard if v > level - RELATIVE_GATE)


def of_span(meter: Sequence[Reading], start_s: float, end_s: float) -> float | None:
    """The loudness of the clip from `start_s` to `end_s`.

    Only readings that lie wholly inside the span count, so the sentence
    before does not colour this one. A span shorter than one reading takes
    the readings centred in it instead.
    """
    edge = 1e-6
    inside = [
        r.lufs for r in meter if r.end_s - WINDOW_S >= start_s - edge and r.end_s <= end_s + edge
    ]
    if not inside:
        inside = [r.lufs for r in meter if start_s - edge <= r.end_s - WINDOW_S / 2 <= end_s + edge]
    level = integrated(inside)
    return None if level is None else round(level, 2)


@dataclass(frozen=True)
class Heard:
    """One transcript segment, how loud it is (None: not measured) and
    where to cut into and out of it (None: not worked out; media/cutpoints.py)."""

    start_s: float
    end_s: float
    lufs: float | None
    in_s: float | None = None
    out_s: float | None = None


def of_piece(segments: Sequence[Heard], in_s: float, out_s: float) -> float | None:
    """How loud the speech between `in_s` and `out_s` is, or None when the
    piece is not dialogue: speech fills less than DIALOGUE_SHARE of it, or
    none of that speech has been measured.

    Each segment counts for as long as it is in the piece.
    """
    length = out_s - in_s
    if length <= 0:
        return None
    spoken = 0.0
    power = 0.0
    weight = 0.0
    for seg in segments:
        overlap = min(seg.end_s, out_s) - max(seg.start_s, in_s)
        if overlap <= 0:
            continue
        spoken += overlap
        if seg.lufs is not None:
            power += overlap * 10 ** (seg.lufs / 10)
            weight += overlap
    if spoken < DIALOGUE_SHARE * length or weight <= 0:
        return None
    return 10 * math.log10(power / weight)


def gain_db(measured: float | None, target: float | None) -> float | None:
    """The level change that brings `measured` to `target`, within what a
    clip's level can do; None when there is nothing to change."""
    if measured is None or target is None:
        return None
    gain = max(MOST_DOWN_DB, min(MOST_UP_DB, target - measured))
    if abs(gain) < NEAR_ENOUGH_DB:
        return None
    return round(gain, 1)


def check_target(value: float) -> float:
    """A library's dialogue target, refused when it is not a loudness anyone
    mixes to (ValueError carries the reason)."""
    if not math.isfinite(value) or not -40.0 <= value <= -8.0:
        raise ValueError("The dialogue level is in LUFS, from -40 to -8 (for example -22)")
    return round(value, 1)
