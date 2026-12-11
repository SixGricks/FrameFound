"""Scan engine tests against a real temp directory + in-memory SQLite."""

import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from framefound.db.base import Base
from framefound.db.models import Asset, Library, Scan
from framefound.processing.integrity import DAMAGED_STATUS
from framefound.scanner.scan import run_scan
from framefound.storage.stores import BULK_STORE_MARKER

OLD = time.time() - 3600


@pytest.fixture()
async def db() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def write_old(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (OLD, OLD))


async def make_library(db: AsyncSession, root: Path) -> Library:
    root.mkdir(parents=True, exist_ok=True)
    library = Library(name=f"lib-{uuid.uuid4().hex[:8]}", root_path=str(root))
    db.add(library)
    await db.commit()
    return library


async def scan_once(db: AsyncSession, library: Library, enqueued: list[uuid.UUID]) -> Scan:
    scan = Scan(library_id=library.id, status="pending")
    db.add(scan)
    await db.commit()
    await run_scan(db, scan, library, enqueued.append)
    return scan


async def test_initial_scan_indexes_supported_files(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"jpegdata")
    write_old(root / "sub" / "b.mp4", b"mp4data")
    write_old(root / "notes.txt", b"ignore me")
    write_old(root / ".hidden" / "c.jpg", b"hidden")
    library = await make_library(db, root)

    enqueued: list[uuid.UUID] = []
    scan = await scan_once(db, library, enqueued)

    assert scan.status == "completed"
    assert scan.files_seen == 2
    assert scan.files_new == 2
    assets = (await db.execute(select(Asset))).scalars().all()
    assert {a.relative_path for a in assets} == {"a.jpg", "sub/b.mp4"}
    assert all(a.partial_hash for a in assets)
    assert all(a.availability == "online" for a in assets)
    assert len(enqueued) == 2


async def test_rescan_is_idempotent(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"data")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    second = await scan_once(db, library, enqueued)

    assert second.files_new == 0
    assert second.files_changed == 0
    assert len(enqueued) == 1  # only the first scan enqueued work


async def test_changed_file_reprocessed(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"version-one")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    write_old(root / "a.jpg", b"version-two-longer")
    scan = await scan_once(db, library, enqueued)

    assert scan.files_changed == 1
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.size_bytes == len(b"version-two-longer")
    assert asset.processing_status == "pending"
    assert len(enqueued) == 2


async def test_missing_file_flagged_never_deleted(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"data")
    write_old(root / "b.jpg", b"other")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    (root / "a.jpg").unlink()
    scan = await scan_once(db, library, enqueued)

    assert scan.files_missing == 1
    assets = {a.relative_path: a for a in (await db.execute(select(Asset))).scalars()}
    assert len(assets) == 2  # nothing deleted from the catalog
    assert assets["a.jpg"].availability == "missing"
    assert assets["b.jpg"].availability == "online"


async def test_moved_file_keeps_asset_identity(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "old" / "clip.mp4", b"same-bytes-here")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    original_id = (await db.execute(select(Asset))).scalar_one().id

    new_home = root / "sorted" / "2026" / "clip.mp4"
    new_home.parent.mkdir(parents=True)
    (root / "old" / "clip.mp4").rename(new_home)
    os.utime(new_home, (OLD, OLD))
    scan = await scan_once(db, library, enqueued)

    assert scan.files_moved == 1
    assert scan.files_new == 0
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.id == original_id  # identity survives reorganization
    assert asset.relative_path == "sorted/2026/clip.mp4"
    assert len(enqueued) == 1  # a move needs no reprocessing


async def test_fresh_file_deferred(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    (root / "uploading.mp4").write_bytes(b"still-copying")  # mtime = now
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    scan = await scan_once(db, library, enqueued)

    assert scan.files_deferred == 1
    assert (await db.execute(select(Asset))).scalar_one_or_none() is None


async def test_unreachable_root_flags_unmounted(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"data")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    import shutil

    shutil.rmtree(root)  # simulates the NAS mount disappearing
    scan = await scan_once(db, library, enqueued)

    assert scan.status == "failed"
    assert scan.error is not None
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.availability == "unmounted"


async def test_empty_mountpoint_is_unmounted_not_mass_deletion(
    db: AsyncSession, tmp_path: Path
) -> None:
    """What a failed mount really looks like: the folder is still there,
    just empty. The rmtree test above never modelled it — and in production a
    scan walked the empty mountpoint, flagged 7,162 assets missing, and
    reported success."""
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"data")
    write_old(root / "sub" / "b.jpg", b"more")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    import shutil

    shutil.rmtree(root)
    root.mkdir()  # the mountpoint survives the mount
    scan = await scan_once(db, library, enqueued)

    assert scan.status == "failed"
    assert scan.error is not None and "not mounted" in scan.error
    assert scan.files_missing == 0
    states = set((await db.execute(select(Asset.availability))).scalars())
    assert states == {"unmounted"}

    # And when the share comes back, the next scan brings everything online.
    write_old(root / "a.jpg", b"data")
    write_old(root / "sub" / "b.jpg", b"more")
    scan = await scan_once(db, library, enqueued)
    assert scan.status == "completed"
    assert set((await db.execute(select(Asset.availability))).scalars()) == {"online"}


