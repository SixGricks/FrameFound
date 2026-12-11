"""Is this file whole? Checks made on a new file before any stage works on it.

FOUNDATION STUB (migration 0037): the metadata stage calls `check_media`
after probing. It finds nothing yet.
"""

from pathlib import Path
from typing import Any

# `assets.processing_status` of a file `check_media` found something wrong
# with. The maintenance sweeps select on "pending" and "ready", so a damaged
# file is never re-queued; a fresh copy changes its size or mtime, and the
# scanner sets it back to "pending".
DAMAGED_STATUS = "damaged"


def check_media(path: Path, media_type: str, fields: dict[str, Any]) -> str | None:
    """Why `path` cannot be used as it stands, in a few words ("no moov
    atom"), or None when nothing is wrong with it. `fields` is what
    `probe_media` read from it. Runs in a worker thread: blocking reads are
    fine, and it must not raise on a file it cannot read."""
    return None
