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
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs
from test_scan import db, make_library, scan_once  # noqa: F401 - fixture

from framefound.config import HOT_FOLDER_SECONDS_MAX, HOT_FOLDER_SECONDS_MIN, Settings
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


@pytest.mark.parametrize("every", [HOT_FOLDER_SECONDS_MIN, 180, HOT_FOLDER_SECONDS_MAX])
@pytest.mark.parametrize("turn_costs", [0.0, 2.0, 4.0, 8.0])
async def test_a_file_copied_into_to_sort_is_catalogued_within_five_minutes(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    every: int,
    turn_costs: float,
) -> None:
    """The brief's done-when, at every interval the setting allows. Before,
    nothing looked at `To Sort` between scheduled scans, so a file copied
    there from another computer waited up to six hours or for someone to
    press Scan now.

    The loop is modelled as `main()` runs it: a turn does its work, which
    takes `turn_costs` seconds, and then sleeps five. So turns do not land
    on the interval, the pass can be a turn late, and the gate needs two
    more turns after it. Listing the folder over the network takes eight
    seconds more. The worst case is taken: the copy ends just after a pass
    has listed the folder, and that pass is itself off the five-second grid.
    An ideal loop (free turns, passes exactly on the interval) hid that the
    old maximum of 280 seconds missed five minutes once a turn cost two.
    """
    library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock(T0 + 1.3)
    queue = WatchQueue(clock=clock)
    folders = HotFolders(Settings(hot_folder_seconds=every).hot_folder_seconds, clock=clock)
    assert folders.every_seconds == every
    enqueued: list[uuid.UUID] = []
    real = hot.list_folder

    def slow_listing(*args: object) -> hot.Listing:
        listing = real(*args)  # type: ignore[arg-type]
        clock.now += 8.0
        return listing

    monkeypatch.setattr(hot, "list_folder", slow_listing)

    await scanner._take_in_new_files(db, queue, enqueued.append, folders)  # lists an empty folder
    copied_at = clock.now + 0.01
    copy_in(root / "To Sort" / "MVI_5218.MP4", b"canon clip from the road trip", copied_at)

    seen_at = None
    while clock.now - copied_at < 400:
        clock.now += turn_costs + scanner.POLL_SECONDS  # the rest of the turn, then the sleep
        await scanner._take_in_new_files(db, queue, enqueued.append, folders)
        if "To Sort/MVI_5218.MP4" in await paths(db):
            seen_at = clock.now + turn_costs  # the turn it was catalogued in has ended
            break

    assert seen_at is not None, "nobody pressed Scan now, and it was never catalogued"
    assert seen_at - copied_at < 300, f"took {seen_at - copied_at:.1f} s at every={every}"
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


def test_the_interval_stays_between_two_and_four_minutes() -> None:
    """Four minutes and not nearer five: the worst case is the interval
    plus three turns of the loop, and a turn on a busy share is not free
    (the test above)."""
    assert (HOT_FOLDER_SECONDS_MIN, HOT_FOLDER_SECONDS_MAX) == (120, 240)
    assert Settings().hot_folder_seconds == 180
    assert Settings(hot_folder_seconds=5).hot_folder_seconds == 120
    assert Settings(hot_folder_seconds=280).hot_folder_seconds == 240
    assert Settings(hot_folder_seconds=3600).hot_folder_seconds == 240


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


# --- one bad folder, one bad pass ------------------------------------------------


async def two_libraries(db: AsyncSession, tmp_path: Path) -> tuple[Path, Path]:  # noqa: F811
    """Alpha and Beta, each with a `To Sort`, listed in that order."""
    roots = []
    for name in ("Alpha", "Beta"):
        root = tmp_path / name
        (root / "To Sort").mkdir(parents=True)
        copy_in(root / "Sorted" / "old.mp4", b"sorted long ago", T0 - 86400)
        library = await make_library(db, root)
        library.name = name
        roots.append(root)
    await db.commit()
    return roots[0], roots[1]


async def turn_as_main_does(
    db: AsyncSession,  # noqa: F811
    clock: Clock,
    queue: WatchQueue,
    folders: HotFolders,
    enqueued: list[uuid.UUID],
    *,
    seconds: int,
) -> list[Exception]:
    """`run_loop`, with the scanner's own handling of a turn that fails: it
    is logged and the loop sleeps and turns again. Returns what was raised."""
    raised: list[Exception] = []
    start = clock.now
    for step in range(0, seconds + 1, int(scanner.POLL_SECONDS)):
        clock.now = start + step
        try:
            await scanner._take_in_new_files(db, queue, enqueued.append, folders)
        except Exception as error:  # noqa: BLE001 - as main() does
            raised.append(error)
            await db.rollback()
    return raised


