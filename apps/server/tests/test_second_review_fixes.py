"""Regression tests for what the review of the fix pass found.

Each test is the case the reviewer reproduced, kept in the words of the
fault: a folder's neighbour marked missing, a reel refused for a moment the
search itself chose, a file being copied over marked missing, and a frame
count left over from a file's earlier content.
"""

import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db, make_library, scan_once, write_old  # noqa: F401 - fixture
from test_selects import _shoot

from framefound.api.v1.selects import SelectsRequest, assemble
from framefound.db.models import Asset, Library, Transcript, TranscriptSegment
from framefound.scanner.__main__ import _drain_departures
from framefound.scanner.scan import FolderProblem, find_folder
from framefound.scanner.watcher import WatchQueue


async def test_a_departed_folder_does_not_take_a_neighbour_with_it(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """`Pete_Dye` is renamed `Pete Dye`. The departure of the old name was
    matched with a bare LIKE, where `_` stands for any character, so every
    file under the new name was marked missing while it sat on the share."""
    root = tmp_path / "lib"
    (root / "Pete Dye").mkdir(parents=True)
    (root / "Pete Dye" / "a.mp4").write_bytes(b"x" * 10)
    library = Library(name="L", root_path=str(root))
    db.add(library)
    await db.flush()

    def clip(path: str) -> Asset:
        return Asset(
            library_id=library.id,
            relative_path=path,
            filename="a.mp4",
            extension="mp4",
            media_type="video",
            size_bytes=10,
            mtime=datetime.now(UTC),
            availability="online",
            processing_status="ready",
        )

    kept, gone = clip("Pete Dye/a.mp4"), clip("Pete_Dye/a.mp4")
    db.add_all([kept, gone])
    await db.commit()
    now = [1000.0]
    queue = WatchQueue(clock=lambda: now[0])
    queue.depart(library.id, root, str(root / "Pete_Dye"), True)
    now[0] += 100
    await _drain_departures(db, queue)
    await db.refresh(kept)
    await db.refresh(gone)
    assert (kept.availability, gone.availability) == ("online", "missing")


async def test_a_match_after_the_picture_ends_is_left_out_and_the_reel_is_built(
    db: AsyncSession,  # noqa: F811
) -> None:
    """The sound of an interview runs on after its picture. A sentence the
    search found out there stopped the whole reel with an error about a
    time the caller never gave."""
    shoot = await _shoot(db)
    interview = await db.get(Asset, shoot.interview)
    assert interview is not None
    interview.frame_count = 2098  # the picture ends at 70 s; the sound runs to 120 s
    transcript = (
        await db.execute(select(Transcript).where(Transcript.asset_id == interview.id))
    ).scalar_one()
    db.add(
        TranscriptSegment(
            transcript_id=transcript.id,
            start_ms=100_000,
            end_ms=103_000,
            text="The mainline again.",
        )
    )
    await db.commit()

    result = await assemble(db, SelectsRequest(title="x", query="mainline"))
    assert result.selects
    assert all(select_.out_s <= 70.1 for select_ in result.selects)
    assert f"Left out: matches after the end of the picture in {interview.filename}." in result.note


async def test_a_file_being_copied_over_is_not_marked_missing(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A catalogued file is being replaced as the scan passes. It was left
    for later without being marked as seen, and the check at the end of the
    scan called it missing while it was on the share."""
    root = tmp_path / "lib"
    write_old(root / "a.mp4", b"clip a")
    write_old(root / "b.mp4", b"clip b")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    fresh = time.time() - 20
    (root / "b.mp4").write_bytes(b"clip b, being copied again")
    os.utime(root / "b.mp4", (fresh, fresh))

    scan = await scan_once(db, library, [])
    rows = {a.relative_path: a.availability for a in (await db.execute(select(Asset))).scalars()}
    assert rows == {"a.mp4": "online", "b.mp4": "online"}
    assert (scan.status, scan.files_missing, scan.files_deferred) == ("completed", 0, 1)


async def test_a_replaced_file_does_not_keep_its_old_frame_count(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A clip is replaced in place by a longer export the probe keeps no
    count for. The old count stayed on the row and cut the new clip short."""
    root = tmp_path / "lib"
    write_old(root / "a.mp4", b"clip a")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    asset = (await db.execute(select(Asset))).scalar_one()
    asset.frame_count = 5746
    await db.commit()
    write_old(root / "a.mp4", b"clip a, exported again and longer")
    os.utime(root / "a.mp4", (time.time() - 3600, time.time() - 3600))

    scan = await scan_once(db, library, [])
    await db.refresh(asset)
    assert scan.files_changed == 1
    assert asset.frame_count is None


def test_a_folder_under_an_excluded_folder_is_not_scanned(tmp_path: Path) -> None:
    """`Projects/Private` is excluded. A scan asked for of
    `Projects/Private/Shoot` went ahead, because only the whole path was held
    against the rules, and a whole-library scan then marked its files
    missing."""
    (tmp_path / "Projects" / "Private" / "Shoot").mkdir(parents=True)
    (tmp_path / "Projects" / "Open").mkdir()
    rules = ["Projects/Private"]
    for folder in ("Projects/Private", "Projects/Private/Shoot"):
        with pytest.raises(FolderProblem, match="excluded by this library's settings"):
            find_folder(tmp_path, folder, rules)
    assert find_folder(tmp_path, "Projects/Open", rules) == "Projects/Open"
