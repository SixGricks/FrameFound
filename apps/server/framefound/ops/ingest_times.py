"""How long each ingest stage took on a batch of files, read from the catalogue.

    python -m framefound.ops.ingest_times --library GELCO --captured-on 2026-12-10
    python -m framefound.ops.ingest_times --library GELCO --folder 'To Sort'
    python -m framefound.ops.ingest_times --library GELCO \\
        --paths-file '/Volumes/GELCO/_sort-logs/_sort_log_2026-12-10.csv'
    python -m framefound.ops.benchmark ingest --library GELCO ...   # the same

Every stage writes a job row with the time it started and the time it
finished, for every file and every attempt. This reads those rows; it opens
no file, queues nothing and changes nothing, so it can be run at any time
and run again after a change to see what the change did.

For each file and stage the newest attempt that succeeded is the one
counted: a transcription that failed five times and then worked took as long
as the run that worked. Attempts that failed or were skipped are counted
beside it, not timed.

What it cannot say, because no job row holds it: how much of a stage was
spent reading the original over the share, and how much memory it used. A
stage's time is the worker's time on the file, not the time the file waited
in a queue; the waiting shows in "Catalogued to last stage done".
"""

import argparse
import asyncio
import csv
import json
import statistics
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.config import get_settings
from framefound.db.models import Asset, Job, Library
from framefound.media import folders
from framefound.nle.shotlist import parse_when
from framefound.processing.health import KIND_WORDS, STAGES

# Assets are asked for in groups: a statement may carry only so many values.
GROUP = 500
# Stages whose time is worth setting against the clip's own length.
AGAINST_LENGTH = ("generate_proxy", "transcribe_asset", "analyze_motion", "describe_shots")


@dataclass
class StageTimes:
    stage: str
    label: str
    files: int
    median_s: float
    p95_s: float
    max_s: float
    total_s: float
    # Seconds of footage handled for each second of work, for video stages
    # with a known length: 2.0 is twice as fast as real time.
    times_real_time: float | None = None
    failed_attempts: int = 0
    skipped_attempts: int = 0
    slowest: list[tuple[str, float]] = field(default_factory=list)


@dataclass
class KindReport:
    kind: str  # image | video | audio
    files: int
    footage_s: float
    size_bytes: int
    stages: list[StageTimes] = field(default_factory=list)
    # From the file being catalogued to its last stage finishing.
    to_done_median_s: float | None = None
    to_done_p95_s: float | None = None


@dataclass
class Report:
    library: str
    chosen: str
    files: int = 0
    first_start: datetime | None = None
    last_finish: datetime | None = None
    workers: list[str] = field(default_factory=list)
    kinds: list[KindReport] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    still_running: int = 0


class CannotReport(ValueError):
    """Why there is no report, as a sentence: a library that is not there,
    a date that is not one."""


def _utc(moment: datetime) -> datetime:
    """SQLite hands a stored time back without its zone; it is UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _p95(values: Sequence[float]) -> float:
    """The value 95 in 100 are at or under. With a handful of files it is
    the slowest but one, or the slowest: the case someone would complain of."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]


def paths_in(listing: Path) -> list[str]:
    """The files a listing names, as paths inside the library.

    A sort log (`from,to,reason`) gives where each file is now, its `to`
    column. Any other file is one path a line. A path that starts with the
    library's folder on the share is cut down to the part inside it by the
    caller, which knows the folder."""
    text = listing.read_text(encoding="utf-8-sig")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    header = [cell.strip().lower() for cell in next(csv.reader([lines[0]]))]
    if "to" in header:
        column = header.index("to")
        rows = csv.reader(lines[1:])
        return [row[column].strip() for row in rows if len(row) > column and row[column].strip()]
    return [line.strip() for line in lines]


def _inside(path: str, root: str, name: str) -> str:
    """A listed path as the catalogue holds it: inside the library, with
    forward slashes. `/Volumes/GELCO/To Sort/a.mp4` and `GELCO/To Sort/a.mp4`
    both become `To Sort/a.mp4`."""
    clean = path.replace("\\", "/").strip()
    base = root.replace("\\", "/").rstrip("/")
    if base and clean.startswith(base + "/"):
        return clean[len(base) + 1 :]
    if clean.startswith(name + "/"):
        return clean[len(name) + 1 :]
    return clean.lstrip("/")


