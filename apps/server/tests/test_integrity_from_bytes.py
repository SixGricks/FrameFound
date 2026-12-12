"""Is this file whole? The cases that need no media tool.

tests/test_integrity.py makes real files with FFmpeg and is skipped where
FFmpeg is not installed. The cases here build their files from bytes and hand
the check what the probe would have read, so they run everywhere, on the
machine that has neither FFmpeg nor ExifTool as well.

What they cover came out of the 2026-12 review of the check:

- A whole clip with a short padding box after it was called cut short.
- Uncompressed sound in a container that keeps its own clock was called cut
  short.
- A second look that could not read the file wiped the mark the first look
  had made.
- A damaged file could not be hashed, so two damaged copies could not be
  shown to be one file.
"""

import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.models import PAIRED_PROXY_STATUS, Asset, Job, Library
from framefound.media.detect import media_type_for
from framefound.processing import integrity
from framefound.processing import tasks as task_module
from framefound.processing.integrity import DAMAGED_STATUS, NO_INDEX_REASON, check_media
from framefound.scanner.identity import full_hash

# Long enough ago for every sweep's grace period to have passed.
OLD = datetime.now(UTC) - timedelta(days=1)


def _box(name: bytes, inside: bytes = b"") -> bytes:
    return (8 + len(inside)).to_bytes(4, "big") + name + inside


FTYP = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2avc1mp41")
MOOV = _box(b"moov", bytes(700))
MDAT = _box(b"mdat", bytes(6000))
# The two ways a clip is laid out: a camera writes its index last, an export
# for the web writes it first.
LAYOUTS = {"index last": FTYP + MDAT + MOOV, "index first": FTYP + MOOV + MDAT}
# What the probe reads from a clip that plays.
PLAYS = {"duration_s": 6.0, "video_codec": "h264", "audio_codec": "aac"}

# What can follow the last box of a clip that is all there, and states more
# bytes than the file holds.
SHORT_TAILS = {
    "a free box cut after its header": (16).to_bytes(4, "big") + b"free",
    "a skip box a quarter written": (4096).to_bytes(4, "big") + b"skip" + bytes(1016),
    "a uuid box ten bytes short": _box(b"uuid", bytes(40))[:-10],
    "a note that reads as a box": b"The free space left on card: 12 GB",
}


# --- MP4 and MOV: a short box after a whole clip -------------------------------


@pytest.mark.parametrize("tail", SHORT_TAILS.values(), ids=SHORT_TAILS.keys())
@pytest.mark.parametrize("layout", LAYOUTS.values(), ids=LAYOUTS.keys())
def test_a_short_box_after_a_whole_clip_is_not_a_cut(
    tmp_path: Path, layout: bytes, tail: bytes
) -> None:
    """The index and all the picture data are there and the clip plays to
    its end. What is short holds no picture or sound: padding, or a few
    bytes a camera added. Marked damaged, the clip got no thumbnail, proxy
    or transcript, and one was reported as missing 1.3 GB."""
    clip = tmp_path / "C0012.MP4"
    clip.write_bytes(layout + tail)

    assert check_media(clip, "video", PLAYS) is None


def test_a_short_box_is_still_a_cut_when_no_picture_data_came_before_it(tmp_path: Path) -> None:
    """An export cut in the padding between its index and its picture data.
    The probe reads the streams from the index and sees nothing wrong, and
    not one frame is in the file."""
    clip = tmp_path / "export.mp4"
    clip.write_bytes(FTYP + MOOV + SHORT_TAILS["a free box cut after its header"])

    assert check_media(clip, "video", PLAYS) == (
        "cut short: it ends at least 8 bytes early; the copy stopped partway"
    )


def test_a_short_box_is_still_a_cut_when_the_index_does_not_come_before_it(
    tmp_path: Path,
) -> None:
    """A camera's clip cut in the padding between its picture data and its
    index: the index never arrived. Nothing can play it, whatever the probe
    is said to have read."""
    clip = tmp_path / "MVI_5243.MP4"
    clip.write_bytes(FTYP + MDAT + SHORT_TAILS["a free box cut after its header"])

    assert check_media(clip, "video", PLAYS) == (
        "cut short: it ends at least 8 bytes early, before its moov atom (the index); "
        "the copy or the recording stopped partway"
    )


@pytest.mark.parametrize("fields", [{}, {"duration_s": 6.0}], ids=["nothing", "only a length"])
@pytest.mark.parametrize("layout", LAYOUTS.values(), ids=LAYOUTS.keys())
def test_a_short_box_is_still_a_cut_when_the_probe_read_no_stream(
    tmp_path: Path, layout: bytes, fields: dict[str, Any]
) -> None:
    """A short box is forgiven only for a clip known to play: one the probe
    found a picture or a sound track in. Where it found neither, the lengths
    are all there is to go on."""
    clip = tmp_path / "C0013.MP4"
    clip.write_bytes(layout + SHORT_TAILS["a skip box a quarter written"])

    assert check_media(clip, "video", fields) == (
        "cut short: it ends at least 3.0 KB early; the copy stopped partway"
    )


