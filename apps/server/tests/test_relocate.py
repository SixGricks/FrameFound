"""A file moved before its jobs ran is found where it went, not called missing.

On Dec 10 a shoot was copied into GELCO's `To Sort`, catalogued, and its jobs
queued. Then the files were sorted into Course/Year/Kind folders before the
jobs ran. Every job looked at the path in the catalogue, found nothing there,
flagged its asset missing and skipped. The scanner would have re-bound each
row, but only at its next walk of the folders the files went to, hours later.

Real files in a temp library, and the task shell building its own engine from
settings as it does in production (tests/test_jobs.py). Time is stepped, not
slept through: what a worker remembers between searches takes a clock.
"""

import os
import time
import unicodedata
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from structlog.testing import capture_logs

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import Asset, Job, Library, Scan
from framefound.processing import tasks as task_module
from framefound.scanner import relocate
from framefound.scanner.identity import partial_hash
from framefound.scanner.scan import run_scan
from framefound.storage import worker_roots
from framefound.storage.stores import BULK_STORE_MARKER

# Long ago, so a scan takes every file here as finished with.
OLD = time.time() - 3600
CLIP = b"crew seaming sod on the new tee " * 64


class Clock:
    """The time a worker's memory is told it is."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Env:
    factory: async_sessionmaker[AsyncSession]
    root: Path
    tmp: Path
    library_id: uuid.UUID
    clock: Clock
    # Every search that ran: what was looked for, and how it ended.
    searches: list[tuple[Any, Any]]
    jobs_seen: set[uuid.UUID] = field(default_factory=set)


def put(path: Path, content: bytes = CLIP) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (OLD, OLD))
    return path


@pytest.fixture()
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Env]:
    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", db_url)
    for name in (
        "FRAMEFOUND_ROOT_MAP",
        "FRAMEFOUND_RELOCATE_SECONDS",
        "FRAMEFOUND_RELOCATE_MAX_DIRS",
        "FRAMEFOUND_RELOCATE_REMEMBER_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()

    # A worker's memory is the process's; each test gets its own, on a clock
    # the test moves.
    clock = Clock()
    monkeypatch.setattr(relocate, "memory", relocate.Memory(clock))
    searches: list[tuple[Any, Any]] = []
    real_search = relocate._search

    def recording(wanted: Any, clock_: Any) -> Any:
        searched = real_search(wanted, clock_)
        searches.append((wanted, searched))
        return searched

    monkeypatch.setattr(relocate, "_search", recording)

    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    root = tmp_path / "GELCO"
    (root / "To Sort").mkdir(parents=True)
    # Something else on the share, so its root is not an empty mountpoint.
    put(root / "Coatesville" / "2025" / "Drone" / "old.mp4", b"sorted long ago")
    async with factory() as db:
        library = Library(name="GELCO", root_path=str(root))
        db.add(library)
        await db.commit()
        library_id = library.id

    yield Env(factory, root, tmp_path, library_id, clock, searches)
    await engine.dispose()
    get_settings.cache_clear()


async def catalogue(
    env: Env, rel: str, content: bytes = CLIP, *, on_disk: bool = True, **fields: Any
) -> uuid.UUID:
    """The row a scan leaves for a file of this content at `rel`, and (unless
    `on_disk` is off) the file itself."""
    if on_disk:
        put(env.root / rel, content)
    scratch = put(env.tmp / "scratch" / uuid.uuid4().hex, content)
    values: dict[str, Any] = {
        "library_id": env.library_id,
        "relative_path": rel,
        "filename": rel.rsplit("/", 1)[-1],
        "extension": rel.rsplit(".", 1)[-1].lower(),
        "media_type": "video",
        "size_bytes": len(content),
        "mtime": datetime.fromtimestamp(OLD, tz=UTC),
        "partial_hash": partial_hash(scratch) if content else None,
        "availability": "online",
        "processing_status": "pending",
    }
    values.update(fields)
    async with env.factory() as db:
        asset = Asset(**values)
        db.add(asset)
        await db.commit()
        return asset.id


def move(env: Env, was: str, now: str) -> Path:
    """Sort a file into another folder, as Finder or `mv` does: same bytes,
    same name unless `now` says otherwise, same modification time."""
    target = env.root / now
    target.parent.mkdir(parents=True, exist_ok=True)
    (env.root / was).rename(target)
    return target


async def run_job(env: Env, asset_id: uuid.UUID) -> tuple[list[Path], Job]:
    """One job for the asset through the task shell: the paths its stage was
    handed (none when it was skipped) and the job row it left."""
    seen: list[Path] = []

    async def handler(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
        seen.append(path)

    await task_module._with_asset("unit_test_task", asset_id, handler)
    async with env.factory() as db:
        jobs = (await db.execute(select(Job))).scalars().all()
    (job,) = [row for row in jobs if row.id not in env.jobs_seen]
    env.jobs_seen.add(job.id)
    return seen, job


async def row(env: Env, asset_id: uuid.UUID) -> Asset:
    async with env.factory() as db:
        asset = await db.get(Asset, asset_id)
    assert asset is not None
    return asset


async def scan_library(env: Env) -> Scan:
    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        scan = Scan(library_id=library.id, status="pending")
        db.add(scan)
        await db.commit()
        await run_scan(db, scan, library, lambda asset_id: None)
        return scan


# --- The Dec 10 case ---------------------------------------------------------


async def test_a_file_sorted_into_its_folder_before_its_job_runs_is_found(env: Env) -> None:
    """The job read `To Sort/DJI_0027.MP4` from the row, found nothing there
    and skipped, and the asset was flagged missing though the clip was three
    folders away. Now the row follows the file and the stage runs on it."""
    asset_id = await catalogue(env, "To Sort/DJI_0027.MP4")
    sorted_to = move(env, "To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")

    with capture_logs() as logs:
        seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()]
    assert (job.status, job.error) == ("succeeded", None)
    asset = await row(env, asset_id)
    assert asset.relative_path == "Coatesville/2026/Drone/DJI_0027.MP4"
    assert asset.filename == "DJI_0027.MP4"
    assert asset.availability == "online"
    assert asset.last_verified_at is not None
    assert asset.mtime.replace(tzinfo=UTC).timestamp() == pytest.approx(OLD, abs=1)
    rebound = [entry for entry in logs if entry["event"] == "relocate.rebound"]
    assert [(entry["was"], entry["now"]) for entry in rebound] == [
        ("To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")
    ]

    # The asset's other jobs find the file where the row now says it is.
    seen, job = await run_job(env, asset_id)
    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
    assert len(env.searches) == 1


async def test_a_row_a_job_re_bound_is_what_a_scan_would_have_made(env: Env) -> None:
    """A row re-bound by a job and the file a scan then walks past must be
    one thing: no second asset for the clip, nothing flagged missing."""
    asset_id = await catalogue(env, "To Sort/DJI_0027.MP4")
    move(env, "To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")
    await run_job(env, asset_id)

    scan = await scan_library(env)

    # The one new file is the neighbour the fixture put on the share.
    assert (scan.files_new, scan.files_moved, scan.files_missing) == (1, 0, 0)
    async with env.factory() as db:
        clips = (
            (await db.execute(select(Asset).where(Asset.filename == "DJI_0027.MP4")))
            .scalars()
            .all()
        )
    assert [(clip.id, clip.availability) for clip in clips] == [(asset_id, "online")]


async def test_a_file_a_scan_already_flagged_missing_comes_back_when_a_job_finds_it(
    env: Env,
) -> None:
    """A scan of `To Sort` after the sort flags everything that left it. A
    job that then finds the clip must not leave it flagged."""
    asset_id = await catalogue(env, "To Sort/MVI_5218.MP4", availability="missing")
    move(env, "To Sort/MVI_5218.MP4", "Coatesville/2026/Ground/MVI_5218.MP4")

    seen, job = await run_job(env, asset_id)

    assert len(seen) == 1 and job.status == "succeeded"
    assert (await row(env, asset_id)).availability == "online"


async def test_a_name_a_mac_and_a_nas_spell_differently_is_still_found(env: Env) -> None:
    """An accented name can be stored composed by one machine and decomposed
    by another. The content decides whether it is the file; the name only
    picks which files are worth opening."""
    composed = unicodedata.normalize("NFC", "Café.mp4")
    decomposed = unicodedata.normalize("NFD", "Café.mp4")
    assert composed != decomposed
    asset_id = await catalogue(env, f"To Sort/{composed}")
    sorted_to = move(env, f"To Sort/{composed}", f"Lehigh/2026/Interview/{decomposed}")

    seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
    asset = await row(env, asset_id)
    assert asset.relative_path == f"Lehigh/2026/Interview/{decomposed}"
    assert asset.filename == decomposed, "the catalogue holds the disk's own spelling"


async def test_the_job_row_says_running_while_the_stage_works_on_a_found_file(env: Env) -> None:
    """Finding the file saves the asset's row at once, and the job's row is
    saved with it as it stands. It stood at "skipped", set while the file
    looked gone: a worker killed in the stage that followed would have left
    a job that reads as skipped, and the count of worker deaths that stops a
    redelivery loop reads the rows left "running"."""
    asset_id = await catalogue(env, "To Sort/MVI_5248.MP4")
    move(env, "To Sort/MVI_5248.MP4", "Metedeconk/2026/Interview/MVI_5248.MP4")
    while_it_ran: list[str] = []

    async def stage(db: AsyncSession, asset: Asset, library: Library, path: Path) -> None:
        async with env.factory() as onlooker:
            while_it_ran.extend((await onlooker.execute(select(Job.status))).scalars().all())

    await task_module._with_asset("transcribe_asset", asset_id, stage)

    assert while_it_ran == ["running"]
    async with env.factory() as db:
        assert (await db.execute(select(Job.status))).scalars().all() == ["succeeded"]


async def test_the_metadata_stage_reads_a_photograph_from_where_it_was_sorted_to(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stage itself, not a stand-in for it: on Dec 10 no photograph sorted
    out of `To Sort` got its dimensions read, and none of the stages that
    follow was queued. The real stage saves its own progress part way
    through, after the row has been moved under it."""
    from PIL import Image

    still = env.tmp / "still.png"
    Image.new("RGB", (48, 32), (40, 110, 60)).save(still)
    asset_id = await catalogue(
        env, "To Sort/IMG_0612.PNG", still.read_bytes(), media_type="image", extension="png"
    )
    move(env, "To Sort/IMG_0612.PNG", "Coatesville/2026/Stills/IMG_0612.PNG")
    queued: list[str] = []
    for name in ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"):
        monkeypatch.setattr(getattr(task_module, name), "delay", queued.append)

    await task_module._with_asset("extract_metadata", asset_id, task_module._extract)

    asset = await row(env, asset_id)
    assert (asset.width, asset.height) == (48, 32)
    assert (asset.processing_status, asset.availability) == ("ready", "online")
    assert asset.relative_path == "Coatesville/2026/Stills/IMG_0612.PNG"
    assert queued == [str(asset_id)]
    async with env.factory() as db:
        assert (await db.execute(select(Job.status, Job.error))).all() == [("succeeded", None)]