async def test_new_empty_library_scans_cleanly(db: AsyncSession, tmp_path: Path) -> None:
    library = await make_library(db, tmp_path / "fresh")
    scan = await scan_once(db, library, [])
    assert scan.status == "completed"
    assert scan.files_seen == 0


async def test_unreadable_directory_does_not_flag_its_files_missing(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "lib"
    write_old(root / "keep" / "a.jpg", b"aaa")
    write_old(root / "flaky" / "b.jpg", b"bbb")
    write_old(root / "gone" / "c.jpg", b"ccc")
    library = await make_library(db, root)
    await scan_once(db, library, [])

    (root / "gone" / "c.jpg").unlink()  # a real deletion
    real_scandir = os.scandir

    def flaky_scandir(path: object) -> object:
        if Path(str(path)).name == "flaky":
            raise PermissionError("share hiccup")
        return real_scandir(path)  # type: ignore[call-overload]

    import framefound.scanner.scan as scan_module

    monkeypatch.setattr(scan_module.os, "scandir", flaky_scandir)
    scan = await scan_once(db, library, [])

    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows["keep/a.jpg"] == "online"
    assert rows["flaky/b.jpg"] == "online", "unseen is not the same as gone"
    assert rows["gone/c.jpg"] == "missing"
    assert scan.files_missing == 1


async def test_include_extensions_filter(db: AsyncSession, tmp_path: Path) -> None:
    root = tmp_path / "lib"
    write_old(root / "a.jpg", b"img")
    write_old(root / "b.mp4", b"vid")
    root.mkdir(exist_ok=True)
    library = Library(name="filtered", root_path=str(root), include_extensions=["mp4"])
    db.add(library)
    await db.commit()
    enqueued: list[uuid.UUID] = []
    scan = await scan_once(db, library, enqueued)

    assert scan.files_new == 1
    assert (await db.execute(select(Asset))).scalar_one().relative_path == "b.mp4"


async def test_move_between_libraries_keeps_identity(db: AsyncSession, tmp_path: Path) -> None:
    """Media reorganised into a DIFFERENT library must keep its asset — and
    therefore its transcripts, thumbnails and embeddings — not be rebuilt."""
    source_root = tmp_path / "archive-a"
    dest_root = tmp_path / "archive-b"
    write_old(source_root / "clip.mp4", b"identical-bytes-for-move")
    dest_root.mkdir(parents=True)

    source = await make_library(db, source_root)
    dest = await make_library(db, dest_root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, source, enqueued)
    original_id = (await db.execute(select(Asset))).scalar_one().id

    # The editor drags the file from one library's folder to the other's.
    moved_to = dest_root / "2026" / "clip.mp4"
    moved_to.parent.mkdir(parents=True)
    (source_root / "clip.mp4").rename(moved_to)
    os.utime(moved_to, (OLD, OLD))

    scan = await scan_once(db, dest, enqueued)

    assert scan.files_moved == 1
    assert scan.files_new == 0
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.id == original_id  # same asset, all derived data intact
    assert asset.library_id == dest.id
    assert asset.relative_path == "2026/clip.mp4"
    assert len(enqueued) == 1  # a move needs no reprocessing


async def test_duplicate_in_another_library_is_not_a_move(db: AsyncSession, tmp_path: Path) -> None:
    """Identical bytes that still exist in BOTH places are two real assets."""
    root_a = tmp_path / "lib-a"
    root_b = tmp_path / "lib-b"
    write_old(root_a / "copy.jpg", b"same-content-both-places")
    write_old(root_b / "copy.jpg", b"same-content-both-places")

    lib_a = await make_library(db, root_a)
    lib_b = await make_library(db, root_b)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, lib_a, enqueued)
    scan = await scan_once(db, lib_b, enqueued)

    assert scan.files_new == 1
    assert scan.files_moved == 0
    assert len((await db.execute(select(Asset))).scalars().all()) == 2