async def _assets(
    db: AsyncSession,
    library: Library,
    *,
    folder: str | None,
    captured_after: datetime | None,
    captured_before: datetime | None,
    indexed_after: datetime | None,
    indexed_before: datetime | None,
    paths: list[str] | None,
    report: Report,
) -> list[Asset]:
    where = [Asset.library_id == library.id]
    if folder:
        where.extend(folders.under(folders.clean_folder(folder)))
    if captured_after is not None:
        where.append(Asset.captured_at >= captured_after)
    if captured_before is not None:
        where.append(Asset.captured_at < captured_before)
    if indexed_after is not None:
        where.append(Asset.first_indexed_at >= indexed_after)
    if indexed_before is not None:
        where.append(Asset.first_indexed_at < indexed_before)
    if paths is None:
        query = select(Asset).where(*where).order_by(Asset.relative_path)
        return list((await db.execute(query)).scalars().all())
    wanted = list(dict.fromkeys(_inside(p, library.root_path, library.name) for p in paths))
    found: dict[str, Asset] = {}
    for start in range(0, len(wanted), GROUP):
        group = wanted[start : start + GROUP]
        query = select(Asset).where(*where, Asset.relative_path.in_(group))
        for asset in (await db.execute(query)).scalars():
            found[asset.relative_path] = asset
    report.not_found = [p for p in wanted if p not in found]
    return [found[p] for p in wanted if p in found]


async def _jobs(db: AsyncSession, ids: list[uuid.UUID]) -> list[Job]:
    rows: list[Job] = []
    for start in range(0, len(ids), GROUP):
        group = ids[start : start + GROUP]
        query = select(Job).where(Job.asset_id.in_(group), Job.task_name.in_(tuple(STAGES)))
        rows.extend((await db.execute(query)).scalars().all())
    return rows


