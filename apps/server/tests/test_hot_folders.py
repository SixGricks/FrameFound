"""Hot folders: new footage is noticed without anyone pressing Scan now.

On Dec 10, 142 files were copied into GELCO's `To Sort` from another computer
and sat there unseen: the watcher hears nothing another machine does on a
network share, and the scheduled scan was hours away. Twice somebody had to
be asked to press Scan now.

Time is stepped here, not slept through: the watch queue and the hot-folder
pass take a clock, and each test moves it.
"""

import os
import shutil
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from test_scan import db, make_library, scan_once  # noqa: F401 - fixture

from framefound.config import Settings
from framefound.db.models import Asset, Library
from framefound.processing.integrity import DAMAGED_STATUS
from framefound.scanner import __main__ as scanner
from framefound.scanner import hot
from framefound.scanner.hot import HotFolders
from framefound.scanner.scan import FolderProblem, find_folder
from framefound.scanner.watcher import WatchQueue
from framefound.storage.stores import INCOMING_MARKER

# A moment well in the past, so nothing here depends on today's date.
T0 = 1_700_000_000.0


class Clock:
    """The time the queue and the hot-folder pass are told it is."""

    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def copy_in(path: Path, content: bytes, at: float) -> None:
    """A file as a finished copy leaves it: its bytes, last written `at`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (at, at))


async def library_with_to_sort(db: AsyncSession, tmp_path: Path) -> tuple[Library, Path]:  # noqa: F811
    root = tmp_path / "GELCO"
    (root / "To Sort").mkdir(parents=True)
    # Something else on the share, so its root is not an empty mountpoint.
    copy_in(root / "Coatesville" / "2025" / "old.mp4", b"sorted long ago", T0 - 86400)
    library = await make_library(db, root)
    assert library.hot_folders == ["To Sort"], "the default a new library gets"
    return library, root


async def paths(db: AsyncSession) -> set[str]:  # noqa: F811
    return set((await db.execute(select(Asset.relative_path))).scalars())


async def run_loop(
    db: AsyncSession,  # noqa: F811
    clock: Clock,
    queue: WatchQueue,
    folders: HotFolders,
    enqueued: list[uuid.UUID],
    *,
    seconds: int,
    until: str | None = None,
) -> float | None:
    """Turn the scanner's loop every five seconds of pretend time, as the
    real one does. Returns when `until` was first in the catalogue."""
    start = clock.now
    for step in range(0, seconds + 1, int(scanner.POLL_SECONDS)):
        clock.now = start + step
        await scanner._take_in_new_files(db, queue, enqueued.append, folders)
        if until is not None and until in await paths(db):
            return clock.now
    return None


# --- the Dec 10 case -----------------------------------------------------------


async def test_a_file_copied_into_to_sort_is_catalogued_within_five_minutes(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The brief's done-when. Before, nothing looked at `To Sort` between
    scheduled scans, so a file copied there from another computer waited up
    to six hours or for someone to press Scan now. The worst case is
    taken: the copy ends a second after a pass has just listed the folder."""
    library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(Settings().hot_folder_seconds, clock=clock)
    enqueued: list[uuid.UUID] = []

    await scanner._take_in_new_files(db, queue, enqueued.append, folders)  # lists an empty folder
    copied_at = clock.now + 1
    copy_in(root / "To Sort" / "MVI_5218.MP4", b"canon clip from the road trip", copied_at)

    seen_at = await run_loop(
        db, clock, queue, folders, enqueued, seconds=300, until="To Sort/MVI_5218.MP4"
    )

    assert seen_at is not None, "nobody pressed Scan now, and it was never catalogued"
    assert seen_at - copied_at < 300
    asset = (
        await db.execute(select(Asset).where(Asset.relative_path == "To Sort/MVI_5218.MP4"))
    ).scalar_one()
    assert asset.library_id == library.id
    assert asset.processing_status == "pending"
    assert asset.partial_hash
    assert enqueued == [asset.id], "queued for processing once"


