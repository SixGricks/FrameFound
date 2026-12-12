"""A damaged file that is deleted or moved stops being reported, through the
real scanner.

MVI_5243 arrived as 0 bytes and was catalogued as damaged. The operator
threw the empty file away, or moved it to its course folder, instead of
copying over the same name. The scan marked the old row missing and left
the reason on it, and both lists of damaged files (the Processing page's
and `processing_status`'s) asked only whether a reason was set: the file
stayed under "Damaged files" for good, and a moved one was listed twice,
because an empty file is never paired as a move.
"""

import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db, make_library, scan_once, write_old  # noqa: F401 - pytest fixture

from framefound.api.v1.system import damaged_files
from framefound.db.models import Asset, Library, catalogued
from framefound.mcp import status


async def _listed(db: AsyncSession, library: Library) -> tuple[list[str], list[str]]:  # noqa: F811
    """The paths the Processing page lists, and the connector's lines."""
    files, total = await damaged_files(db)
    assert total == len(files)
    scope = status._Scope(library, "", (catalogued(), Asset.library_id == library.id))
    lines, _shown = await status._damaged(db, scope, {})
    return [file.path for file in files], lines


async def test_a_deleted_damaged_file_leaves_both_lists_and_returns_with_the_file(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    root = tmp_path / "lib"
    empty = root / "To Sort" / "MVI_5243.MP4"
    write_old(empty, b"")
    write_old(root / "To Sort" / "MVI_5244.MP4", b"a whole clip")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    paths, lines = await _listed(db, library)
    assert paths == ["To Sort/MVI_5243.MP4"]
    assert lines[0].startswith("Damaged: 1 file, not processed.")

    empty.unlink()
    scan = await scan_once(db, library, enqueued)
    assert scan.files_missing == 1
    assert await _listed(db, library) == ([], [])

    # The same empty file under the same name again: listed again by itself.
    write_old(empty, b"")
    await scan_once(db, library, enqueued)
    paths, lines = await _listed(db, library)
    assert paths == ["To Sort/MVI_5243.MP4"]
    assert len(lines) == 2


async def test_a_moved_damaged_file_is_listed_once_where_it_now_is(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    root = tmp_path / "lib"
    empty = root / "To Sort" / "MVI_5243.MP4"
    write_old(empty, b"")
    write_old(root / "To Sort" / "MVI_5244.MP4", b"a whole clip")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    empty.unlink()
    write_old(root / "Metedeconk" / "2026" / "Ground" / "MVI_5243.MP4", b"")
    await scan_once(db, library, enqueued)
    paths, lines = await _listed(db, library)
    assert paths == ["Metedeconk/2026/Ground/MVI_5243.MP4"]
    assert lines[0].startswith("Damaged: 1 file, not processed.")
    assert len(lines) == 2 and "Metedeconk/2026/Ground/MVI_5243.MP4: zero length" in lines[1]
