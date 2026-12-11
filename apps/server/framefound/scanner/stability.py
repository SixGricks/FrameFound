"""File-stability detection.

A file that is still being copied to the NAS must never enter the processing
pipeline: FFmpeg would read a truncated MP4, the hash would be wrong, and the
asset would need reprocessing. Being conservative here costs indexing latency,
not correctness — False always means "check again next cycle".

Two entry points:
- `is_file_stable`: two observations taken some seconds apart (watcher path).
- `looks_at_rest`: single observation for initial/reconciliation scans, where
  almost every file has been at rest for a long time.

An empty file is the one case where waiting is not enough. It is what some
tools put down before they write anything, so for a while it must be left
alone; but it is also what a failed copy leaves behind, and that one never
changes again. Refused for ever, MVI_5243 sat in To Sort at 0 bytes with no
row in the catalogue and nobody was told (Dec 10). So an empty file nothing
has touched for `ZERO_LENGTH_QUIET_SECONDS` counts as settled, and the
scanner catalogues it as damaged (`empty_and_abandoned`, scan.py).
"""

from dataclasses import dataclass

# How long an empty file is given to be filled before it is taken for what a
# failed copy left. Long against the seconds a tool keeps a placeholder
# empty, short enough that the report arrives while the card is still in the
# reader. If content does arrive later, the file's size changes and it is
# picked up like any changed file.
ZERO_LENGTH_QUIET_SECONDS = 300.0
# What `assets.damaged` says about such a file.
ZERO_LENGTH_REASON = "zero length"


@dataclass(frozen=True)
class FileObservation:
    """A point-in-time snapshot of a candidate file."""

    size_bytes: int
    mtime_epoch: float
    observed_at_epoch: float
    readable: bool  # a non-blocking open+read of the first block succeeded


def is_file_stable(
    earlier: FileObservation,
    later: FileObservation,
    min_quiet_seconds: float = 10.0,
    empty_quiet_seconds: float = ZERO_LENGTH_QUIET_SECONDS,
) -> bool:
    """Two-observation policy for watcher-detected files.

    Stable only when: nothing changed between observations, the file is
    readable, and the mtime has been quiet for `min_quiet_seconds` (SMB
    copies can pause mid-transfer; a very fresh mtime means the writer may
    still come back). An empty file has to stay quiet for
    `empty_quiet_seconds` instead: it may be a placeholder some tools create
    before writing content, and only time tells that from a copy that failed.
    The caller checks the size of a stable file: an empty one is catalogued
    as damaged, not processed.
    """
    if not later.readable:
        return False  # locked or mid-transfer on some SMB configurations
    if later.size_bytes != earlier.size_bytes:
        return False
    if later.mtime_epoch != earlier.mtime_epoch:
        return False
    quiet_for = later.observed_at_epoch - later.mtime_epoch
    if later.size_bytes == 0:
        return quiet_for >= empty_quiet_seconds
    return quiet_for >= min_quiet_seconds


def looks_at_rest(
    size_bytes: int,
    mtime_epoch: float,
    now_epoch: float,
    min_quiet_seconds: float = 60.0,
) -> bool:
    """Single-observation heuristic for bulk scans: non-empty and untouched
    for `min_quiet_seconds`. Files newer than that are deferred to the next
    pass (or to the watcher's two-observation check). An empty file is never
    at rest in this sense; `empty_and_abandoned` is the question for it."""
    return size_bytes > 0 and (now_epoch - mtime_epoch) >= min_quiet_seconds


def empty_and_abandoned(
    size_bytes: int,
    mtime_epoch: float,
    now_epoch: float,
    quiet_seconds: float = ZERO_LENGTH_QUIET_SECONDS,
) -> bool:
    """An empty file nothing has touched for `quiet_seconds`: whatever was
    going to fill it is not coming back. The single-observation counterpart
    of the empty-file rule in `is_file_stable`."""
    return size_bytes == 0 and (now_epoch - mtime_epoch) >= quiet_seconds