async def test_a_copy_still_under_way_waits_for_the_stability_gate(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The hot-folder pass only offers; the two-observation gate still
    decides. A file caught mid-copy must not be hashed and queued half
    written."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = root / "To Sort" / "DJI_0027.MP4"

    copy_in(clip, b"first megabyte", clock.now)
    await scanner._take_in_new_files(db, queue, enqueued.append, folders)  # offered
    clock.now += 10
    copy_in(clip, b"first megabyte and the second", clock.now - 1)  # still growing
    await scanner._take_in_new_files(db, queue, enqueued.append, folders)
    assert await paths(db) == set(), "catalogued while it was still being written"

    clock.now += 10  # nothing has touched it for eleven seconds
    await scanner._take_in_new_files(db, queue, enqueued.append, folders)
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.size_bytes == len(b"first megabyte and the second")
    assert enqueued == [asset.id]


async def test_a_file_already_in_the_catalogue_is_not_offered_again(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A pass every three minutes must cost a listing and one query, not a
    re-hash and a re-run of the pipeline for everything in the folder."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    copy_in(root / "To Sort" / "a.mp4", b"clip a", clock.now - 60)
    await run_loop(db, clock, queue, folders, enqueued, seconds=20)
    assert await paths(db) == {"To Sort/a.mp4"}

    for _ in range(3):
        clock.now += 180
        assert await folders.poll(db, queue) == 0
    assert queue.due(min_age_seconds=0) == []
    assert len(enqueued) == 1


async def test_a_changed_file_is_offered_and_processed_again(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = root / "To Sort" / "a.mp4"
    copy_in(clip, b"first copy", clock.now - 60)
    await run_loop(db, clock, queue, folders, enqueued, seconds=20)

    copy_in(clip, b"copied again, complete this time", clock.now)
    await run_loop(db, clock, queue, folders, enqueued, seconds=220)

    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.size_bytes == len(b"copied again, complete this time")
    assert enqueued == [asset.id, asset.id]


async def test_the_folders_are_listed_once_per_interval_not_every_turn(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop turns every five seconds. Listing a folder on the share
    each time would be the scan it is meant to save."""
    await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    listed: list[str] = []
    real = hot.list_folder

    def counting(
        root: Path, folder: str, include_exts: set[str], exclude_globs: list[str]
    ) -> hot.Listing:
        listed.append(folder)
        return real(root, folder, include_exts, exclude_globs)

    monkeypatch.setattr(hot, "list_folder", counting)
    await run_loop(db, clock, queue, folders, [], seconds=540)
    assert listed == ["To Sort"] * 4, "at 0, 180, 360 and 540 seconds"


def test_the_interval_stays_between_two_and_just_under_five_minutes() -> None:
    assert Settings().hot_folder_seconds == 180
    assert Settings(hot_folder_seconds=5).hot_folder_seconds == 120
    assert Settings(hot_folder_seconds=3600).hot_folder_seconds == 280


# --- what a pass leaves alone ----------------------------------------------------


async def test_a_library_without_the_folder_is_skipped_and_said_once(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Every library gets `To Sort` as its default and most have no such
    folder. That is not a fault, and not a log line every three minutes."""
    root = tmp_path / "Intel"
    copy_in(root / "2026" / "barn.jpg", b"a photograph", T0 - 3600)
    await make_library(db, root)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)

    with capture_logs() as logged:
        for _ in range(3):
            assert await folders.poll(db, queue) == 0
    said = [entry for entry in logged if entry["event"] == "hot.folder_problem"]
    assert len(said) == 1
    assert "No folder 'To Sort'" in said[0]["reason"]
    assert said[0]["log_level"] == "info"

    # And when the folder is made, it is listed and that is said too.
    copy_in(root / "To Sort" / "new.mp4", b"new clip", clock.now)
    with capture_logs() as logged:
        assert await folders.poll(db, queue) == 1
    assert [e["event"] for e in logged] == ["hot.folder_ok", "hot.offered"]


async def test_a_share_that_is_down_is_skipped_and_nothing_is_flagged(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """An unmounted share leaves an empty mountpoint behind. The pass must
    neither walk it as if the folder had been emptied nor complain about it
    every three minutes."""
    library, root = await library_with_to_sort(db, tmp_path)
    copy_in(root / "To Sort" / "a.mp4", b"clip a", T0 - 3600)
    await scan_once(db, library, [])
    shutil.rmtree(root)
    root.mkdir()  # the mountpoint survives the mount
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)

    with capture_logs() as logged:
        for _ in range(3):
            assert await folders.poll(db, queue) == 0
    said = [entry for entry in logged if entry["event"] == "hot.folder_problem"]
    assert len(said) == 1 and said[0]["log_level"] == "warning"
    assert set((await db.execute(select(Asset.availability))).scalars()) == {"online"}


async def test_no_hot_folders_means_no_listing(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library, root = await library_with_to_sort(db, tmp_path)
    library.hot_folders = []
    await db.commit()
    copy_in(root / "To Sort" / "a.mp4", b"clip a", T0 - 60)

    def never(*args: object) -> hot.Listing:
        raise AssertionError("listed a folder of a library with polling turned off")

    monkeypatch.setattr(hot, "list_folder", never)
    assert await HotFolders(180, clock=Clock()).poll(db, WatchQueue()) == 0


async def test_a_pass_applies_the_rules_a_scan_applies(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Hidden files, the library's exclusions, files FrameFound does not
    read, and FrameFound's own stores are not footage, wherever they sit."""
    library, root = await library_with_to_sort(db, tmp_path)
    library.exclude_globs = ["*.tmp", "Rejects"]
    await db.commit()
    at = T0 - 60
    copy_in(root / "To Sort" / "keep.mp4", b"a clip", at)
    copy_in(root / "To Sort" / "Day 2" / "nested.mov", b"a clip in a subfolder", at)
    copy_in(root / "To Sort" / ".DS_Store", b"finder", at)
    copy_in(root / "To Sort" / "._keep.mp4", b"resource fork", at)
    copy_in(root / "To Sort" / "notes.txt", b"not media", at)
    copy_in(root / "To Sort" / "Rejects" / "bad.mp4", b"excluded folder", at)
    copy_in(root / "To Sort" / "Incoming" / "upload.mp4", b"framefound's own", at)
    (root / "To Sort" / "Incoming" / INCOMING_MARKER).write_text("")

    queue = WatchQueue(clock=Clock())
    assert await HotFolders(180, clock=Clock()).poll(db, queue) == 2
    offered = {candidate.relative_path for candidate in queue.due(min_age_seconds=0)}
    assert offered == {"To Sort/keep.mp4", "To Sort/Day 2/nested.mov"}


async def test_a_listing_stops_at_its_limit_and_says_so(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A library root named as a hot folder by mistake must not turn a
    listing every few minutes into a walk of the whole share."""
    _library, root = await library_with_to_sort(db, tmp_path)
    for n in range(5):
        copy_in(root / "To Sort" / f"clip{n}.mp4", b"clip", T0 - 60)
    monkeypatch.setattr(hot, "MAX_FILES_PER_FOLDER", 3)
    queue = WatchQueue(clock=Clock())
    with capture_logs() as logged:
        assert await HotFolders(180, clock=Clock()).poll(db, queue) == 3
    reasons = [e["reason"] for e in logged if e["event"] == "hot.folder_problem"]
    assert len(reasons) == 1 and "scheduled scan" in reasons[0]


async def test_a_file_flagged_missing_that_is_there_comes_back_online(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    library, root = await library_with_to_sort(db, tmp_path)
    copy_in(root / "To Sort" / "a.mp4", b"clip a", T0 - 3600)
    enqueued: list[uuid.UUID] = []
    await scan_once(db, library, enqueued)
    asset = (
        await db.execute(select(Asset).where(Asset.relative_path == "To Sort/a.mp4"))
    ).scalar_one()
    asset.availability = "missing"
    await db.commit()

    queue = WatchQueue(clock=Clock())
    assert await HotFolders(180, clock=Clock()).poll(db, queue) == 0
    await db.refresh(asset)
    assert asset.availability == "online"
    assert len(enqueued) == 2, "unchanged, so nothing is processed again"


# --- letter case ---------------------------------------------------------------


def test_a_folder_is_found_whatever_case_it_was_typed_in(tmp_path: Path) -> None:
    """The setting says `to sort`, the disk says `To Sort`. A Mac opens
    either, and paths catalogued under the typed spelling would be flagged
    missing by the next whole-library scan and the files catalogued twice.
    The disk's spelling is what comes back."""
    (tmp_path / "To Sort" / "Day 1").mkdir(parents=True)
    assert find_folder(tmp_path, "to sort") == "To Sort"
    assert find_folder(tmp_path, "TO SORT/day 1/") == "To Sort/Day 1"
    assert find_folder(tmp_path, "To Sort") == "To Sort"


def test_an_accented_name_matches_however_it_is_composed(tmp_path: Path) -> None:
    """macOS hands back decomposed names from some volumes (e + a combining
    accent) and a keyboard types the single letter; they are the same folder."""
    decomposed = "Café shoot"
    (tmp_path / decomposed).mkdir()
    assert find_folder(tmp_path, "Café Shoot") == decomposed


def test_an_exact_spelling_wins_and_a_toss_up_is_refused(tmp_path: Path) -> None:
    (tmp_path / "To Sort").mkdir()
    try:
        (tmp_path / "to sort").mkdir()
    except FileExistsError:  # a case-insensitive disk: there is no toss-up to test
        pytest.skip("this filesystem cannot hold two names that differ only by case")
    assert find_folder(tmp_path, "to sort") == "to sort"
    with pytest.raises(FolderProblem, match="exact spelling"):
        find_folder(tmp_path, "TO SORT")


def test_a_folder_that_is_not_there_names_the_ones_that_are(tmp_path: Path) -> None:
    for name in ("To Sort", "Coatesville", "Leghigh", ".Trashes"):
        (tmp_path / name).mkdir()
    with pytest.raises(FolderProblem) as refused:
        find_folder(tmp_path, "Lehigh")
    assert str(refused.value) == (
        "No folder 'Lehigh' in the library's top folder. "
        "Folders there: Coatesville, Leghigh, To Sort."
    )
    with pytest.raises(FolderProblem, match="hidden"):
        find_folder(tmp_path, ".Trashes")
    with pytest.raises(FolderProblem, match="without '..'"):
        find_folder(tmp_path, "To Sort/../..")


async def test_a_hot_folder_typed_in_another_case_catalogues_the_disk_spelling(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    library, root = await library_with_to_sort(db, tmp_path)
    library.hot_folders = ["to sort"]
    await db.commit()
    clock = Clock()
    queue = WatchQueue(clock=clock)
    copy_in(root / "To Sort" / "a.mp4", b"clip a", clock.now - 60)
    await run_loop(db, clock, queue, HotFolders(180, clock=clock), [], seconds=20)
    assert await paths(db) == {"To Sort/a.mp4"}


# --- an empty file ---------------------------------------------------------------


async def test_an_empty_file_is_reported_as_damaged_after_five_quiet_minutes(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """MVI_5243 came over as 0 bytes and sat in To Sort with no warning: the
    stability gate refused an empty file for ever, so it never got a row and
    nothing could report it. Too soon is wrong as well, since some tools put
    an empty file down before they write to it."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    copy_in(root / "To Sort" / "MVI_5243.MP4", b"", clock.now)

    await run_loop(db, clock, queue, folders, enqueued, seconds=295)
    assert await paths(db) == set(), "four minutes is not long enough to call it failed"

    await run_loop(db, clock, queue, folders, enqueued, seconds=120)
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.relative_path == "To Sort/MVI_5243.MP4"
    assert (asset.damaged, asset.processing_status) == ("zero length", DAMAGED_STATUS)
    assert asset.size_bytes == 0 and asset.partial_hash is None
    assert enqueued == [], "there is nothing in it to process"

    # Reported once: later passes see the same empty file and leave it.
    clock.now += 180
    assert await folders.poll(db, queue) == 0


async def test_an_empty_file_that_is_copied_again_becomes_an_ordinary_clip(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The fix for a damaged file is a fresh copy. It has to clear the
    verdict and go through the pipeline like any changed file, without
    waiting for a scheduled scan."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = root / "To Sort" / "MVI_5243.MP4"
    copy_in(clip, b"", clock.now - 600)
    await run_loop(db, clock, queue, folders, enqueued, seconds=20)
    damaged = (await db.execute(select(Asset))).scalar_one()
    assert damaged.damaged == "zero length"

    copy_in(clip, b"the whole clip this time", clock.now)
    await run_loop(db, clock, queue, folders, enqueued, seconds=220)

    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.id == damaged.id, "the same row, not a second one"
    assert (asset.damaged, asset.processing_status) == (None, "pending")
    assert asset.size_bytes == len(b"the whole clip this time") and asset.partial_hash
    assert enqueued == [asset.id]


async def test_a_clip_that_becomes_empty_is_marked_and_not_processed(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = root / "To Sort" / "a.mp4"
    copy_in(clip, b"a whole clip", clock.now - 60)
    await run_loop(db, clock, queue, folders, enqueued, seconds=20)
    assert len(enqueued) == 1

    copy_in(clip, b"", clock.now)  # a copy over it that failed
    await run_loop(db, clock, queue, folders, enqueued, seconds=600)
    asset = (await db.execute(select(Asset))).scalar_one()
    assert (asset.damaged, asset.processing_status) == ("zero length", DAMAGED_STATUS)
    assert asset.partial_hash is None
    assert len(enqueued) == 1, "nothing was queued for the empty file"