# --- A file that is really gone ----------------------------------------------


async def test_a_deleted_file_is_flagged_missing_and_looked_for_once(env: Env) -> None:
    """A deleted file must still end up flagged missing, with the job
    skipped. And the several jobs that wait for one file must not each walk
    the share for it: the second inside a few minutes takes the first's word."""
    asset_id = await catalogue(env, "To Sort/MVI_5240.MP4")
    (env.root / "To Sort" / "MVI_5240.MP4").unlink()

    seen, first = await run_job(env, asset_id)

    assert seen == []
    assert first.status == "skipped" and first.finished_at is not None
    assert (first.error or "").startswith("Original file is not reachable")
    assert "no file of that name and size" in (first.error or "")
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/MVI_5240.MP4")
    assert len(env.searches) == 1 and env.searches[0][1].whole

    env.clock.now += 120
    seen, second = await run_job(env, asset_id)

    assert seen == [] and second.status == "skipped"
    assert "not looked for again yet" in (second.error or "")
    assert len(env.searches) == 1, "the second job must not search again"

    # Past the few minutes the answer is trusted for, it is looked for again,
    # and found if it has turned up.
    put(env.root / "Lehigh" / "2026" / "Ground" / "MVI_5240.MP4")
    env.clock.now += 181
    seen, third = await run_job(env, asset_id)

    assert len(seen) == 1 and third.status == "succeeded"
    assert len(env.searches) == 2
    assert (await row(env, asset_id)).availability == "online"


