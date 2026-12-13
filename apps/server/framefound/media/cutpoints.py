"""Where to cut into and out of a line of speech.

A transcript says when each word starts and ends, to about a tenth of a
second, and a cut made exactly there clips the breath before the first word
or the tail of the last. An editor puts the cut in the gap: a few frames
before the sound starts, a little longer after it ends, and never into the
neighbouring line.

Where the sound starts is read from its loudness over time (an RMS level
every 20 ms), not from a silence detector: on 10 December silencedetect
found no silence under outdoor wind and traffic, where the level of the
voice above the background was plain to see. So the measure here is
relative: speech is what stands RISE_DB above the quietest tenth of the
few seconds around it.

Nothing here opens a file; processing/ffmpeg.py reads the levels and
nle/levels.py keeps the answers on the transcript's segments.
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

STEP_S = 0.02
# Kept before the first sound and after the last: about four frames in, six
# out, at 30 a second. A cut is heard less on the way in than on the way out.
PRE_ROLL_S = 0.12
POST_ROLL_S = 0.2
# How far from where the transcript put a word its sound is looked for.
SEARCH_S = 0.3
# The stretch whose quietest tenth is the background.
AROUND_S = 3.0
RISE_DB = 8.0
# Speech must stay up (or down) this long to count: 60 ms, so a click or a
# plosive's gap does not move the cut.
HOLD_STEPS = 3

_TIME = re.compile(r"pts_time:\s*(-?[0-9.]+)")
_VALUE = re.compile(r"RMS_level=\s*(-?[0-9.]+|-?inf|nan)")
SILENT_DB = -120.0


@dataclass(frozen=True)
class Envelope:
    """The sound's level in dB, one value every STEP_S from `start_s`."""

    start_s: float
    db: tuple[float, ...]

    def index(self, at_s: float) -> int:
        return min(max(round((at_s - self.start_s) / STEP_S), 0), len(self.db) - 1)

    def time(self, index: int) -> float:
        return round(self.start_s + index * STEP_S, 3)


def envelope(printed: str, offset_s: float = 0.0) -> Envelope | None:
    """What `ametadata=mode=print` wrote for astats' RMS level, as an
    envelope on the clip's own clock; None when it wrote nothing."""
    levels: list[float] = []
    for line in printed.splitlines():
        value = _VALUE.search(line)
        if value is None:
            continue
        try:
            level = float(value.group(1))
        except ValueError:
            level = SILENT_DB
        levels.append(level if math.isfinite(level) else SILENT_DB)
    if not levels:
        return None
    first = _TIME.search(printed)
    start = float(first.group(1)) if first else 0.0
    return Envelope(round(start + offset_s, 3), tuple(levels))


def _threshold(env: Envelope, at_s: float) -> float | None:
    """The level speech is above near `at_s`; None where the sound there
    has no quiet part to stand above (a tone, a wall of noise)."""
    window = sorted(env.db[env.index(at_s - AROUND_S) : env.index(at_s + AROUND_S) + 1])
    if len(window) < 10:
        return None
    background = window[len(window) // 10]
    loud = window[(len(window) * 9) // 10]
    if loud - background < 2 * RISE_DB:
        return None
    return background + RISE_DB


def _holds(env: Envelope, index: int, level: float, loud: bool, step: int) -> bool:
    """Whether the sound is `loud` (or not) for HOLD_STEPS from `index`,
    going the way `step` points."""
    for n in range(HOLD_STEPS):
        at = index + n * step
        if not 0 <= at < len(env.db) or (env.db[at] >= level) != loud:
            return False
    return True


def onset(env: Envelope, word_s: float, earliest_s: float | None = None) -> float:
    """Where the sound of a word the transcript puts at `word_s` starts.

    If the voice is already up there, the start is back where it rose; if
    not, forward where it does. Never further than SEARCH_S either way, nor
    before `earliest_s` (the end of the line before). The transcript's own
    time stands where the sound cannot say.
    """
    level = _threshold(env, word_s)
    if level is None:
        return word_s
    low = env.index(max(word_s - SEARCH_S, earliest_s if earliest_s is not None else -1e9))
    high = env.index(word_s + SEARCH_S)
    at = env.index(word_s)
    if _holds(env, at, level, True, 1):
        while at > low and env.db[at - 1] >= level:
            at -= 1
        return env.time(at)
    for index in range(at, high + 1):
        if _holds(env, index, level, True, 1):
            return env.time(index)
    return word_s


def offset(env: Envelope, word_s: float, latest_s: float | None = None) -> float:
    """Where the sound of a word the transcript ends at `word_s` stops; the
    mirror of `onset`, bounded by `latest_s` (the start of the next line)."""
    level = _threshold(env, word_s)
    if level is None:
        return word_s
    low = env.index(word_s - SEARCH_S)
    high = env.index(min(word_s + SEARCH_S, latest_s if latest_s is not None else 1e9))
    at = env.index(word_s)
    if _holds(env, at, level, True, -1):
        while at < high and env.db[at + 1] >= level:
            at += 1
        return env.time(at + 1)
    for index in range(at, low - 1, -1):
        if _holds(env, index, level, True, -1):
            return env.time(index + 1)
    return word_s


def cut_points(
    first_s: float,
    last_s: float,
    before_s: float | None,
    after_s: float | None,
    env: Envelope | None = None,
) -> tuple[float, float]:
    """The in and out for a line whose first word starts at `first_s` and
    whose last ends at `last_s`. `before_s` is where the line before ends
    and `after_s` where the next begins (None at either end of the clip).

    The in point is PRE_ROLL_S before the sound, the out point POST_ROLL_S
    after it; in a gap too short for that, each side takes half.
    """
    start = onset(env, first_s, before_s) if env is not None else first_s
    end = offset(env, last_s, after_s) if env is not None else last_s
    # The sound can run on through a neighbour's edge (no pause between the
    # lines); the neighbour's own words are never part of this line's handle.
    if before_s is not None and before_s <= first_s:
        start = max(start, before_s)
    if after_s is not None and after_s >= last_s:
        end = min(end, after_s)
    if end <= start:
        start, end = first_s, last_s
    in_s = start - PRE_ROLL_S
    if before_s is not None and before_s <= start:
        in_s = max(in_s, (before_s + start) / 2)
    out_s = end + POST_ROLL_S
    if after_s is not None and after_s >= end:
        out_s = min(out_s, (end + after_s) / 2)
    return round(max(0.0, in_s), 3), round(out_s, 3)


def nearest(points: Sequence[float], at_s: float, within_s: float) -> float | None:
    """The cut point closest to `at_s`, when one is within `within_s`."""
    close = [p for p in points if abs(p - at_s) <= within_s]
    return min(close, key=lambda p: abs(p - at_s)) if close else None
