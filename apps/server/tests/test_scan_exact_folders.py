"""Which rows and folders a scan takes for its own.

Folders are compared exactly, so SQLite (these tests) and PostgreSQL
(production) pick the same rows for folders that differ only by capitals.
And FrameFound's own storage is known by a marker *file*: a folder of a
marker's name is only a hidden folder.
"""

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import OLD, db, make_library, scan_folder, scan_once, write_old  # noqa: F401

from framefound.db.models import Asset, Library
from framefound.scanner.scan import FolderProblem, _proxies_under, find_folder
from framefound.storage.stores import BULK_STORE_MARKER, INCOMING_MARKER, STORE_MARKERS


async def catalogued(db: AsyncSession, library: Library, rel: str) -> Asset:  # noqa: F811
    """A row for a file the catalogue holds at `rel`, online, with no file
    made for it: what is asked here is which rows a scan picks."""
    asset = Asset(
        library_id=library.id,
        relative_path=rel,
        filename=rel.rsplit("/", 1)[-1],
        extension="mp4",
        media_type="video",
        size_bytes=6,
        mtime=datetime.fromtimestamp(OLD, tz=UTC),
        availability="online",
        last_verified_at=datetime.fromtimestamp(OLD, tz=UTC),
    )
    db.add(asset)
    await db.commit()
    return asset


# --- folders that differ only by capitals (pg-2) ---------------------------------


async def test_a_folder_scan_leaves_a_folder_spelled_with_other_capitals_alone(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """`To Sort` and `to sort` are two folders on the share and in the
    catalogue. The scan picked the rows inside its folder with a bare LIKE,
    which ignores capitals on SQLite (these tests) and not on PostgreSQL
    (production): here a scan of `To Sort` flagged everything under
    `to sort` missing, so the suite could not show what production does."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "clip.mp4", b"clip a")
    write_old(root / "To Sort" / "sub" / "one.mp4", b"clip b")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    for rel in ("to sort/clip.mp4", "to sort/sub/two.mp4", "TO SORT/three.mp4"):
        await catalogued(db, library, rel)

    scan = await scan_folder(db, library, "To Sort", [])

    assert (scan.status, scan.files_seen, scan.files_missing) == ("completed", 2, 0)
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {
        "To Sort/clip.mp4": "online",
        "To Sort/sub/one.mp4": "online",
        "to sort/clip.mp4": "online",
        "to sort/sub/two.mp4": "online",
        "TO SORT/three.mp4": "online",
    }


async def test_a_folder_scan_still_flags_what_has_gone_from_its_own_folder_only(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The same rows picked exactly: a name with `_` or `%` in it is that
    name and no other, and a folder whose name only starts the same way is
    another folder."""
    root = tmp_path / "lib"
    write_old(root / "Bay_1" / "kept.mp4", b"clip a")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    for rel in (
        "Bay_1/gone.mp4",
        "Bay_1/Day 2/gone too.mp4",
        "Bay-1/elsewhere.mp4",
        "Bay_10/elsewhere.mp4",
        "bay_1/elsewhere.mp4",
    ):
        await catalogued(db, library, rel)

    scan = await scan_folder(db, library, "Bay_1", [])

    assert (scan.status, scan.files_missing) == ("completed", 2)
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {
        "Bay_1/kept.mp4": "online",
        "Bay_1/gone.mp4": "missing",
        "Bay_1/Day 2/gone too.mp4": "missing",
        "Bay-1/elsewhere.mp4": "online",
        "Bay_10/elsewhere.mp4": "online",
        "bay_1/elsewhere.mp4": "online",
    }


async def test_the_pairing_pass_after_a_folder_scan_reads_that_folder_only(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    library = await make_library(db, tmp_path / "lib")
    inside = await catalogued(db, library, "To Sort/Proxies/clip_Proxy.mp4")
    await catalogued(db, library, "to sort/Proxies/clip_Proxy.mp4")
    await catalogued(db, library, "To Sort/clip.mp4")

    found = await _proxies_under(db, library, "To Sort")

    assert [row.id for row in found] == [inside.id]


async def test_a_folder_that_could_not_be_read_shields_only_its_own_spelling(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing under a folder the walk could not list is flagged missing.
    Which rows that covers is the same exact question, so it gets the same
    exact answer on both databases."""
    root = tmp_path / "lib"
    write_old(root / "Locked" / "a.mp4", b"clip a")
    write_old(root / "open.mp4", b"clip b")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    await catalogued(db, library, "locked/gone.mp4")
    real_scandir = os.scandir

    def scandir(path: os.PathLike[str] | str) -> object:
        if Path(path).name == "Locked":
            raise PermissionError(13, "Permission denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    scan = await scan_once(db, library, [])

    assert scan.status == "completed"
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {
        "Locked/a.mp4": "online",
        "open.mp4": "online",
        "locked/gone.mp4": "missing",
    }


# --- a folder named like a store marker (compliance-v-1) ---------------------------


@pytest.mark.parametrize("name", sorted(STORE_MARKERS))
async def test_a_folder_named_like_a_store_marker_does_not_empty_the_library(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    name: str,
) -> None:
    """FrameFound marks its own storage with a file of a fixed name, and the
    scanner passes over any folder that holds one. It went by the name
    alone, so a *folder* called `.framefound-incoming` at the top of a
    library (one timeline written to that path was enough to make it) had
    the next scan walk nothing, finish as completed and flag every file in
    the library missing."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "a.mp4", b"clip a")
    write_old(root / "Coatesville" / "2026" / "b.mp4", b"clip b")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    (root / name).mkdir()
    (root / name / "note.xml").write_text("<xmeml/>")
    (root / "Coatesville" / name).mkdir()

    scan = await scan_once(db, library, enqueued)
    folder_scan = await scan_folder(db, library, "Coatesville/2026", enqueued)

    assert (scan.status, scan.files_seen, scan.files_missing) == ("completed", 2, 0)
    assert (folder_scan.status, folder_scan.files_seen) == ("completed", 1)
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {"To Sort/a.mp4": "online", "Coatesville/2026/b.mp4": "online"}
    assert find_folder(root, "to sort") == "To Sort"


async def test_a_marker_file_still_keeps_the_scanner_out_of_a_store(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.mp4", b"footage")
    write_old(root / "Incoming" / "half-copied.mp4", b"a store being filled")
    (root / "Incoming" / INCOMING_MARKER).write_text("kind=proxies\n")
    write_old(root / "Framefound" / "proxies" / "ab" / "proxy.mp4", b"our own output")
    (root / "Framefound" / BULK_STORE_MARKER).write_text("")
    library = await make_library(db, root)

    scan = await scan_once(db, library, [])

    assert (scan.status, scan.files_seen) == ("completed", 1)
    assert set((await db.execute(select(Asset.relative_path))).scalars()) == {"a.mp4"}
    with pytest.raises(FolderProblem, match="own storage"):
        find_folder(root, "Incoming")
    with pytest.raises(FolderProblem, match="own storage"):
        find_folder(root, "Framefound/proxies")
    # A folder of a marker's name inside a real folder is only a hidden
    # folder: not walked, and no reason to refuse the folder that holds it.
    (root / "Shoot").mkdir()
    (root / "Shoot" / INCOMING_MARKER).mkdir()
    assert find_folder(root, "Shoot") == "Shoot"