async def test_a_renamed_file_is_left_to_the_next_scan(env: Env) -> None:
    """Only files of the same name are opened, so a file renamed on the way
    is not found by a job. The scan reads every file whatever it is called,
    and must still bring the same asset back."""
    asset_id = await catalogue(env, "To Sort/MVI_5219.MP4")
    move(env, "To Sort/MVI_5219.MP4", "Coatesville/2026/Interview/Corey on Edgewood.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    assert (await row(env, asset_id)).availability == "missing"

    scan = await scan_library(env)

    assert scan.files_moved == 1
    asset = await row(env, asset_id)
    assert asset.relative_path == "Coatesville/2026/Interview/Corey on Edgewood.MP4"
    assert asset.availability == "online"


# --- Not the same file --------------------------------------------------------


async def test_two_files_with_the_same_name_and_size_are_not_confused(env: Env) -> None:
    """Every drone card starts again at DJI_0001. A clip of the same name
    and the same length in a nearer folder is another flight: the row must
    go to the file with the same content, further away."""
    ours = b"A" * 4096
    theirs = b"B" * 4096
    asset_id = await catalogue(env, "To Sort/DJI_0001.MP4", ours)
    put(env.root / "Coatesville" / "2025" / "Drone" / "DJI_0001.MP4", theirs)
    sorted_to = move(env, "To Sort/DJI_0001.MP4", "Lehigh/2026/Drone/DJI_0001.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
    assert (await row(env, asset_id)).relative_path == "Lehigh/2026/Drone/DJI_0001.MP4"


async def test_a_file_that_only_looks_the_same_is_not_taken(env: Env) -> None:
    """Same name, same size, other content, and the real file deleted: the
    row must not be handed another clip's bytes."""
    asset_id = await catalogue(env, "To Sort/DJI_0001.MP4", b"A" * 4096)
    (env.root / "To Sort" / "DJI_0001.MP4").unlink()
    put(env.root / "Lehigh" / "2026" / "Drone" / "DJI_0001.MP4", b"B" * 4096)

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/DJI_0001.MP4")


async def test_only_files_of_the_same_name_and_size_are_opened(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Comparing content means reading two megabytes of a file over the
    share. Every drone folder has a DJI_0001.MP4: opening each would make
    one search cost what a scan does, when the listing gives the name and a
    stat gives the size."""
    opened: list[str] = []

    def recording(path: Path) -> str:
        opened.append(path.relative_to(env.root).as_posix())
        return partial_hash(path)

    monkeypatch.setattr(relocate, "partial_hash", recording)
    asset_id = await catalogue(env, "To Sort/DJI_0001.MP4", b"A" * 4096)
    put(env.root / "Coatesville" / "2025" / "Drone" / "DJI_0001.MP4", b"B" * 5000)
    # The same bytes under another name: a renamed file is the scan's to find.
    put(env.root / "Coatesville" / "2025" / "Drone" / "DJI_0002.MP4", b"A" * 4096)
    move(env, "To Sort/DJI_0001.MP4", "Lehigh/2026/Drone/DJI_0001.MP4")

    seen, job = await run_job(env, asset_id)

    assert len(seen) == 1 and job.status == "succeeded"
    assert opened == ["Lehigh/2026/Drone/DJI_0001.MP4"]


async def test_an_empty_file_is_never_matched(env: Env) -> None:
    """Every empty file has the same size and the same hash. MVI_5243 came
    over as 0 bytes: its row must never be bound to some other empty file
    that happens to share its name."""
    asset_id = await catalogue(env, "To Sort/MVI_5243.MP4", b"", on_disk=False)
    put(env.root / "Coatesville" / "2026" / "Ground" / "MVI_5243.MP4", b"")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    assert "empty" in (job.error or "")
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/MVI_5243.MP4")
    assert env.searches == []


# --- What a copy leaves behind ------------------------------------------------


async def test_what_a_copy_then_delete_leaves_behind_is_not_re_bound(env: Env) -> None:
    """Copied into its folder, catalogued there as a new asset, and the
    first file deleted: the old row is a leftover. Re-binding it would put
    two rows on one file, or fight the row that is already right."""
    content = b"interview at Metedeconk " * 100
    leftover = await catalogue(env, "To Sort/MVI_5249.MP4", content)
    copy = await catalogue(env, "Metedeconk/2026/Interview/MVI_5249.MP4", content)
    (env.root / "To Sort" / "MVI_5249.MP4").unlink()

    seen, job = await run_job(env, leftover)

    assert seen == [] and job.status == "skipped"
    assert "'Metedeconk/2026/Interview/MVI_5249.MP4'" in (job.error or "")
    assert "what a copy leaves" in (job.error or "") and "not re-bound" in (job.error or "")
    old = await row(env, leftover)
    assert (old.availability, old.relative_path) == ("missing", "To Sort/MVI_5249.MP4")
    kept = await row(env, copy)
    assert (kept.availability, kept.relative_path) == (
        "online",
        "Metedeconk/2026/Interview/MVI_5249.MP4",
    )
    assert env.searches == [], "known from the catalogue: the share is not walked"


async def test_a_twin_whose_own_file_is_gone_does_not_stop_the_search(env: Env) -> None:
    """A second row with the same content is only a reason to hold back
    when its file is really there. One that is gone itself says nothing
    about where this file went."""
    content = b"the same card read twice " * 100
    asset_id = await catalogue(env, "To Sort/MVI_5250.MP4", content)
    await catalogue(env, "Card B/MVI_5250.MP4", content, on_disk=False)
    sorted_to = move(env, "To Sort/MVI_5250.MP4", "Metedeconk/2026/Interview/MVI_5250.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"


async def test_a_path_another_row_already_holds_is_not_taken(env: Env) -> None:
    """The file is where another row says its own file is (that row is out
    of date, and the next scan will see it). Binding this row there too
    would break the rule that one path is one asset."""
    asset_id = await catalogue(env, "To Sort/MVI_5220.MP4")
    other = await catalogue(
        env, "Coatesville/2026/Ground/MVI_5220.MP4", b"what used to be here", on_disk=False
    )
    move(env, "To Sort/MVI_5220.MP4", "Coatesville/2026/Ground/MVI_5220.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    assert (await row(env, asset_id)).relative_path == "To Sort/MVI_5220.MP4"
    assert (await row(env, other)).relative_path == "Coatesville/2026/Ground/MVI_5220.MP4"


async def test_a_held_path_is_passed_over_and_the_search_goes_on(env: Env) -> None:
    """A clip kept twice: the second copy has its own row, which an old scan
    flagged missing though the file is back. Meeting that copy first must
    not end the search. It is another asset's file, and this one's is
    further on."""
    content = b"kept twice on purpose " * 100
    asset_id = await catalogue(env, "To Sort/MVI_5223.MP4", content)
    kept = await catalogue(env, "To Sort/Keep/MVI_5223.MP4", content, availability="missing")
    sorted_to = move(env, "To Sort/MVI_5223.MP4", "Lehigh/2026/Ground/MVI_5223.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
    assert (await row(env, asset_id)).relative_path == "Lehigh/2026/Ground/MVI_5223.MP4"
    assert (await row(env, kept)).relative_path == "To Sort/Keep/MVI_5223.MP4"


async def test_a_path_held_under_another_spelling_is_not_taken_either(env: Env) -> None:
    """The same, when the two rows spell the name differently (`.mp4`
    against `.MP4`), so the held path is only met once the file is found."""
    asset_id = await catalogue(env, "To Sort/MVI_5221.mp4")
    await catalogue(
        env, "Coatesville/2026/Ground/MVI_5221.MP4", b"what used to be here", on_disk=False
    )
    move(env, "To Sort/MVI_5221.mp4", "Coatesville/2026/Ground/MVI_5221.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    assert "already holds that path" in (job.error or "")
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/MVI_5221.mp4")


async def test_a_path_catalogued_between_the_look_and_the_save_is_not_fought_over(
    env: Env,
) -> None:
    """The scanner is another process, and can catalogue the file's new path
    in the moment between this job finding it and saving the row. The save
    is then refused; the job must end skipped with its row intact, not die
    on the database's error or leave a row that says it is still running."""
    asset_id = await catalogue(env, "To Sort/MVI_5222.MP4")
    move(env, "To Sort/MVI_5222.MP4", "Coatesville/2026/Ground/MVI_5222.MP4")
    scanner_side = create_engine(f"sqlite:///{(env.tmp / 'test.db').as_posix()}")
    raced: list[uuid.UUID] = []

    def scanner_gets_there_first(session: Session, *_: object) -> None:
        ours = [o for o in session.dirty if isinstance(o, Asset) and o.id == asset_id]
        if raced or not ours or ours[0].relative_path == "To Sort/MVI_5222.MP4":
            return
        raced.append(uuid.uuid4())
        with Session(scanner_side) as other:
            other.add(
                Asset(
                    id=raced[0],
                    library_id=env.library_id,
                    relative_path="Coatesville/2026/Ground/MVI_5222.MP4",
                    filename="MVI_5222.MP4",
                    extension="mp4",
                    media_type="video",
                    size_bytes=1,
                    mtime=datetime.now(UTC),
                )
            )
            other.commit()

    event.listen(Session, "before_flush", scanner_gets_there_first)
    try:
        seen, job = await run_job(env, asset_id)
    finally:
        event.remove(Session, "before_flush", scanner_gets_there_first)
        scanner_side.dispose()

    assert raced, "the test did not get its row in before the save"
    assert seen == []
    assert job.status == "skipped" and job.finished_at is not None
    assert "already holds that path" in (job.error or "")
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/MVI_5222.MP4")
    assert (await row(env, raced[0])).relative_path == "Coatesville/2026/Ground/MVI_5222.MP4"


# --- Where it may look ---------------------------------------------------------


def _hidden(env: Env) -> str:
    return ".Trashes/MVI_5230.MP4"


def _excluded(env: Env) -> str:
    return "Exports/MVI_5230.MP4"


def _own_storage(env: Env) -> str:
    (env.root / "Framefound").mkdir()
    (env.root / "Framefound" / BULK_STORE_MARKER).write_text("store")
    return "Framefound/proxies/MVI_5230.MP4"


def _through_a_link(env: Env) -> str:
    outside = env.tmp / "another share"
    outside.mkdir()
    (env.root / "Linked").symlink_to(outside, target_is_directory=True)
    return "Linked/MVI_5230.MP4"


@pytest.mark.parametrize("place", [_hidden, _excluded, _own_storage, _through_a_link])
async def test_the_search_keeps_out_of_what_a_scan_keeps_out_of(env: Env, place: Any) -> None:
    """A row bound to a file the scan never reads (the Trash, a folder the
    library excludes, FrameFound's own storage, another share behind a link)
    would be flagged missing by the very next scan, after a job had already
    run on something that is not footage."""
    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        library.exclude_globs = ["Exports"]
        await db.commit()
    asset_id = await catalogue(env, "To Sort/MVI_5230.MP4")
    went_to = env.root / place(env)
    move(env, "To Sort/MVI_5230.MP4", str(went_to.relative_to(env.root)))
    assert went_to.is_file()

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("missing", "To Sort/MVI_5230.MP4")


def _wanted(root: Path, home: str, **changes: Any) -> Any:
    """A search for a file nobody has, so the walk reads everything."""
    values: dict[str, Any] = {
        "root": root,
        "name": "nowhere.mp4",
        "size": 1,
        "phash": "0" * 64,
        "home": tuple(home.split("/")) if home else (),
        "include_exts": frozenset({"mp4"}),
        "exclude_globs": (),
        "taken": frozenset(),
        "known_places": (),
        "walk": True,
        "max_dirs": 1000,
        "seconds": 1000.0,
    }
    values.update(changes)
    return relocate._Wanted(**values)


@pytest.fixture()
def listed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[tuple[Path, list[str]]]:
    """A small share laid out as GELCO's is, and the folders a search lists
    in it, in the order it lists them ('' is the top)."""
    root = tmp_path / "share"
    for folder in (
        "To Sort/Later",
        "Coatesville/2025/Drone",
        "Coatesville/2026/Drone",
        "Lehigh/2026/Ground",
    ):
        (root / folder).mkdir(parents=True)
    order: list[str] = []
    real_scandir = os.scandir

    def recording(path: Any) -> Any:
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        order.append("" if rel == "." else rel)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", recording)
    yield root, order


def test_the_nearest_places_are_searched_first(listed: tuple[Path, list[str]]) -> None:
    """A sort moves a file a few folders, and a NAS share has thousands. The
    walk has a budget, so the order decides what is found: outwards from the
    folder the file was in, not top to bottom."""
    root, order = listed

    searched = relocate._search(_wanted(root, "To Sort"))

    assert searched.whole and searched.rel is None
    assert order == [
        "",
        "To Sort",
        "To Sort/Later",
        "Coatesville",
        "Lehigh",
        "Coatesville/2025",
        "Coatesville/2026",
        "Lehigh/2026",
        "Coatesville/2025/Drone",
        "Coatesville/2026/Drone",
        "Lehigh/2026/Ground",
    ]

    order.clear()
    relocate._search(_wanted(root, "Coatesville/2026/Drone"))

    assert order == [
        "",
        "Coatesville",
        "Coatesville/2026",
        "Coatesville/2026/Drone",
        "Coatesville/2025",
        "Lehigh",
        "To Sort",
        "Coatesville/2025/Drone",
        "Lehigh/2026",
        "To Sort/Later",
        "Lehigh/2026/Ground",
    ]


def test_the_search_stops_at_its_folder_budget(listed: tuple[Path, list[str]]) -> None:
    """Without a limit, one deleted file would cost a walk of an 18 TB
    share. The walk must list no more folders than it is allowed."""
    root, order = listed

    searched = relocate._search(_wanted(root, "To Sort", max_dirs=4))

    assert order == ["", "To Sort", "To Sort/Later", "Coatesville"]
    assert (searched.folders, searched.whole, searched.rel) == (4, False, None)


def test_the_search_stops_at_its_time_budget(listed: tuple[Path, list[str]]) -> None:
    """A share that answers slowly must not hold a worker for as long as
    the folder budget takes: the clock stops the walk too."""
    root, order = listed
    ticks = iter(range(1000))

    # Every look at the clock is a second later: a slow share.
    searched = relocate._search(_wanted(root, "To Sort", seconds=3.0), lambda: float(next(ticks)))

    assert order == ["", "To Sort"]
    assert (searched.folders, searched.whole, searched.rel) == (2, False, None)
    assert searched.seconds >= 3.0


async def test_a_file_beyond_the_budget_is_reported_as_not_searched_to_the_end(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a budget stops the walk the job row must say the search was cut
    short, not that the file is nowhere: the two call for different things."""
    monkeypatch.setenv("FRAMEFOUND_RELOCATE_MAX_DIRS", "4")
    get_settings.cache_clear()
    asset_id = await catalogue(env, "To Sort/DJI_0059.MP4")
    move(env, "To Sort/DJI_0059.MP4", "Lehigh/2026/Drone/DJI_0059.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and job.status == "skipped"
    assert "stopped after 4 folders" in (job.error or "")
    assert (await row(env, asset_id)).availability == "missing"
    assert [(s.folders, s.whole) for _, s in env.searches] == [(4, False)]

    # The budget was all that stood between the job and the file.
    monkeypatch.setenv("FRAMEFOUND_RELOCATE_MAX_DIRS", "100")
    get_settings.cache_clear()
    env.clock.now += 301
    seen, job = await run_job(env, asset_id)

    assert len(seen) == 1 and job.status == "succeeded"


async def test_a_budget_of_nothing_switches_the_search_off(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the search switched off a moved file is treated as it always
    was: flagged missing at once, in the words the job row always used."""
    monkeypatch.setenv("FRAMEFOUND_RELOCATE_SECONDS", "0")
    get_settings.cache_clear()
    asset_id = await catalogue(env, "To Sort/DJI_0063.MP4")
    move(env, "To Sort/DJI_0063.MP4", "Lehigh/2026/Drone/DJI_0063.MP4")

    seen, job = await run_job(env, asset_id)

    assert seen == [] and env.searches == []
    assert (job.status, job.error) == ("skipped", "Original file is not reachable")
    assert (await row(env, asset_id)).availability == "missing"


# --- What a worker remembers ---------------------------------------------------


async def test_files_sorted_into_one_folder_are_found_without_walking_again(env: Env) -> None:
    """A sort moves a shoot into a handful of folders. Walking the share
    once per file made 142 walks of what the first few had already found."""
    first = await catalogue(env, "To Sort/DJI_0027.MP4", b"first flight " * 200)
    second = await catalogue(env, "To Sort/DJI_0028.MP4", b"second flight " * 200)
    move(env, "To Sort/DJI_0027.MP4", "Coatesville/2026/Drone/DJI_0027.MP4")
    sorted_to = move(env, "To Sort/DJI_0028.MP4", "Coatesville/2026/Drone/DJI_0028.MP4")

    await run_job(env, first)
    seen, job = await run_job(env, second)

    assert seen == [sorted_to.resolve()] and job.status == "succeeded"
    assert env.searches[0][1].folders > 0
    assert env.searches[1][1].folders == 0, "found in the folder the first one went to"


async def test_a_worker_stops_walking_a_library_where_nothing_is_being_found(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deleted folder of five hundred clips with jobs waiting would cost
    five hundred full searches, one after another, on every queue. After a
    few that find nothing the worker must stop walking for a while, and
    still find what is in the folders it already knows."""
    recorded = relocate._search

    def slow_share(wanted: Any, clock_: Any) -> Any:
        searched = recorded(wanted, clock_)
        if searched.rel is None and wanted.walk:
            # A walk that finds nothing uses its whole budget and more.
            env.clock.now += 25.0
            searched = replace(searched, seconds=25.0)
        return searched

    monkeypatch.setattr(relocate, "_search", slow_share)
    known = await catalogue(env, "To Sort/DJI_0030.MP4", b"a" * 3000)
    move(env, "To Sort/DJI_0030.MP4", "Coatesville/2026/Drone/DJI_0030.MP4")
    await run_job(env, known)

    deleted = []
    for number in range(5):
        name = f"To Sort/MVI_530{number}.MP4"
        deleted.append(await catalogue(env, name, bytes([number]) * 3000))
        (env.root / name).unlink()
    errors = [(await run_job(env, asset_id))[1].error or "" for asset_id in deleted]

    # Four searches of twenty seconds are allowed (settings); the fifth file
    # is not walked for.
    assert [wanted.walk for wanted, _ in env.searches[1:]] == [True, True, True, True, False]
    assert all("no file of that name and size" in error for error in errors[:4])
    assert "was not searched" in errors[4]
    assert (await row(env, deleted[4])).availability == "missing"

    # A file in a folder already known is one look, so it is still found.
    near = await catalogue(env, "To Sort/DJI_0031.MP4", b"b" * 3000)
    move(env, "To Sort/DJI_0031.MP4", "Coatesville/2026/Drone/DJI_0031.MP4")
    seen, job = await run_job(env, near)
    assert len(seen) == 1 and job.status == "succeeded"

    # One somewhere new waits for the pause to pass, and is then found: an
    # answer given without searching is not remembered as a search.
    far = await catalogue(env, "To Sort/DJI_0032.MP4", b"c" * 3000)
    move(env, "To Sort/DJI_0032.MP4", "Lehigh/2026/Drone/DJI_0032.MP4")
    seen, job = await run_job(env, far)
    assert seen == [] and "was not searched" in (job.error or "")
    env.clock.now += 300
    seen, job = await run_job(env, far)
    assert len(seen) == 1 and job.status == "succeeded"


def test_what_is_remembered_is_about_one_path_and_runs_out() -> None:
    """An answer about a file not being found is only as good as the moment
    it was given, and only about the path it was looked for from."""
    clock = Clock()
    memory = relocate.Memory(clock)
    asset_id = uuid.uuid4()

    memory.remember(asset_id, "To Sort/a.mp4", "not found", 300)

    assert memory.recall(asset_id, "To Sort/a.mp4") == "not found"
    assert memory.recall(asset_id, "Coatesville/a.mp4") is None
    assert memory.recall(uuid.uuid4(), "To Sort/a.mp4") is None
    clock.now += 300
    assert memory.recall(asset_id, "To Sort/a.mp4") is None

    memory.remember(asset_id, "To Sort/a.mp4", "not found", 0)
    assert memory.recall(asset_id, "To Sort/a.mp4") is None, "0 is: remember nothing"


# --- A worker on another machine -----------------------------------------------


async def test_a_worker_on_another_machine_never_re_binds(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another machine sees the share through a mapping somebody typed. It
    may not call a file missing on that evidence, and it may not decide
    where one went: the row is the server's to change."""
    asset_id = await catalogue(env, "To Sort/DJI_0049.MP4")
    move(env, "To Sort/DJI_0049.MP4", "Coatesville/2026/Drone/DJI_0049.MP4")
    async with env.factory() as db:
        library = await db.get(Library, env.library_id)
        assert library is not None
        library.root_path = "/media/gelco"
        await db.commit()
    data = env.tmp / "data"
    data.mkdir(exist_ok=True)
    (data / worker_roots.DATA_STORE_MARKER).write_text("store")
    monkeypatch.setenv("FRAMEFOUND_ROOT_MAP", f"/media/gelco={env.root}")
    monkeypatch.setenv("FRAMEFOUND_WORKER_NAME", "mac-mini")
    get_settings.cache_clear()

    seen, job = await run_job(env, asset_id)

    assert seen == [] and env.searches == []
    assert job.status == "skipped" and "mac-mini" in (job.error or "")
    asset = await row(env, asset_id)
    assert (asset.availability, asset.relative_path) == ("online", "To Sort/DJI_0049.MP4")

    # Asked directly, the answer is the same: nothing looked for, nothing changed.
    async with env.factory() as db:
        loaded = await db.get(Asset, asset_id)
        library = await db.get(Library, env.library_id)
        assert loaded is not None and library is not None
        assert await relocate.find_moved(db, loaded, library, env.root) is None
    assert env.searches == []
    assert (await row(env, asset_id)).relative_path == "To Sort/DJI_0049.MP4"


async def test_find_moved_gives_the_new_path_and_has_saved_the_row(env: Env) -> None:
    """For a caller that only wants the path: the file's new place, with
    the row already saved there, so a failure afterwards cannot undo it."""
    asset_id = await catalogue(env, "To Sort/DJI_0014.MP4")
    sorted_to = move(env, "To Sort/DJI_0014.MP4", "Metedeconk/2026/Drone/DJI_0014.MP4")

    async with env.factory() as db:
        asset = await db.get(Asset, asset_id)
        library = await db.get(Library, env.library_id)
        assert asset is not None and library is not None
        found = await relocate.find_moved(db, asset, library, env.root)
        await db.rollback()  # whatever the caller does next

    assert found == sorted_to.resolve()
    assert (await row(env, asset_id)).relative_path == "Metedeconk/2026/Drone/DJI_0014.MP4"