async def test_a_hot_folder_that_cannot_be_entered_does_not_cost_the_other_libraries(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A folder that shows in its parent's listing and cannot be entered (no
    rights on the share, or the share dropped at that moment) raised out of
    the pass. Every library after it in name order was not listed, on every
    pass, for as long as it lasted."""
    alpha, beta = await two_libraries(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    copy_in(beta / "To Sort" / "MVI_5301.MP4", b"a clip for the library that is fine", T0 - 60)
    shut = str(alpha / "To Sort") + os.sep
    real_stat = os.stat

    def refusing(path: object, *args: object, **kwargs: object) -> os.stat_result:
        # Root ignores permission bits, so the refusal is put in by hand.
        if str(path).startswith(shut):
            raise PermissionError(13, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", refusing)
    with pytest.raises(FolderProblem, match="'To Sort' cannot be read right now."):
        find_folder(alpha, "To Sort")

    with capture_logs() as logged:
        raised = await turn_as_main_does(db, clock, queue, folders, enqueued, seconds=600)

    assert raised == []
    assert await paths(db) == {"To Sort/MVI_5301.MP4"}, "Beta's clip, with nobody pressing Scan now"
    said = [entry for entry in logged if entry["event"] == "hot.folder_problem"]
    assert [(e["library"], e["folder"]) for e in said] == [("Alpha", "To Sort")], "said once"
    assert said[0]["reason"] == "'To Sort' cannot be read right now."


async def test_a_fault_in_one_librarys_listing_is_said_once_and_the_rest_are_listed(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whatever goes wrong while one folder is listed, the next folder and
    the next library still get their pass."""
    _alpha, beta = await two_libraries(db, tmp_path)
    alpha_library = (await db.execute(select(Library).where(Library.name == "Alpha"))).scalar_one()
    alpha_library.hot_folders = ["To Sort", "Sorted"]
    await db.commit()
    copy_in(beta / "To Sort" / "b.mp4", b"clip b", T0 - 60)
    real = hot.list_folder

    def faulty(root: Path, folder: str, *rest: object) -> hot.Listing:
        if root.name == "Alpha" and folder == "To Sort":
            raise RuntimeError("the share answered with something nobody planned for")
        return real(root, folder, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(hot, "list_folder", faulty)
    folders = HotFolders(180, clock=Clock())
    queue = WatchQueue(clock=Clock())
    with capture_logs() as logged:
        for _ in range(3):
            # Alpha/Sorted (old.mp4) and Beta/To Sort (b.mp4) are still listed.
            assert await folders.poll(db, queue) == 2
    said = [entry for entry in logged if entry["event"] == "hot.folder_problem"]
    assert len(said) == 1 and said[0]["log_level"] == "warning"
    assert (said[0]["library"], said[0]["folder"]) == ("Alpha", "To Sort")
    assert "RuntimeError" in said[0]["reason"]

    # Right again: said once more, and listed.
    monkeypatch.setattr(hot, "list_folder", real)
    with capture_logs() as logged:
        await folders.poll(db, queue)
    assert [e["event"] for e in logged if e["event"].startswith("hot.folder")] == ["hot.folder_ok"]


async def test_a_pass_that_fails_is_tried_again_at_the_next_interval_not_every_turn(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pass is marked as done before its work. Marked after, a pass that
    raises (here the database, which is the one thing a pass does not catch
    for itself) is tried again on every five-second turn of the loop."""
    await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    tried: list[float] = []

    async def failing(db: AsyncSession, queue: WatchQueue) -> int:  # noqa: F811
        tried.append(clock.now - T0)
        raise OperationalError("SELECT libraries", {}, Exception("the database went away"))

    monkeypatch.setattr(folders, "poll", failing)
    raised = await turn_as_main_does(db, clock, queue, folders, [], seconds=60)
    assert tried == [0.0], "once, then not again inside the interval"
    assert len(raised) == 1

    await turn_as_main_does(db, clock, queue, folders, [], seconds=300)
    assert tried == [0.0, 180.0, 360.0]


async def test_a_database_fault_leaves_the_pass_for_the_caller_to_roll_back(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pass shares its session with the loop, and with a scan between
    its batches. After a database error that session has to be rolled back,
    and only the caller knows what else it holds (scan.py `_give_way`), so
    this one fault is not swallowed."""
    await library_with_to_sort(db, tmp_path)
    folders = HotFolders(180, clock=Clock())

    async def failing(*args: object) -> int:
        raise OperationalError("SELECT assets", {}, Exception("the database went away"))

    monkeypatch.setattr(folders, "_poll_folder", failing)
    with pytest.raises(OperationalError):
        await folders.poll(db, WatchQueue(clock=Clock()))


# --- a date ahead of the clock, a copy that was still running -----------------------


async def test_a_file_dated_ahead_of_the_clock_is_still_catalogued_in_time(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A camera whose clock runs an hour fast, and footage copied with its
    date kept. The gate asked for a date at least ten seconds old, so the
    file waited, unsaid, until the server's clock passed the camera's."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    await scanner._take_in_new_files(db, queue, enqueued.append, folders)  # lists an empty folder
    copied_at = clock.now + 1
    copy_in(root / "To Sort" / "MVI_5250.MP4", b"shot ten minutes ago", copied_at + 3000)

    with capture_logs() as logged:
        seen_at = await run_loop(
            db, clock, queue, folders, enqueued, seconds=600, until="To Sort/MVI_5250.MP4"
        )

    assert seen_at is not None, "never catalogued"
    assert seen_at - copied_at <= 180 + 2 * scanner.WATCH_MIN_AGE_SECONDS, (
        "an interval and the gate"
    )
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.processing_status == "pending" and enqueued == [asset.id]
    said = [entry for entry in logged if entry["event"] == "stability.dated_ahead_of_clock"]
    assert len(said) == 1 and 2700 < said[0]["ahead_seconds"] <= 3000

    # Catalogued with its date as it is, so later passes see nothing new.
    clock.now += 180
    assert await folders.poll(db, queue) == 0


async def test_a_file_catalogued_while_its_copy_was_still_running_is_read_again_when_it_ends(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The limit of the two-look gate, and how it heals. A copier that sets
    the full length first and then stalls for the gate's ten seconds looks
    finished: same size, same date, twice. The file is catalogued with half
    its bytes, and the damage check may mark it. When the copy ends the size
    is the same but the date is later, so the next pass sees a changed file:
    it is read again, loses the mark and goes through processing again."""
    _library, root = await library_with_to_sort(db, tmp_path)
    clock = Clock()
    queue = WatchQueue(clock=clock)
    folders = HotFolders(180, clock=clock)
    enqueued: list[uuid.UUID] = []
    clip = root / "To Sort" / "MVI_5249.MP4"
    whole = bytes(range(256)) * 16 * 1024  # 4 MiB: past the two ends the hash reads
    half = whole[: len(whole) // 2] + bytes(len(whole) // 2)  # full length, second half unwritten
    copy_in(clip, half, clock.now - 30)

    await run_loop(db, clock, queue, folders, enqueued, seconds=20)  # the stall
    asset = (await db.execute(select(Asset))).scalar_one()
    assert asset.size_bytes == len(whole), "catalogued at its full length, half written"
    hash_of_the_half = asset.partial_hash
    # What the metadata stage does with an MP4 whose index has not arrived.
    asset.damaged = "the file ends before its index"
    asset.processing_status = DAMAGED_STATUS
    await db.commit()

    copy_in(clip, whole, clock.now + 40)  # the copy ends: same size, a later date
    clock.now += 45
    await run_loop(db, clock, queue, folders, enqueued, seconds=220)

    await db.refresh(asset)
    assert asset.size_bytes == len(whole)
    assert asset.partial_hash and asset.partial_hash != hash_of_the_half, "read again"
    assert (asset.damaged, asset.processing_status) == (None, "pending")
    assert enqueued == [asset.id, asset.id], "processed again, as the whole file"


async def test_the_catalogue_is_asked_for_the_folder_as_it_is_spelled(
    db: AsyncSession,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare LIKE takes `to sort/` for `To Sort/` on SQLite (these tests)
    and not on PostgreSQL (production). The exact prefix is asked for as
    well, so both databases pick the same rows (media/folders.py `under`)."""
    _library, root = await library_with_to_sort(db, tmp_path)
    copy_in(root / "To Sort" / "a.mp4", b"clip a", T0 - 60)
    asked: list[str] = []
    real = db.execute

    async def spying(statement: object, *args: object, **kwargs: object) -> object:
        asked.append(str(statement))
        return await real(statement, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(db, "execute", spying)
    assert await HotFolders(180, clock=Clock()).poll(db, WatchQueue(clock=Clock())) == 1
    (of_assets,) = [text for text in asked if "FROM assets" in text]
    assert "LIKE" in of_assets and "substr(assets.relative_path" in of_assets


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