# --- an empty file --------------------------------------------------------------


async def test_an_empty_file_left_alone_is_catalogued_as_damaged(
    db: AsyncSession, tmp_path: Path
) -> None:
    """MVI_5243 arrived as 0 bytes on Dec 10. A scan deferred an empty file
    every time it saw one, so it never had a row and nobody was told. Now it
    is catalogued as damaged, with nothing queued for it."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "MVI_5243.MP4", b"")
    write_old(root / "To Sort" / "MVI_5244.MP4", b"a whole clip")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    scan = await scan_once(db, library, enqueued)

    assert (scan.files_seen, scan.files_new, scan.files_deferred) == (2, 2, 0)
    assets = {a.filename: a for a in (await db.execute(select(Asset))).scalars()}
    empty, whole = assets["MVI_5243.MP4"], assets["MVI_5244.MP4"]
    assert (empty.damaged, empty.processing_status) == ("zero length", DAMAGED_STATUS)
    assert empty.size_bytes == 0 and empty.partial_hash is None
    assert (whole.damaged, whole.processing_status) == (None, "pending")
    assert enqueued == [whole.id], "nothing is queued for a file with nothing in it"

    # Seen again and still empty: the same row, not a second report.
    second = await scan_once(db, library, enqueued)
    assert (second.files_new, second.files_changed, second.files_missing) == (0, 0, 0)
    assert enqueued == [whole.id]


async def test_an_empty_file_is_not_called_damaged_too_soon(
    db: AsyncSession, tmp_path: Path
) -> None:
    """Some tools put an empty file down and fill it a moment later. Four
    minutes old is still a placeholder; an ordinary file needs only one."""
    root = tmp_path / "lib"
    root.mkdir()
    placeholder = root / "copying.mp4"
    placeholder.write_bytes(b"")
    four_minutes_ago = time.time() - 240
    os.utime(placeholder, (four_minutes_ago, four_minutes_ago))
    library = await make_library(db, root)
    scan = await scan_once(db, library, [])

    assert scan.files_deferred == 1
    assert (await db.execute(select(Asset))).scalar_one_or_none() is None


async def test_empty_files_are_never_paired_as_a_move(db: AsyncSession, tmp_path: Path) -> None:
    """Move detection pairs a new file with a vanished one of the same size
    and hash, and every empty file has the same size and the same hash. Two
    failed copies must stay two files: paired, one clip's row (and whatever
    hangs off it) would have been handed to the other."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "MVI_5243.MP4", b"")
    library = await make_library(db, root)
    # A row as an earlier version might have left it: empty, and hashed.
    from framefound.scanner.identity import partial_hash

    legacy = Asset(
        library_id=library.id,
        relative_path="Coatesville/MVI_5001.MP4",
        filename="MVI_5001.MP4",
        extension="mp4",
        media_type="video",
        size_bytes=0,
        mtime=datetime.fromtimestamp(OLD, tz=UTC),
        partial_hash=partial_hash(root / "To Sort" / "MVI_5243.MP4"),
        availability="online",
    )
    db.add(legacy)
    await db.commit()
    first = await scan_once(db, library, [])
    assert (first.files_new, first.files_moved, first.files_missing) == (1, 0, 1)

    # And the ordinary case: one empty file goes, another appears elsewhere.
    (root / "To Sort" / "MVI_5243.MP4").unlink()
    write_old(root / "Leghigh" / "MVI_5260.MP4", b"")
    second = await scan_once(db, library, [])

    assert (second.files_new, second.files_moved, second.files_missing) == (1, 0, 1)
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {
        "Coatesville/MVI_5001.MP4": "missing",
        "To Sort/MVI_5243.MP4": "missing",
        "Leghigh/MVI_5260.MP4": "online",
    }


async def test_an_empty_file_becomes_an_ordinary_asset_when_content_arrives(
    db: AsyncSession, tmp_path: Path
) -> None:
    """The cure for a failed copy is to copy it again. That has to clear the
    damage and queue the file like any other changed file."""
    root = tmp_path / "lib"
    clip = root / "To Sort" / "MVI_5243.MP4"
    write_old(clip, b"")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    damaged_id = (await db.execute(select(Asset))).scalar_one().id
    assert enqueued == []

    write_old(clip, b"the whole clip this time")
    scan = await scan_once(db, library, enqueued)

    assert (scan.files_changed, scan.files_new) == (1, 0)
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.id == damaged_id
    assert (asset.damaged, asset.processing_status) == (None, "pending")
    assert asset.size_bytes == len(b"the whole clip this time") and asset.partial_hash
    assert enqueued == [asset.id]


