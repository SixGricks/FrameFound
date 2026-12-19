"""Black: stretches of a clip with no picture.

A clip that starts with the lens cap on, fades out at its end, or was
left recording in a bag has stretches that are nothing to cut with, and
the motion analysis used to offer them as steady static shots. A frame
is black when it is both dark and flat: a night shot is dark but has
lights in it, so it has contrast and is kept.

The motion pass already measures brightness and contrast about twice a
second (media/motion.py, `look_of`), so nothing more is decoded. Black
stretches end windows, as hard cuts do, and a window on black is marked
in its `look`. A window analysed before this was written carries no
mark; its mean brightness and contrast say the same when the whole
window is black, so those are left out too without analysing again.
"""

from collections.abc import Mapping, Sequence
from typing import Any

# Mean luma and its spread, both 0-1. A capped lens measures about 0.005
# and 0.003; a fade passes through here within a frame or two.
MAX_BRIGHTNESS = 0.06
MAX_CONTRAST = 0.04
# A flash of black shorter than this is a transition, not a stretch.
MIN_S = 1.0


def is_black(brightness: float, contrast: float) -> bool:
    return brightness < MAX_BRIGHTNESS and contrast < MAX_CONTRAST


def stretches(
    look_t: Sequence[float],
    brightness: Sequence[float | None],
    contrast: Sequence[float | None],
    duration_s: float,
) -> list[tuple[float, float]]:
    """The black stretches of a clip as (start, end) seconds, from its
    look samples. A stretch runs from halfway before its first black
    sample to halfway after its last, and to the clip's own start or end
    when the black reaches it."""
    count = min(len(look_t), len(brightness), len(contrast))
    dark = [
        brightness[i] is not None
        and contrast[i] is not None
        and is_black(float(brightness[i] or 0.0), float(contrast[i] or 0.0))
        for i in range(count)
    ]
    found: list[tuple[float, float]] = []
    i = 0
    while i < count:
        if not dark[i]:
            i += 1
            continue
        j = i
        while j + 1 < count and dark[j + 1]:
            j += 1
        start = 0.0 if i == 0 else (float(look_t[i - 1]) + float(look_t[i])) / 2
        end = duration_s if j == count - 1 else (float(look_t[j]) + float(look_t[j + 1])) / 2
        end = min(end, duration_s) if duration_s > 0 else end
        if end - start >= MIN_S:
            found.append((round(start, 3), round(end, 3)))
        i = j + 1
    return found


def share(found: Sequence[tuple[float, float]], start_s: float, end_s: float) -> float:
    """How much of start-end is black, 0-1."""
    length = end_s - start_s
    if length <= 0:
        return 0.0
    covered = sum(max(0.0, min(end_s, b) - max(start_s, a)) for a, b in found)
    return min(1.0, covered / length)


def of_window(look: Mapping[str, Any] | None) -> bool:
    """Is this shot window black? Its mark when the analysis left one,
    its mean brightness and contrast when it is older than the mark."""
    if not look:
        return False
    mark = look.get("black")
    if mark is not None:
        return bool(mark)
    brightness, contrast = look.get("brightness"), look.get("contrast")
    if not isinstance(brightness, int | float) or not isinstance(contrast, int | float):
        return False
    return is_black(float(brightness), float(contrast))