async def measure(
    db: AsyncSession,
    *,
    library_name: str,
    folder: str | None = None,
    captured_after: str | None = None,
    captured_before: str | None = None,
    captured_on: str | None = None,
    indexed_after: str | None = None,
    indexed_before: str | None = None,
    paths: list[str] | None = None,
    slowest: int = 0,
) -> Report:
    library = (
        await db.execute(select(Library).where(func.lower(Library.name) == library_name.lower()))
    ).scalar_one_or_none()
    if library is None:
        names = (await db.execute(select(Library.name).order_by(Library.name))).scalars().all()
        raise CannotReport(f"No library named {library_name!r}. Libraries: {', '.join(names)}.")
    zone = library.time_zone

    def when(text: str | None, flag: str) -> datetime | None:
        if text is None:
            return None
        try:
            return parse_when(text, zone)
        except ValueError:
            raise CannotReport(
                f"{flag} {text!r} is not a date or a time. Give it as 2026-12-10 or "
                "2026-12-10T14:00."
            ) from None

    if captured_on is not None:
        if captured_after or captured_before:
            raise CannotReport("Give --captured-on, or --captured-after and --captured-before.")
        try:
            day = date.fromisoformat(captured_on.strip())
        except ValueError:
            raise CannotReport(
                f"--captured-on {captured_on!r} is not a date. Give it as 2026-12-10."
            ) from None
        captured_after = day.isoformat()
        captured_before = (day + timedelta(days=1)).isoformat()

    said = [
        f"folder {folders.clean_folder(folder)}" if folder else "",
        f"captured on {captured_on}" if captured_on else "",
        f"captured from {captured_after}" if captured_after and not captured_on else "",
        f"captured before {captured_before}" if captured_before and not captured_on else "",
        f"catalogued from {indexed_after}" if indexed_after else "",
        f"catalogued before {indexed_before}" if indexed_before else "",
        f"{len(paths)} listed files" if paths is not None else "",
    ]
    chosen = ", ".join(s for s in said if s) or "every file"
    if (captured_after or captured_before or indexed_after or indexed_before) and zone:
        chosen += f"; dates in {zone}"
    elif captured_after or captured_before or indexed_after or indexed_before:
        chosen += "; dates in UTC, as the library has no time zone set"
    report = Report(library=library.name, chosen=chosen)

    assets = await _assets(
        db,
        library,
        folder=folder,
        captured_after=when(captured_after, "--captured-after"),
        captured_before=when(captured_before, "--captured-before"),
        indexed_after=when(indexed_after, "--indexed-after"),
        indexed_before=when(indexed_before, "--indexed-before"),
        paths=paths,
        report=report,
    )
    report.files = len(assets)
    if not assets:
        return report
    by_id = {asset.id: asset for asset in assets}
    jobs = await _jobs(db, list(by_id))
    # Read, not held: nothing below asks the catalogue again.
    await db.commit()

    newest: dict[tuple[uuid.UUID, str], Job] = {}
    failed: dict[tuple[str, str], int] = {}
    skipped: dict[tuple[str, str], int] = {}
    workers: set[str] = set()
    for job in jobs:
        if job.asset_id is None:
            continue
        kind = by_id[job.asset_id].media_type
        if job.status == "failed":
            failed[(kind, job.task_name)] = failed.get((kind, job.task_name), 0) + 1
        elif job.status == "skipped":
            skipped[(kind, job.task_name)] = skipped.get((kind, job.task_name), 0) + 1
        elif job.status == "running":
            report.still_running += 1
        elif job.status == "succeeded" and job.finished_at is not None:
            key = (job.asset_id, job.task_name)
            held = newest.get(key)
            if held is None or _utc(job.started_at) > _utc(held.started_at):
                newest[key] = job
    starts = [_utc(job.started_at) for job in newest.values()]
    ends = [_utc(job.finished_at) for job in newest.values() if job.finished_at is not None]
    report.first_start = min(starts, default=None)
    report.last_finish = max(ends, default=None)
    for job in newest.values():
        workers.add(job.worker or "this server")
    report.workers = sorted(workers)
    # Each file's last finish, in one pass over the jobs: asking the whole
    # list again for every file made a library-wide report take minutes.
    last_done: dict[uuid.UUID, datetime] = {}
    for (asset_id, _stage), job in newest.items():
        if job.finished_at is None:
            continue
        ended = _utc(job.finished_at)
        if asset_id not in last_done or ended > last_done[asset_id]:
            last_done[asset_id] = ended

    for kind in ("video", "image", "audio"):
        mine = [asset for asset in assets if asset.media_type == kind]
        if not mine:
            continue
        part = KindReport(
            kind=kind,
            files=len(mine),
            footage_s=sum(asset.duration_s or 0.0 for asset in mine),
            size_bytes=sum(asset.size_bytes or 0 for asset in mine),
        )
        to_done: list[float] = []
        for asset in mine:
            ended_at = last_done.get(asset.id)
            if ended_at is not None:
                waited = (ended_at - _utc(asset.first_indexed_at)).total_seconds()
                if waited >= 0:
                    to_done.append(waited)
        if to_done:
            part.to_done_median_s = statistics.median(to_done)
            part.to_done_p95_s = _p95(to_done)
        for stage, label in STAGES.items():
            took: list[tuple[str, float, float]] = []
            for asset in mine:
                done = newest.get((asset.id, stage))
                if done is None or done.finished_at is None:
                    continue
                seconds = (_utc(done.finished_at) - _utc(done.started_at)).total_seconds()
                took.append((asset.relative_path, max(seconds, 0.0), asset.duration_s or 0.0))
            lost = failed.get((kind, stage), 0)
            passed = skipped.get((kind, stage), 0)
            if not took and not lost:
                continue
            seconds_each = [seconds for _path, seconds, _length in took]
            entry = StageTimes(
                stage=stage,
                label=label,
                files=len(took),
                median_s=statistics.median(seconds_each) if took else 0.0,
                p95_s=_p95(seconds_each) if took else 0.0,
                max_s=max(seconds_each, default=0.0),
                total_s=sum(seconds_each),
                failed_attempts=lost,
                skipped_attempts=passed,
            )
            if kind == "video" and stage in AGAINST_LENGTH:
                timed = [(seconds, length) for _p, seconds, length in took if length > 0]
                work = sum(seconds for seconds, _length in timed)
                if work > 0:
                    entry.times_real_time = sum(length for _s, length in timed) / work
            if slowest:
                ranked = sorted(took, key=lambda row: row[1], reverse=True)[:slowest]
                entry.slowest = [(path, seconds) for path, seconds, _length in ranked]
            part.stages.append(entry)
        report.kinds.append(part)
    return report


def _clock(seconds: float) -> str:
    """Seconds as a person reads them: 0.4 s, 48 s, 3 min 05 s, 2 h 14 min."""
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes, rest = divmod(round(seconds), 60)
    if minutes < 60:
        return f"{minutes} min {rest:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def _size(size: int) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.0f} MB"


def _files(count: int) -> str:
    return f"{count:,} file" if count == 1 else f"{count:,} files"


