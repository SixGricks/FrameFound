"""Store the counted video frames of files catalogued before counts were kept.

    python -m framefound.ops.frame_counts --library GELCO            # report
    python -m framefound.ops.frame_counts --library GELCO --apply    # store them

On a Mac install the same tool runs as `framefound ops frame_counts …`.

A Premiere file says how many frames each source holds, and a cut's out
point is held to the last of them (nle/fcp7.py). Both come from
`Asset.frame_count`, which the probe fills as a file is first catalogued.
A file catalogued before the count was kept has none, and the writer falls
back to duration times rate for it: one frame short on about half of a
drone's clips (DJI_0027: 5745 for 5746), and a few frames long on an export
whose audio runs past its last picture.

This asks ffprobe for each such file's own count, the `nb_frames` of its
first video stream. That is read from the container's header (an MP4's
sample table): nothing is decoded and the file is only read. A container
that keeps no count (Matroska, a transport stream) is left without one.
So is a file whose count is not the length of its picture: one trimmed
without re-encoding, a fragmented one, a damaged table. The check is the
probe's own (`frame_count_of` in processing/probe.py), and the report names
each such file with the reason.

What it asks about: videos that are online, have no count yet and are not
a paired proxy. Telling how many counts differ from duration times rate
means reading each file's header, so the report takes as long as the run
that stores; `--limit` keeps a first look short. A file that gets no count
is asked about again by the next run, so a limited run prints the last
file it asked and `--after` carries on from there:

    python -m framefound.ops.frame_counts --library GELCO --limit 200 --apply
    python -m framefound.ops.frame_counts --library GELCO --limit 200 --apply \\
        --after 'GELCO/To Sort/DJI_0027.MP4'

With `--apply` the counts are stored as the run goes, 200 files at a time,
so a run that is cut short keeps what it had stored and the next run asks
only about the rest. One audit row is written at the end with the totals.
"""

import argparse
import asyncio
import contextlib
import json
import shlex
import shutil
import subprocess
import sys
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from sqlalchemy import CursorResult, and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Library, catalogued
from framefound.nle import fcp7
from framefound.processing.probe import frame_count_of
from framefound.scanner.paths import PathValidationError, safe_join
from framefound.storage.worker_roots import UnmappedRoot, local_root

SAMPLE = 5
NAMED = 20  # files whose count is not kept: each has its own reason
PROBE_TIMEOUT_S = 60  # the probe's own limit (processing/probe.py)
PROGRESS_EVERY = 500
# With --apply, counts are stored each time this many files have been asked.
STORE_EVERY = 200


class Unreadable(Exception):
    """ffprobe could not read the file; the message says why, in a few words."""


class NotKept(Exception):
    """The container gives a count that is not the length of its picture
    (`frame_count_of`); the message says why, as a sentence."""


@dataclass(frozen=True)
class Candidate:
    asset_id: uuid.UUID
    library: str
    shown: str  # the library's name and the path inside it, for the report
    root: str  # the library's root as the catalogue stores it
    relative_path: str
    duration_s: float | None
    fps: float | None


@dataclass(frozen=True)
class Counted:
    candidate: Candidate
    frames: int
    # What the writer has used until now: duration times rate. None when the
    # file has no duration or no rate to derive it from.
    derived: int | None
    # Why the writer will not cut by this count (`fcp7.count_doubt`): a
    # variable frame rate, say. None when it will.
    doubt: str | None

    @property
    def differs(self) -> bool:
        return self.derived is not None and self.frames != self.derived


@dataclass
class Report:
    counted: list[Counted] = field(default_factory=list)
    no_count: list[str] = field(default_factory=list)
    not_kept: list[tuple[str, str]] = field(default_factory=list)  # (file, why)
    unread: list[tuple[str, str]] = field(default_factory=list)  # (file, why)
    offline: int = 0
    over_limit: int = 0

    @property
    def differing(self) -> list[Counted]:
        return [c for c in self.counted if c.differs]