@pytest.mark.parametrize(
    ("name", "cut", "says"),
    [
        (
            "index last",
            len(FTYP) + 2000,
            "cut short: it ends at least 3.9 KB early, before its moov atom (the index); "
            "the copy or the recording stopped partway",
        ),
        (
            "index last",
            len(FTYP + MDAT) + 300,
            "cut short: it ends at least 408 bytes early; the copy stopped partway",
        ),
        (
            "index first",
            len(FTYP) + 300,
            "cut short: it ends at least 408 bytes early; the copy stopped partway",
        ),
        (
            "index first",
            len(FTYP + MOOV) + 2000,
            "cut short: it ends at least 3.9 KB early; the copy stopped partway",
        ),
    ],
    ids=[
        "index last, cut in the picture data",
        "index last, cut in the index",
        "index first, cut in the index",
        "index first, cut in the picture data",
    ],
)
def test_a_cut_inside_the_picture_data_or_the_index_is_still_caught(
    tmp_path: Path, name: str, cut: int, says: str
) -> None:
    """Forgiving a short padding box must not forgive the two boxes a clip
    cannot do without, in either layout, whatever the probe read."""
    clip = tmp_path / "MVI_5243.MP4"
    clip.write_bytes(LAYOUTS[name][:cut])

    assert check_media(clip, "video", PLAYS) == says


def test_more_picture_data_cut_short_after_a_whole_clip_is_still_caught(tmp_path: Path) -> None:
    """A recorder that writes its picture data in several boxes: the last of
    them cut is footage missing, however whole the boxes before it are."""
    clip = tmp_path / "A001.MOV"
    clip.write_bytes(LAYOUTS["index first"] + MDAT[:-500])

    assert check_media(clip, "video", PLAYS) == (
        "cut short: it ends at least 500 bytes early; the copy stopped partway"
    )


# --- uncompressed sound: where its length says how many bytes it needs ---------

# An hour and four seconds of 16-bit stereo, as the probe reports a short
# recording whose clock did not start at nought.
OFFSET_PCM = {"duration_s": 3604.0, "audio_codec": "pcm_s16le", "sample_rate": 48000, "channels": 2}


@pytest.mark.parametrize("name", ["rec_01.mkv", "tape 3.avi", "A001.mxf", "stream.mpg"])
def test_sound_in_a_container_with_its_own_clock_is_not_judged_by_its_size(
    tmp_path: Path, name: str
) -> None:
    """A long recording split into one-minute Matroska files: every file
    after the first starts its clock where the one before stopped, so the
    probe reports minute three as 180 seconds long. Each one plays to its
    end, and each was marked cut short. The same goes for a file with a
    second, longer track. The length such a container states is not a count
    of this track's samples."""
    recording = tmp_path / name
    recording.write_bytes(bytes(400_000))

    assert check_media(recording, media_type_for(name) or "", OFFSET_PCM) is None


@pytest.mark.parametrize("name", ["music.aiff", "music.aif", "music.wav"])
def test_a_sound_file_whose_length_is_its_sample_count_is_still_judged(
    tmp_path: Path, name: str
) -> None:
    """AIFF and WAV hold one track and state how many samples it has. A
    file too small for that many was cut."""
    cut = tmp_path / name
    cut.write_bytes(bytes(400_000))

    assert check_media(cut, "audio", OFFSET_PCM) == (
        "cut short: it holds 390.6 KB, and 3604 s of uncompressed sound needs 659.9 MB"
    )


# --- a look that could not be made ----------------------------------------------