def render(report: Report) -> str:
    lines = [f"{report.library}: {_files(report.files)} ({report.chosen})"]
    if report.not_found:
        shown = ", ".join(report.not_found[:5])
        more = f" and {len(report.not_found) - 5} more" if len(report.not_found) > 5 else ""
        lines.append(
            f"Not in the catalogue under that path: {len(report.not_found)} ({shown}{more}). "
            "A file moved since the listing was written is under its new path."
        )
    if not report.files:
        lines.append(
            "Nothing matched. Check the library's name, the folder as the Library page "
            "shows it, and the dates."
        )
        return "\n".join(lines)
    if report.first_start and report.last_finish:
        span = (report.last_finish - report.first_start).total_seconds()
        lines.append(
            f"Work ran from {report.first_start:%Y-%m-%d %H:%M} to "
            f"{report.last_finish:%Y-%m-%d %H:%M} UTC ({_clock(span)} from first to last, "
            f"breaks included) on {', '.join(report.workers)}."
        )
    else:
        lines.append("No stage has finished for these files yet.")
    if report.still_running:
        lines.append(f"{report.still_running} job(s) are still running and are not counted.")
    for part in report.kinds:
        words = KIND_WORDS.get(part.kind, part.kind)
        head = f"\n{words.capitalize()}: {_files(part.files)}, {_size(part.size_bytes)}"
        if part.footage_s:
            head += f", {_clock(part.footage_s)} of footage"
        lines.append(head)
        if not part.stages:
            lines.append("  no stage has finished")
            continue
        lines.append(
            f"  {'stage':<28} {'files':>5} {'median':>12} {'p95':>12} {'slowest':>12} "
            f"{'total':>12} {'x real time':>11}"
        )
        for entry in part.stages:
            speed = f"{entry.times_real_time:.1f}x" if entry.times_real_time else ""
            lines.append(
                f"  {entry.label:<28} {entry.files:>5} {_clock(entry.median_s):>12} "
                f"{_clock(entry.p95_s):>12} {_clock(entry.max_s):>12} "
                f"{_clock(entry.total_s):>12} {speed:>11}"
            )
            notes = []
            if entry.failed_attempts:
                notes.append(f"{entry.failed_attempts} failed attempt(s)")
            if entry.skipped_attempts:
                notes.append(f"{entry.skipped_attempts} skipped")
            if notes:
                lines.append(f"  {'':<28} {', '.join(notes)}, not timed")
            for path, seconds in entry.slowest:
                lines.append(f"  {'':<28} {_clock(seconds):>12}  {path}")
        total = sum(entry.total_s for entry in part.stages)
        lines.append(f"  {'All stages':<28} {'':>5} {'':>12} {'':>12} {'':>12} {_clock(total):>12}")
        if part.to_done_median_s is not None and part.to_done_p95_s is not None:
            lines.append(
                f"  Catalogued to last stage done: median {_clock(part.to_done_median_s)}, "
                f"p95 {_clock(part.to_done_p95_s)} (queue waits included)."
            )
    lines.append(
        "\nTimes are each file's newest successful run of a stage, as the workers "
        "recorded them. Time reading the share and memory use are not recorded."
    )
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m framefound.ops.ingest_times",
        description="How long each ingest stage took on a batch of files. Reads only.",
    )
    parser.add_argument("--library", required=True, help="The library (by name)")
    parser.add_argument("--folder", help="Only files in this folder and under it")
    parser.add_argument("--captured-on", help="Only files shot on this day (2026-12-10)")
    parser.add_argument("--captured-after", help="Only files shot at or after this date or time")
    parser.add_argument("--captured-before", help="Only files shot before this date or time")
    parser.add_argument("--indexed-after", help="Only files catalogued at or after this")
    parser.add_argument("--indexed-before", help="Only files catalogued before this")
    parser.add_argument(
        "--paths-file",
        help="Only the files this listing names: one path a line, or a sort log "
        "(from,to,reason), whose 'to' column is read",
    )
    parser.add_argument(
        "--slowest", type=int, default=0, help="Name this many slowest files for each stage"
    )
    parser.add_argument("--json", action="store_true", help="Print the figures as JSON instead")
    args = parser.parse_args(argv)

    paths: list[str] | None = None
    if args.paths_file:
        try:
            paths = paths_in(Path(args.paths_file))
        except OSError as err:
            raise SystemExit(
                f"--paths-file {args.paths_file!r} cannot be read ({err.strerror}). "
                "Check the path, and that the share it is on is mounted."
            ) from None

    engine = create_async_engine(get_settings().db_url)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            report = await measure(
                db,
                library_name=args.library,
                folder=args.folder,
                captured_after=args.captured_after,
                captured_before=args.captured_before,
                captured_on=args.captured_on,
                indexed_after=args.indexed_after,
                indexed_before=args.indexed_before,
                paths=paths,
                slowest=max(args.slowest, 0),
            )
    except CannotReport as err:
        raise SystemExit(str(err)) from None
    finally:
        await engine.dispose()
    if args.json:
        print(json.dumps(asdict(report), indent=2, default=str))
    else:
        print(render(report))
    return 0 if report.files else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