def count_frames(path: Path) -> int | None:
    """The number of video frames the container says `path` holds, or None
    when it keeps no count. Raises `Unreadable` when ffprobe cannot tell,
    and `NotKept` when the count it gives is not the length of the picture.

    The probe's rules (processing/probe.py): the path is one argument, never
    shell text; a hard timeout; nothing is written. The count is kept or
    not by the probe's own check, so a file filled in here holds what a
    fresh ingest of it would.
    """
    argv = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=nb_frames,duration,avg_frame_rate,r_frame_rate,start_time:format=start_time",
        "-print_format",
        "json",
        str(path),
    ]
    try:
        done = subprocess.run(  # noqa: S603 - fixed binary, argv form, no shell
            argv, capture_output=True, timeout=PROBE_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        raise Unreadable(f"ffprobe gave no answer in {PROBE_TIMEOUT_S} s") from None
    except OSError as err:
        raise Unreadable(f"ffprobe could not be run ({err.strerror or err})") from None
    if done.returncode != 0:
        raise Unreadable("ffprobe could not read it")
    try:
        answer = json.loads(done.stdout.decode("utf-8", errors="replace"))
        streams = answer.get("streams")
        container = answer.get("format")
    except (json.JSONDecodeError, AttributeError):
        raise Unreadable("ffprobe's answer could not be read") from None
    if not isinstance(streams, list) or not streams or not isinstance(streams[0], dict):
        return None  # no video stream in it
    start = container.get("start_time") if isinstance(container, dict) else None
    counted, why_not = frame_count_of(streams[0], start)
    if why_not:
        raise NotKept(why_not)
    return counted  # None for "N/A": the container does not say


def _after(after: str, library_name: str | None, libraries: list[str]) -> tuple[str, str]:
    """`--after` as (library, path inside it). It is a file as the report
    prints one: the library's name, a slash, the path."""
    if library_name is not None:
        if not after.startswith(f"{library_name}/"):
            raise SystemExit(
                f"--after {after!r} is not in the library {library_name!r}. Give the file as "
                f"the report prints it, starting '{library_name}/', or leave --library out."
            )
        return library_name, after[len(library_name) + 1 :]
    # The longest name that fits, so a library called 'A/B' is not read as
    # a folder of a library called 'A'.
    for name in sorted(libraries, key=len, reverse=True):
        if after.startswith(f"{name}/"):
            return name, after[len(name) + 1 :]
    raise SystemExit(
        f"--after {after!r} does not start with a library's name. Give the file as the "
        "report prints it: the library, a slash, then the path inside it "
        "(a limited run prints it as 'Last file asked')."
    )


async def candidates(
    db: AsyncSession,
    *,
    library_name: str | None = None,
    limit: int | None = None,
    after: str | None = None,
) -> tuple[list[Candidate], int, int]:
    """The videos to ask about, how many more there are past `limit`, and
    how many have no count but are offline. With `after` (a file as the
    report prints it), only those that sort after that file."""
    libraries = [name for (name,) in await db.execute(select(Library.name))]
    if library_name is not None and library_name not in libraries:
        raise SystemExit(f"No library called {library_name!r}")
    uncounted = (
        select(
            Asset.id,
            Asset.relative_path,
            Asset.availability,
            Asset.duration_s,
            Asset.fps,
            Library.name,
            Library.root_path,
        )
        .join(Library, Library.id == Asset.library_id)
        .where(catalogued(), Asset.media_type == "video", Asset.frame_count.is_(None))
        .order_by(Library.name, Asset.relative_path)
    )
    if library_name is not None:
        uncounted = uncounted.where(Library.name == library_name)
    if after is not None:
        # Compared by the database, in the order it sorts the list by.
        lib_after, path_after = _after(after, library_name, libraries)
        uncounted = uncounted.where(
            or_(
                Library.name > lib_after,
                and_(Library.name == lib_after, Asset.relative_path > path_after),
            )
        )
    found: list[Candidate] = []
    offline = 0
    for asset_id, rel, availability, duration_s, fps, lib, root in await db.execute(uncounted):
        if availability != "online":
            offline += 1
            continue
        found.append(Candidate(asset_id, lib, f"{lib}/{rel}", root, rel, duration_s, fps))
    over = max(0, len(found) - limit) if limit is not None else 0
    return (found[:limit] if limit is not None else found), over, offline


def _where(candidate: Candidate) -> Path:
    """The file as this machine finds it. Raises `Unreadable` when it is not
    there to be read, which on a Mac usually means the share is not mounted."""
    try:
        path = safe_join(local_root(candidate.root), candidate.relative_path)
    except (UnmappedRoot, PathValidationError) as err:
        raise Unreadable(str(err)) from None
    try:
        there = path.is_file()
    except OSError:
        there = False
    if not there:
        raise Unreadable("not there (is the share mounted?)")
    return path


async def survey(
    found: list[Candidate],
    *,
    quiet: bool = False,
    report: Report | None = None,
    keep: Callable[[list[Counted]], Awaitable[None]] | None = None,
) -> Report:
    """Ask ffprobe about each file, one at a time: this runs beside whatever
    else is reading the share, and a header is a small read.

    `keep` is handed the counts read since it was last called, every
    `STORE_EVERY` files and at the end, so a long run stores as it goes.
    `report` is filled in as the survey goes, so a caller that passes its
    own still has what was read if the survey is cut short."""
    report = Report() if report is None else report
    kept = len(report.counted)
    for done, candidate in enumerate(found, start=1):
        try:
            counted = await asyncio.to_thread(count_frames, _where(candidate))
        except Unreadable as err:
            report.unread.append((candidate.shown, str(err)))
        except NotKept as err:
            report.not_kept.append((candidate.shown, str(err)))
        else:
            if counted is None:
                report.no_count.append(candidate.shown)
            else:
                known = bool(candidate.duration_s) and bool(candidate.fps)
                report.counted.append(
                    Counted(
                        candidate,
                        counted,
                        fcp7.frames(candidate.duration_s, candidate.fps) if known else None,
                        fcp7.count_doubt(counted, candidate.duration_s, candidate.fps),
                    )
                )
        if keep is not None and (done % STORE_EVERY == 0 or done == len(found)):
            await keep(report.counted[kept:])
            kept = len(report.counted)
        if not quiet and done % PROGRESS_EVERY == 0:
            print(f"  …{done} of {len(found)} files asked", file=sys.stderr)
    return report


def describe(report: Report) -> str:
    lines = [f"To fill: {len(report.counted)}"]
    for lib, n in sorted(Counter(c.candidate.library for c in report.counted).items()):
        lines.append(f"  {lib}: {n}")
    differing = report.differing
    if report.counted:
        lines.append(
            f"Of those, {len(differing)} differ from duration times rate "
            "(the count the Premiere files have carried until now)"
        )
    by_gap = Counter(c.frames - (c.derived or 0) for c in differing)
    for gap, n in sorted(by_gap.items(), key=lambda item: (-item[1], item[0])):
        lines.append(f"  {n:>6}  {gap:+d} frame{'' if abs(gap) == 1 else 's'}")
    for c in differing[:SAMPLE]:
        lines.append(
            f"  {c.candidate.shown}: {c.frames} counted, {c.derived} from its duration "
            f"({c.frames - (c.derived or 0):+d})"
        )
    doubted = [c for c in report.counted if c.doubt is not None]
    if doubted:
        lines.append(
            f"Of those, {len(doubted)} will not be used for cuts, which keep using the "
            "duration for these files:"
        )
        for why, n in Counter(c.doubt for c in doubted).most_common():
            lines.append(f"  {n:>6}  {why}")
        for c in doubted[:SAMPLE]:
            beside = f", {c.derived} from its duration" if c.derived is not None else ""
            lines.append(f"  {c.candidate.shown}: {c.frames} counted{beside} ({c.doubt})")
    if report.not_kept:
        lines.append(
            f"Count not kept: {len(report.not_kept)} (not the length of the file's picture; "
            "cuts keep using the duration for these files)"
        )
        lines.extend(f"  {shown}: {why}" for shown, why in report.not_kept[:NAMED])
        if len(report.not_kept) > NAMED:
            lines.append(f"  … and {len(report.not_kept) - NAMED} more")
    if report.no_count:
        lines.append(
            f"No count in the container, left without one: {len(report.no_count)} "
            f"(for example {report.no_count[0]})"
        )
    if report.unread:
        lines.append(f"Could not be read: {len(report.unread)}")
        for why, n in Counter(why for _, why in report.unread).most_common(SAMPLE):
            lines.append(f"  {n:>6}  {why}")
        lines.extend(f"  {shown}" for shown, _ in report.unread[:SAMPLE])
    if report.offline:
        lines.append(f"Left alone: {report.offline} offline")
    if report.over_limit:
        lines.append(f"(and {report.over_limit} more past --limit, left for another run)")
    return "\n".join(lines)


async def store(db: AsyncSession, counted: list[Counted]) -> int:
    """Write these counts in one commit; returns how many rows took one.
    A file whose count arrived some other way since it was asked about (a
    rescan probing it again) keeps that one."""
    filled = 0
    for c in counted:
        result = await db.execute(
            update(Asset)
            .where(Asset.id == c.candidate.asset_id, Asset.frame_count.is_(None))
            .values(frame_count=c.frames)
            .execution_options(synchronize_session=False)
        )
        # An UPDATE comes back as a CursorResult, which is what has rowcount.
        filled += cast("CursorResult[Any]", result).rowcount or 0
    await db.commit()
    return filled


async def record(
    db: AsyncSession,
    report: Report,
    filled: int,
    library_name: str | None,
    *,
    interrupted: bool = False,
) -> None:
    """The run's one audit row, with its totals."""
    detail: dict[str, Any] = {
        "library": library_name,
        "filled": filled,
        "libraries": dict(Counter(c.candidate.library for c in report.counted)),
        "differ_from_duration": len(report.differing),
        "no_count": len(report.no_count),
        "count_not_kept": len(report.not_kept),
        "could_not_be_read": len(report.unread),
    }
    if interrupted:
        detail["interrupted"] = True
    db.add(AuditLog(event="frame_counts.filled", detail=detail))
    await db.commit()


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m framefound.ops.frame_counts")
    parser.add_argument("--library", help="Only this library (by name)")
    parser.add_argument("--limit", type=int, help="Ask about at most this many files")
    parser.add_argument(
        "--after",
        metavar="FILE",
        help="Only files that sort after this one, named as the report prints it "
        "('GELCO/To Sort/DJI_0027.MP4'). A run with --limit prints the last file it asked.",
    )
    parser.add_argument("--apply", action="store_true", help="Store the counts (default: report)")
    args = parser.parse_args(argv)

    if shutil.which("ffprobe") is None:
        print("ffprobe is not installed on this machine, so no file can be asked for its count.")
        return 1
    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            found, over, offline = await candidates(
                db, library_name=args.library, limit=args.limit, after=args.after
            )
            # The list is plain values now. Asking every file can take hours
            # over a share, and a transaction left open for that long holds
            # a lock on the assets table against the next migration.
            await db.rollback()

            report = Report()
            filled = 0

            async def keep(batch: list[Counted]) -> None:
                nonlocal filled
                if batch:
                    filled += await store(db, batch)

            try:
                await survey(found, report=report, keep=keep if args.apply else None)
            except BaseException:
                # Cut short (Ctrl-C, the Mac sleeping, the share dropping).
                # The batches already stored stay stored, so they go on
                # record; the error that stopped the run is the one raised.
                if filled:
                    with contextlib.suppress(Exception):
                        await db.rollback()
                        await record(db, report, filled, args.library, interrupted=True)
                raise
            report.over_limit, report.offline = over, offline
            print(describe(report))
            if args.limit is not None and found:
                print(f"Last file asked: {found[-1].shown}")
                if over:
                    print(f"To carry on from there, add: --after {shlex.quote(found[-1].shown)}")
            if not args.apply:
                print(
                    f"\nDry run: {len(report.counted)} to fill. Re-run with --apply to store them."
                )
                return 0
            if not report.counted:
                print("\nNothing to store.")
                return 0
            await record(db, report, filled, args.library)
        print(f"\nStored the frame count of {filled} file(s).")
        return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