def _ffprobe_says(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    said: str = "",
    raises: Exception | None = None,
) -> None:
    """Stand in for ffprobe, installed or not: its exit code and what it
    printed (PATH is the file it was asked about), or the error starting it
    raised."""

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if raises is not None:
            raise raises
        stderr = said.replace("PATH", argv[-1]).encode()
        return subprocess.CompletedProcess(argv, returncode, b"", stderr)

    monkeypatch.setattr(integrity.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(integrity.subprocess, "run", run)


NOTE = b"This is not a film. It is a note somebody saved under the wrong name.\n" * 3
REFUSED = "PATH: Invalid data found when processing input"


def test_the_check_says_when_it_could_not_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check gave one answer, None, for "nothing wrong" and for "could
    not look". For a new file they mean the same: not known to be damaged.
    For a file already marked they do not, so it now tells them apart."""
    assert check_media(tmp_path / "gone.mp4", "video", {}) is integrity.NOT_CHECKED
    (tmp_path / "folder.mov").mkdir()
    assert check_media(tmp_path / "folder.mov", "video", {}) is integrity.NOT_CHECKED

    note = tmp_path / "notes.mkv"
    note.write_bytes(NOTE)
    # The probe read nothing, and ffprobe cannot be asked why.
    monkeypatch.setattr(integrity.shutil, "which", lambda _name: None)
    assert check_media(note, "video", {}) is integrity.NOT_CHECKED
    _ffprobe_says(monkeypatch, 1, raises=subprocess.TimeoutExpired("ffprobe", 60))
    assert check_media(note, "video", {}) is integrity.NOT_CHECKED
    _ffprobe_says(monkeypatch, 1, "PATH: Input/output error")
    assert check_media(note, "video", {}) is integrity.NOT_CHECKED

    # Asked, and it answered: these are looks.
    _ffprobe_says(monkeypatch, 1, REFUSED)
    assert check_media(note, "video", {}) == (
        "not a readable MKV file: no picture or sound could be found in it"
    )
    _ffprobe_says(monkeypatch, 0)
    assert check_media(note, "video", {}) is None

    clip = tmp_path / "C0012.MP4"
    clip.write_bytes(LAYOUTS["index last"])
    assert check_media(clip, "video", PLAYS) is None


@pytest.fixture()
async def db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[AsyncSession]:
    url = f"sqlite+aiosqlite:///{(tmp_path / 'integrity.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "integrity-test-secret")
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()
    get_settings.cache_clear()


async def _catalogued(db: AsyncSession, tmp_path: Path, content: bytes, **kwargs: Any) -> Asset:
    """`To Sort/MVI_5243.MP4` in a library, with a row."""
    root = tmp_path / "GELCO"
    clip = root / "To Sort" / "MVI_5243.MP4"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(content)
    (root / "something.jpg").write_bytes(b"x")  # an empty root reads as a share that is down
    library = Library(name="GELCO", root_path=str(root))
    db.add(library)
    await db.flush()
    fields: dict[str, Any] = {"processing_status": "pending", **kwargs}
    asset = Asset(
        library_id=library.id,
        relative_path="To Sort/MVI_5243.MP4",
        filename="MVI_5243.MP4",
        extension="mp4",
        media_type="video",
        size_bytes=len(content),
        mtime=OLD,
        availability="online",
        first_indexed_at=OLD,
        **fields,
    )
    db.add(asset)
    await db.commit()
    return asset


@pytest.fixture()
def sent(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """What the metadata stage hands to the stages after it."""
    queued: dict[str, list[str]] = {}
    for name in ("generate_derivatives", "generate_proxy", "transcribe_asset", "sample_frames"):
        bucket = queued.setdefault(name, [])

        def record(asset_id: str, _bucket: list[str] = bucket, **_how: object) -> None:
            _bucket.append(asset_id)

        monkeypatch.setattr(getattr(task_module, name), "delay", record)
    return queued


async def _jobs(db: AsyncSession, asset: Asset) -> list[tuple[str, str, str | None]]:
    rows = await db.execute(
        select(Job.task_name, Job.status, Job.error)
        .where(Job.asset_id == asset.id)
        .order_by(Job.started_at, Job.task_name)
    )
    return [(name, status, error) for name, status, error in rows]


CUT_SHORT = "cut short: it ends at least 107.2 MB early; the copy stopped partway"


async def test_a_second_look_that_could_not_read_the_file_keeps_the_mark(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """Reprocess on a damaged clip looks at it again. With the share giving
    a read error at that moment, nothing was looked at, the mark was wiped
    all the same, and half a clip went on to be proxied and transcribed."""
    asset = await _catalogued(
        db, tmp_path, LAYOUTS["index last"], processing_status=DAMAGED_STATUS, damaged=CUT_SHORT
    )
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: {})

    def read_error(*_args: object) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(integrity, "_check", read_error)

    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (CUT_SHORT, DAMAGED_STATUS)
    assert sent == {name: [] for name in sent}


async def test_a_second_look_while_ffprobe_times_out_keeps_the_mark(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """The same with nothing stood in for the check itself: a note saved as
    an .MP4 is marked by a first look, and then looked at again while the
    share stalls and every ffprobe run gives up after its minute."""
    asset = await _catalogued(db, tmp_path, NOTE)
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: {})
    _ffprobe_says(monkeypatch, 1, REFUSED)
    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)
    await db.refresh(asset)
    marked = "not a readable MP4 file: no picture or sound could be found in it"
    assert (asset.damaged, asset.processing_status) == (marked, DAMAGED_STATUS)

    _ffprobe_says(monkeypatch, 1, raises=subprocess.TimeoutExpired("ffprobe", 60))
    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (marked, DAMAGED_STATUS)
    assert sent == {name: [] for name in sent}


async def test_a_first_look_that_could_not_be_made_is_not_a_verdict(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """For a file nothing is known about, not being able to look still means
    "not known to be damaged": it goes on, and the stage that needs the file
    says what it finds."""
    asset = await _catalogued(db, tmp_path, NOTE)
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: {})
    _ffprobe_says(monkeypatch, 1, raises=subprocess.TimeoutExpired("ffprobe", 60))

    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (None, "ready")
    assert sent["generate_derivatives"] == [str(asset.id)]


async def test_a_second_look_that_read_a_whole_file_clears_the_mark(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: dict[str, list[str]]
) -> None:
    """Keeping the mark is for a look that could not be made. One that was
    made, and found the file whole, clears it as before."""
    asset = await _catalogued(
        db, tmp_path, LAYOUTS["index last"], processing_status=DAMAGED_STATUS, damaged=CUT_SHORT
    )
    monkeypatch.setattr(task_module, "probe_media", lambda _path, _kind: dict(PLAYS))

    await task_module._with_asset("extract_metadata", asset.id, task_module._extract)

    await db.refresh(asset)
    assert (asset.damaged, asset.processing_status) == (None, "ready")
    assert sent["generate_derivatives"] == [str(asset.id)]
    # A video with a proxy to make is read once: frames and the transcript
    # follow the proxy (test_single_read.py).
    assert sent["generate_proxy"] == [str(asset.id)]
    assert sent["sample_frames"] == []


# --- a damaged file and the stages that only read its bytes -------------------


async def test_a_damaged_file_is_still_hashed(db: AsyncSession, tmp_path: Path) -> None:
    """The Duplicates page proves two entries are one file by hashing both.
    The same cut clip in To Sort and in a card backup is where that is
    wanted, and the hash of a damaged file was skipped while the page said
    it was queued. Reading bytes makes nothing from the file's picture or
    sound. Every stage that does is still refused."""
    asset = await _catalogued(
        db,
        tmp_path,
        LAYOUTS["index last"][:4000],
        processing_status=DAMAGED_STATUS,
        damaged=NO_INDEX_REASON,
    )
    clip = tmp_path / "GELCO" / asset.relative_path
    worked: list[Path] = []

    async def work(_db: AsyncSession, _asset: Asset, _library: Library, path: Path) -> None:
        worked.append(path)

    await task_module._with_asset("verify_content_hash", asset.id, task_module._verify_hash)
    await task_module._with_asset("generate_proxy", asset.id, work)

    await db.refresh(asset)
    assert asset.content_hash == full_hash(clip)
    assert worked == []
    assert sorted(await _jobs(db, asset)) == [
        ("generate_proxy", "skipped", f"Damaged file, not processed: {NO_INDEX_REASON}"),
        ("verify_content_hash", "succeeded", None),
    ]
    assert (asset.processing_status, asset.damaged) == (DAMAGED_STATUS, NO_INDEX_REASON)


# --- a damaged editing proxy ---------------------------------------------------


async def test_a_job_on_a_damaged_paired_proxy_does_not_take_its_damaged_status(
    db: AsyncSession, tmp_path: Path
) -> None:
    """A job that finds its file is somebody's editing proxy sets the row's
    status to say so. For a proxy that has since been emptied by a failed
    copy, that wrote "paired" over "damaged"."""
    proxy = await _catalogued(
        db, tmp_path, b"", processing_status=DAMAGED_STATUS, damaged="zero length"
    )
    original = Asset(
        library_id=proxy.library_id,
        relative_path="Coatesville/MVI_5243.MP4",
        filename="MVI_5243.MP4",
        extension="mp4",
        media_type="video",
        size_bytes=1000,
        mtime=OLD,
        availability="online",
    )
    db.add(original)
    await db.flush()
    proxy.proxy_of_id = original.id
    await db.commit()

    await task_module._with_asset("extract_metadata", proxy.id, task_module._extract)

    await db.refresh(proxy)
    assert (proxy.processing_status, proxy.damaged) == (DAMAGED_STATUS, "zero length")
    assert await _jobs(db, proxy) == [
        ("extract_metadata", "skipped", "Editing proxy of another asset")
    ]

    # A healthy paired proxy is still given its status, as it always was.
    proxy.damaged, proxy.processing_status = None, "pending"
    await db.commit()
    await task_module._with_asset("generate_proxy", proxy.id, task_module._extract)
    await db.refresh(proxy)
    assert proxy.processing_status == PAIRED_PROXY_STATUS