async def test_a_fresh_copy_clears_damage_found_by_a_later_stage(
    db: AsyncSession, tmp_path: Path
) -> None:
    """The metadata stage marks a file damaged too (no moov atom, say). The
    verdict is about bytes that a fresh copy replaces."""
    root = tmp_path / "lib"
    write_old(root / "clip.mp4", b"half a file")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    asset = (await db.execute(select(Asset))).scalar_one()
    asset.damaged, asset.processing_status = "no moov atom", DAMAGED_STATUS
    await db.commit()

    write_old(root / "clip.mp4", b"the whole file, copied again")
    await scan_once(db, library, enqueued)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (None, "pending")
    assert enqueued == [asset.id, asset.id]


async def test_a_clip_that_is_now_empty_is_marked_and_not_queued(
    db: AsyncSession, tmp_path: Path
) -> None:
    root = tmp_path / "lib"
    write_old(root / "clip.mp4", b"a whole clip")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)

    write_old(root / "clip.mp4", b"")
    scan = await scan_once(db, library, enqueued)

    assert scan.files_changed == 1
    asset = (await db.execute(select(Asset))).scalar_one()
    assert (asset.damaged, asset.processing_status) == ("zero length", DAMAGED_STATUS)
    assert asset.partial_hash is None
    assert len(enqueued) == 1


# --- a scan of one folder -------------------------------------------------------


async def scan_folder(
    db: AsyncSession, library: Library, folder: str, enqueued: list[uuid.UUID]
) -> Scan:
    scan = Scan(library_id=library.id, status="pending", folder=folder)
    db.add(scan)
    await db.commit()
    await run_scan(db, scan, library, enqueued.append)
    return scan


async def test_a_folder_scan_reads_and_flags_missing_only_inside_the_folder(
    db: AsyncSession, tmp_path: Path
) -> None:
    """What a folder scan did not walk it has no evidence about. Flagging
    on the whole library's watermark would have called every file outside
    `To Sort` missing each time somebody asked for `To Sort` to be scanned."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "a.mp4", b"clip a")
    write_old(root / "To Sort" / "b.mp4", b"clip b")
    write_old(root / "Coatesville" / "c.mp4", b"clip c")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    whole_library_scan_at = library.last_scan_at
    assert whole_library_scan_at is not None

    (root / "To Sort" / "a.mp4").unlink()
    (root / "Coatesville" / "c.mp4").unlink()  # gone too, but not looked for
    write_old(root / "To Sort" / "Day 2" / "new.mp4", b"a new clip")
    write_old(root / "Coatesville" / "unseen.mp4", b"outside the folder")
    scan = await scan_folder(db, library, "To Sort", enqueued)

    assert scan.status == "completed"
    assert (scan.files_seen, scan.files_new, scan.files_missing) == (2, 1, 1)
    rows = dict((await db.execute(select(Asset.relative_path, Asset.availability))).all())
    assert rows == {
        "To Sort/a.mp4": "missing",
        "To Sort/b.mp4": "online",
        "To Sort/Day 2/new.mp4": "online",
        "Coatesville/c.mp4": "online",
    }
    assert library.last_scan_at == whole_library_scan_at, (
        "a folder scan is not the scan the schedule counts from"
    )


async def test_a_folder_scan_takes_the_name_in_any_case_and_keeps_the_disk_spelling(
    db: AsyncSession, tmp_path: Path
) -> None:
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "a.mp4", b"clip a")
    library = await make_library(db, root)
    scan = await scan_folder(db, library, "to sort/", [])

    assert (scan.status, scan.folder, scan.files_new) == ("completed", "To Sort", 1)
    assert (await db.execute(select(Asset.relative_path))).scalar_one() == "To Sort/a.mp4"


async def test_a_file_sorted_out_of_the_folder_keeps_its_identity(
    db: AsyncSession, tmp_path: Path
) -> None:
    """Sorting is a move out of `To Sort`. A scan of `To Sort` then finds it
    gone, and a scan of where it went must bring the same asset back, with
    everything that was learned about it."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "DJI_0027.MP4", b"crew seaming sod on the new tee")
    library = await make_library(db, root)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    original_id = (await db.execute(select(Asset))).scalar_one().id

    sorted_to = root / "Coatesville" / "2026" / "Drone" / "DJI_0027.MP4"
    sorted_to.parent.mkdir(parents=True)
    (root / "To Sort" / "DJI_0027.MP4").rename(sorted_to)
    os.utime(sorted_to, (OLD, OLD))
    emptied = await scan_folder(db, library, "To Sort", enqueued)
    assert emptied.files_missing == 1
    arrived = await scan_folder(db, library, "Coatesville", enqueued)

    assert (arrived.files_moved, arrived.files_new) == (1, 0)
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.id == original_id
    assert asset.relative_path == "Coatesville/2026/Drone/DJI_0027.MP4"
    assert asset.availability == "online"
    assert len(enqueued) == 1


async def test_a_folder_that_is_not_there_fails_the_scan_and_flags_nothing(
    db: AsyncSession, tmp_path: Path
) -> None:
    """Not there is not the same as emptied: a mistyped or renamed folder
    must not turn its old rows into missing files."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "a.mp4", b"clip a")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    (root / "To Sort").rename(root / "Sorted")
    scan = await scan_folder(db, library, "To Sort", [])

    assert scan.status == "failed"
    assert scan.error == (
        "No folder 'To Sort' in the library's top folder. Folders there: Sorted. "
        "Nothing was changed."
    )
    assert (await db.execute(select(Asset.availability))).scalar_one() == "online"


async def test_a_folder_scan_on_a_share_that_is_down_changes_nothing(
    db: AsyncSession, tmp_path: Path
) -> None:
    """Calling a library unmounted, and bringing it back, belongs to the
    whole-library scan, which the schedule retries when the share returns.
    Nothing retries a folder scan, so it must not leave that mark behind."""
    root = tmp_path / "lib"
    write_old(root / "To Sort" / "a.mp4", b"clip a")
    library = await make_library(db, root)
    await scan_once(db, library, [])
    import shutil

    shutil.rmtree(root)
    root.mkdir()  # the mountpoint survives the mount
    scan = await scan_folder(db, library, "To Sort", [])

    assert scan.status == "failed"
    assert scan.error is not None and "not mounted" in scan.error
    assert (await db.execute(select(Asset.availability))).scalar_one() == "online"


async def test_a_folder_inside_a_framefound_store_is_refused(
    db: AsyncSession, tmp_path: Path
) -> None:
    root = tmp_path / "lib"
    write_old(root / "Framefound" / "proxies" / "ab" / "proxy.mp4", b"our own output")
    (root / "Framefound" / BULK_STORE_MARKER).write_text("")
    write_old(root / "a.mp4", b"footage")
    library = await make_library(db, root)
    scan = await scan_folder(db, library, "Framefound/proxies", [])

    assert scan.status == "failed" and "own storage" in (scan.error or "")
    assert (await db.execute(select(Asset))).scalar_one_or_none() is None


# --- giving way between batches ---------------------------------------------------


async def test_a_scan_gives_way_before_every_batch(db: AsyncSession, tmp_path: Path) -> None:
    """The scanner has one loop. A scan of a large share held it for the
    whole walk, so nothing else it does (listing the hot folders, taking in
    files the stability gate has passed) happened until the scan ended."""
    root = tmp_path / "lib"
    for n in range(5):
        write_old(root / f"clip{n}.mp4", f"clip {n}".encode())
    library = await make_library(db, root)
    scan = Scan(library_id=library.id, status="pending")
    db.add(scan)
    await db.commit()
    turns: list[int] = []

    async def between_batches() -> None:
        turns.append(scan.files_seen)

    await run_scan(
        db, scan, library, lambda _id: None, batch_size=2, between_batches=between_batches
    )

    assert scan.status == "completed" and scan.files_new == 5
    assert turns == [0, 2, 4, 5], "once before each batch of two, and before the empty last one"


async def test_a_failure_between_batches_does_not_cost_the_scan(
    db: AsyncSession, tmp_path: Path
) -> None:
    root = tmp_path / "lib"
    for n in range(4):
        write_old(root / f"clip{n}.mp4", f"clip {n}".encode())
    library = await make_library(db, root)
    scan = Scan(library_id=library.id, status="pending")
    db.add(scan)
    await db.commit()

    async def between_batches() -> None:
        # Something half-done in the scan's own session, then a failure.
        db.add(Asset(library_id=library.id, relative_path="clip0.mp4", filename="clip0.mp4"))
        raise RuntimeError("the hot-folder pass fell over")

    enqueued: list[uuid.UUID] = []
    await run_scan(
        db, scan, library, enqueued.append, batch_size=2, between_batches=between_batches
    )

    assert scan.status == "completed"
    assert (scan.files_seen, scan.files_new) == (4, 4)
    assert len((await db.execute(select(Asset))).scalars().all()) == 4
    assert len(enqueued) == 4
    assert library.last_scan_at is not None
