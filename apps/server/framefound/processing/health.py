"""Stage health: is a processing stage failing on everything it is given?

Every transcription failed from the day PyAV 19 was installed until
2026-12-01. The interviews of Nov 2-4 had no transcripts, the scanner's
sweep gave each file its three turns and stopped, and the only sign was a
list of failures on the Processing page, which nobody had a reason to open.
This module reads the job history and says, per stage, whether it is
failing now. The alerts banner, the connector's `overview` and its
`processing_status` all show what it finds, with the error grouped and,
where the cause is a known one, what to do about it.

**What is counted.** A stage's history is its finished attempts, newest
first: job rows that are `succeeded` or `failed`. A `skipped` row is a
hand-back or a no-op, a `running` one has no outcome yet, and nobody saw
what happened to an `abandoned` one, so those count neither way.

**Files, not attempts.** A failed job is retried, and every retry writes
its own row: one unreadable recording leaves up to nine failed
transcription rows. Nine rows about one file say something about the file.
So a file counts once, by its newest outcome, and a stage is failing when:

- the last `RUN_LENGTH` files it was given all failed, or
- more than half of at least `BATCH_MIN` files failed in the last
  `BATCH_HOURS` hours.

**When it clears.** `CLEAR_RUN` files succeeding one after another is what
a mended stage looks like, and nothing older than such a run is read. So
an alert goes by itself once the fix is in and a few files have gone
through, without waiting for the day's failures to age out. And it cannot
go while every file still fails, however long ago the last one was tried:
the December failures would have been reported for the whole month.

Such a run can also be luck. When the files the stage first met after it
are themselves mostly failing (`RUN_LENGTH` of them or more, over half
failed), it is not taken as a mend, and the whole day is weighed.

**A retry says nothing new.** The scanner hands a file that failed back
to its stage, hours later, together with the other files that failed.
Five odd files scattered through a good batch then come back one after
another, and would read as five in a row. So a file counts towards a run,
and towards the files since the stage last worked, only if the stage
first met it there. A file it had already been given before its last
success is a known bad file, not news about the stage.

**One library, one kind of file.** The history is also weighed for each
library by itself, and for thumbnails for each kind of file (posters come
from ffmpeg, stills go through Pillow). A library whose every file fails
is reported though another library's successes sit between its failures,
and those successes do not clear its alert. The alert then names the
library or the kind: "Transcribing speech is failing in GELCO". There is
still one alert a stage at most.

**What the numbers are of.** "N of M files failed in the last 24 hours" is
a claim about a day, made only when the rows read hold all of that day and
the stage was not working earlier in it. Otherwise the count is of what
was looked at, the files since the stage last worked: "N of the last M
files failed".

**Thumbnails and proxies.** When ffmpeg cannot make one, the reason is
written on the derivative and the job itself ends `succeeded`
(processing/derivatives.py). Read from the job rows alone, "ffmpeg is not
installed" would look like a healthy stage, so for these two stages a file
whose derivative is marked failed counts as failed, with that reason.

The cost is one indexed read of at most `PROBE_ROWS` rows per stage
(`ix_jobs_task_started`), and one more by file (`ix_jobs_task_asset`) for
a stage that has both failures and older rows than were read.
"""

import re
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Derivative, Job, Library
from framefound.media.detect import SUPPORTED_EXTENSIONS

# This many files failing one after another is a stage failing, not a file.
RUN_LENGTH = 5
# Or most of a day's batch: more than half of at least this many files.
BATCH_MIN = 10
BATCH_HOURS = 24
# This many files succeeding one after another is a stage that works again.
CLEAR_RUN = 5
# How far back one stage's history is read. Enough for a day's batch on a
# busy day; past it the counts are of the newest attempts only.
PROBE_ROWS = 200
# A grouped error is a label, not a log: the Processing page has each one.
ERROR_CHARS = 160

# Every stage that writes job rows (each name processing/tasks.py passes to
# `_with_asset`), in pipeline order, with the words an alert opens with:
# "<words> is failing". A stage missing from here is never checked, so
# test_stage_health.py compares this list with tasks.py.
STAGES: dict[str, str] = {
    "extract_metadata": "Reading file details",
    "generate_derivatives": "Making thumbnails",
    "generate_proxy": "Making video proxies",
    "sample_frames": "Sampling frames",
    "embed_frames": "Indexing for visual search",
    "transcribe_asset": "Transcribing speech",
    "analyze_motion": "Analysing shot motion",
    "describe_shots": "Describing shots",
    "verify_content_hash": "Fingerprinting whole files",
}

# The stages whose failures are written on what they make rather than on
# the job (see the module's note), and the derivative kinds each makes.
MADE_BY: dict[str, tuple[str, ...]] = {
    "generate_derivatives": ("thumbnail", "preview", "poster", "waveform"),
    "generate_proxy": ("proxy",),
}
# Reasons written on a derivative that are a known limit, not a fault: no
# Blackmagic RAW decoder runs here yet (docs/mac.md, Known limits). Such a
# clip says nothing about whether the stage works, so it counts neither way.
NOT_FAULTS = (
    "BRAW proxies arrive with the GPU upgrade",
    "BRAW decoder is not installed on this server",
)

_FINISHED = ("succeeded", "failed")

# What a kind of file is called in an alert: "... is failing for videos".
KIND_WORDS = {"image": "stills", "video": "videos", "audio": "sound files"}
# An alert names this many libraries and counts the rest.
NAMES_SHOWN = 3
# What is said where no fix is known. One wording for the banner, the
# connector and the Processing page (apps/web/src/lib/processing.ts NO_FIX).
NO_FIX = "No fix is recorded for this error."


@dataclass(frozen=True)
class KnownError:
    """An error whose cause has been met before, and what fixed it."""

    key: str
    contains: str  # found in the grouped error, whatever the capitals
    fix: str


LOW_SPACE = "low-space"

# Only fixes this repository's own documents state: docs/mac.md ("When
# something is wrong") and the CHANGELOG of 2026-12-01 for the first,
# docs/storage.md ("The low-space guard") for the second.
KNOWN_ERRORS: tuple[KnownError, ...] = (
    KnownError(
        key="pyav-19",
        contains="unexpected keyword argument 'metadata_errors'",
        fix=(
            "PyAV 19 removed an argument faster-whisper passes. Run `framefound update`: it "
            "brings the release that holds PyAV below 19 and restarts the workers. Then "
            "queue the backlog again, because the scanner stops retrying a file after three "
            "failed turns: `framefound ops requeue_transcripts --library <name>` reports, "
            "--apply queues."
        ),
    ),
    KnownError(
        key=LOW_SPACE,
        contains="free for previews; generation pauses below",
        fix=(
            "The disk that holds previews is below its free-space floor "
            "(FRAMEFOUND_MIN_FREE_GB), so nothing new is written to it. Free space "
            "there, or move a bulky kind to another drive on the Storage page."
        ),
    ),
)


@dataclass(frozen=True)
class StageAlert:
    """One stage that is failing, with the error grouped and what to do."""

    stage: str  # the task name jobs carry: "transcribe_asset", "extract_metadata", ...
    failed: int  # files in the window looked at whose newest attempt failed
    of: int  # files in that window that finished either way
    in_a_row: int  # files that failed one after another, up to the newest
    error: str  # the commonest error message, numbers and paths taken out
    fix: str | None  # what to do about it, where that is known
    since: datetime | None  # the first failure of the current run
    label: str = ""  # the stage in plain words: "Transcribing speech"
    # Which files, when not all the stage is given: "in GELCO", "for videos".
    where: str = ""
    # `failed` and `of` count this many hours back; None: the stage's files
    # since it last worked, whatever their age (nothing ran lately).
    window_hours: int | None = None
    error_files: int = 0  # how many of the failed files carry `error`
    cause: str | None = None  # the known error's key, where it is one
    # The run reaches further back than was read, so `in_a_row` and `since`
    # are the least they can be.
    more: bool = False


@dataclass(frozen=True)
class _Attempt:
    unit: uuid.UUID  # the file; an attempt on no file stands for itself
    failed: bool
    started_at: datetime
    error: str | None
    library: str | None = None  # the name of the file's library
    kind: str | None = None  # the file's media type: image, video, audio


def _utc(when: datetime) -> datetime:
    """SQLite hands a stored time back without its zone; it was UTC."""
    return when if when.tzinfo else when.replace(tzinfo=UTC)


# --- grouping errors ---------------------------------------------------------

_EXTENSIONS = "|".join(sorted(SUPPORTED_EXTENSIONS | {"srt", "vtt", "xml"}, key=len, reverse=True))
_URL = re.compile(r"https?://\S+")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
# A quoted string with a slash in it: Python's own way of naming a file.
_QUOTED_PATH = re.compile(r"""(['"])[^'"\n]*[/\\][^'"\n]*\1""")
# From a leading slash to a file extension, spaces allowed on the way:
# "/Volumes/GELCO/To Sort/MVI_5243.MP4".
_PATH_TO_FILE = re.compile(
    r"""(?<![\w<.])/(?:[^/\n:'"<>|]+/)*[^/\n:'"<>|]*?\.[A-Za-z0-9]{2,5}(?![A-Za-z0-9])"""
)
_PATH = re.compile(r"""(?<![\w<.])/[^\s:'",;)\]]+""")
_FILE = re.compile(rf"""[^\s/'":<>]+\.(?:{_EXTENSIONS})\b""", re.I)
_HEX = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{12,}\b", re.I)
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")


def group_error(error: str | None) -> str:
    """`error` with what differs from file to file taken out, so the same
    failure on 300 files reads as one line: ids, paths, file names and
    numbers become `<id>`, `<path>`, `<file>` and `<n>`.

    Its first line only, and no longer than `ERROR_CHARS`. A guess made
    with patterns: a path with a space in it and no file extension is only
    partly recognised, and then two files' errors stay apart. That costs a
    lower count, never a wrong one.
    """
    lines = (error or "").strip().splitlines()
    text = lines[0].strip() if lines else ""
    if not text:
        return "no error recorded"
    text = _URL.sub("<url>", text)
    text = _UUID.sub("<id>", text)
    text = _QUOTED_PATH.sub(lambda m: f"{m.group(1)}<path>{m.group(1)}", text)
    text = _PATH_TO_FILE.sub("<path>", text)
    text = _PATH.sub("<path>", text)
    text = _FILE.sub("<file>", text)
    text = _HEX.sub("<id>", text)
    text = _NUMBER.sub("<n>", text)
    text = " ".join(text.split())
    return text if len(text) <= ERROR_CHARS else text[: ERROR_CHARS - 1] + "…"


def known_error(grouped: str) -> KnownError | None:
    lowered = grouped.lower()
    return next((known for known in KNOWN_ERRORS if known.contains.lower() in lowered), None)


# --- reading one stage's history ---------------------------------------------


async def _history(db: AsyncSession, stage: str) -> tuple[list[_Attempt], bool]:
    """The stage's newest finished attempts, newest first, and whether
    there are older ones that were not read."""
    columns: list[Any] = [
        Job.id,
        Job.asset_id,
        Job.status,
        Job.started_at,
        Job.error,
        Asset.media_type,
        Library.name.label("library"),
    ]
    kinds = MADE_BY.get(stage)
    if kinds:
        # '' rather than NULL for a failed derivative with no reason on it,
        # so "none failed" and "failed, no reason" stay apart.
        columns.append(
            select(func.min(func.coalesce(Derivative.error, "")))
            .where(
                Derivative.asset_id == Job.asset_id,
                Derivative.kind.in_(kinds),
                Derivative.status == "failed",
            )
            .correlate(Job)
            .scalar_subquery()
            .label("left_failed")
        )
    rows = (
        await db.execute(
            select(*columns)
            .outerjoin(Asset, Asset.id == Job.asset_id)
            .outerjoin(Library, Library.id == Asset.library_id)
            .where(Job.task_name == stage, Job.status.in_(_FINISHED))
            .order_by(Job.started_at.desc())
            .limit(PROBE_ROWS)
        )
    ).all()
    attempts: list[_Attempt] = []
    for row in rows:
        failed = row.status == "failed"
        error: str | None = row.error
        left_failed: str | None = row.left_failed if kinds else None
        if not failed and left_failed is not None:
            if left_failed in NOT_FAULTS:
                continue
            failed, error = True, left_failed or "The file could not be processed"
        attempts.append(
            _Attempt(
                unit=uuid.UUID(str(row.asset_id if row.asset_id is not None else row.id)),
                failed=failed,
                started_at=_utc(row.started_at),
                error=error,
                library=row.library,
                kind=row.media_type,
            )
        )
    return attempts, len(rows) >= PROBE_ROWS


async def _met_earlier(
    db: AsyncSession, stage: str, history: Sequence[_Attempt]
) -> frozenset[uuid.UUID]:
    """The files that failed in `history` and that the stage was also given
    before the oldest row of it: retries whose first attempt was not read.
    Asked only of a history that was cut short and holds both a failure and
    a success, the one case where the answer can change the verdict."""
    failed = {attempt.unit for attempt in history if attempt.failed}
    if not failed or len(failed) == len({attempt.unit for attempt in history}):
        return frozenset()
    rows = await db.execute(
        select(Job.asset_id)
        .where(
            Job.task_name == stage,
            Job.asset_id.in_(sorted(failed)),
            Job.status.in_(_FINISHED),
            Job.started_at < history[-1].started_at,
        )
        .distinct()
    )
    return frozenset(uuid.UUID(str(row[0])) for row in rows)


def _clear_run(history: Sequence[_Attempt]) -> int | None:
    """Where the stage last plainly worked: the index of the newest attempt
    of the newest `CLEAR_RUN` files that succeeded one after another, or
    None when there has been no such run."""
    streak: set[uuid.UUID] = set()
    start = 0
    for index, attempt in enumerate(history):
        if attempt.failed:
            streak.clear()
            continue
        if not streak:
            start = index
        streak.add(attempt.unit)
        if len(streak) >= CLEAR_RUN:
            return start
    return None


def _met_before(
    history: Sequence[_Attempt], index: int, earlier: frozenset[uuid.UUID]
) -> set[uuid.UUID]:
    """The files the stage had been given before `history[index]`: those
    with an older attempt among the rows read, and `earlier`, those with
    one further back still. Older by the clock, so two rows written in the
    same instant do not make one of them a retry."""
    moment = history[index].started_at
    known = {attempt.unit for attempt in history[index:] if attempt.started_at < moment}
    return known | earlier


def _files(attempts: Sequence[_Attempt]) -> dict[uuid.UUID, _Attempt]:
    """Each file's newest attempt (`attempts` is newest first)."""
    newest: dict[uuid.UUID, _Attempt] = {}
    for attempt in attempts:
        newest.setdefault(attempt.unit, attempt)
    return newest


def judge(
    stage: str,
    history: Sequence[_Attempt],
    now: datetime,
    *,
    cut: bool = False,
    earlier: frozenset[uuid.UUID] = frozenset(),
) -> StageAlert | None:
    """The alert `history` (newest first) calls for, or None. The rules are
    the module's note; this is them, with no database in the way. `cut`
    says older attempts exist than the ones in `history`, and `earlier`
    names the files that have one."""
    # The failures up to the newest attempt, less the retries among them.
    ending = next((i for i, attempt in enumerate(history) if not attempt.failed), len(history))
    known = _met_before(history, ending, earlier) if ending < len(history) else set()
    run = [attempt for attempt in history[:ending] if attempt.unit not in known]
    # Every attempt read was a failure and there are more behind them.
    more = cut and ending == len(history)

    worked = _clear_run(history)
    if worked is None:
        return _weigh(stage, history, history, run, now, cut=cut, more=more)
    # What the stage first met after it last worked.
    known = _met_before(history, worked, earlier)
    current = [attempt for attempt in history[:worked] if attempt.unit not in known]
    alert = _weigh(stage, history, current, run, now, cut=cut, more=more)
    if alert is not None:
        return alert
    # Luck, not a mend, when the files after the run mostly fail too: then
    # the day is weighed whole. One bad file after a mend is not that.
    after = _files(current)
    failed = sum(1 for attempt in after.values() if attempt.failed)
    if len(after) >= RUN_LENGTH and failed * 2 > len(after):
        return _weigh(stage, history, history, run, now, cut=cut, more=more)
    return None


def _weigh(
    stage: str,
    history: Sequence[_Attempt],
    current: Sequence[_Attempt],
    run: Sequence[_Attempt],
    now: datetime,
    *,
    cut: bool,
    more: bool,
) -> StageAlert | None:
    """The two rules, over `current`: the attempts of `history` that are
    to be counted. `run` is the failures up to the newest attempt."""
    in_a_row = len({attempt.unit for attempt in run})

    day_start = now - timedelta(hours=BATCH_HOURS)
    today = [attempt for attempt in current if attempt.started_at >= day_start]
    day = _files(today)
    day_failed = sum(1 for attempt in day.values() if attempt.failed)
    by_run = in_a_row >= RUN_LENGTH
    by_batch = len(day) >= BATCH_MIN and day_failed * 2 > len(day)
    if not (by_run or by_batch):
        return None

    # "In the last 24 hours" is said only of a whole day's work: when what
    # is counted reaches back past the day's start, or is everything the
    # stage ever did. A day that began with the stage working, or one with
    # more rows than were read, would be stated short. Then, and when the
    # run began before today or nothing ran today at all, the numbers are
    # of everything since the stage last worked, as far back as was read.
    whole_day = len(today) < len(current) or (len(current) == len(history) and not cut)
    if today and whole_day and (by_batch or day_failed >= in_a_row):
        window, hours = day, BATCH_HOURS
    else:
        window, hours = _files(current), None
    failures = [attempt for attempt in window.values() if attempt.failed]
    grouped = Counter(group_error(attempt.error) for attempt in failures)
    error, error_files = grouped.most_common(1)[0]
    known = known_error(error)
    return StageAlert(
        stage=stage,
        failed=len(failures),
        of=len(window),
        in_a_row=in_a_row,
        error=error,
        fix=known.fix if known else None,
        since=run[-1].started_at if run else None,
        label=STAGES.get(stage) or stage.replace("_", " ").capitalize(),
        window_hours=hours,
        error_files=error_files,
        cause=known.key if known else None,
        more=more,
    )


def _named(names: Sequence[str]) -> str:
    """`GELCO`, `GELCO and Intel`, `GELCO, Intel and 2 more`."""
    names = sorted(names)
    if len(names) > NAMES_SHOWN:
        return f"{', '.join(names[: NAMES_SHOWN - 1])} and {len(names) - NAMES_SHOWN + 1} more"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _one_part(
    stage: str,
    history: Sequence[_Attempt],
    now: datetime,
    whole: StageAlert | None,
    part_of: Callable[[_Attempt], str | None],
    words: Callable[[Sequence[str]], str],
    *,
    cut: bool,
    earlier: frozenset[uuid.UUID],
) -> StageAlert | None:
    """The alert for the libraries, or the kinds of file, the stage fails
    on, when it does not fail on all of them. `part_of` says which one an
    attempt belongs to and `words` names them: "in GELCO".

    With no alert for the stage as a whole, any part that fails by itself
    is one: this is the library that was hidden. With one, a part is named
    only when another part demonstrably works: it is not mostly failing,
    and a file of it got through after the failures began. A library that
    was given nothing lately proves nothing about the stage."""
    parts: dict[str, list[_Attempt]] = {}
    for attempt in history:
        name = part_of(attempt)
        if name is not None:
            parts.setdefault(name, []).append(attempt)
    if len(parts) < 2:
        return None
    failing = {
        name: alert
        for name, attempts in parts.items()
        if (alert := judge(stage, attempts, now, cut=cut, earlier=earlier)) is not None
    }
    if not failing:
        return None
    if whole is not None:
        if len(failing) == len(parts):
            return None
        day_start = now - timedelta(hours=BATCH_HOURS)
        began = min(alert.since or day_start for alert in failing.values())
        works = False
        for name, attempts in parts.items():
            if name in failing:
                continue
            files = _files(attempts)
            if sum(1 for attempt in files.values() if attempt.failed) * 2 > len(files):
                return None  # failing too, only not yet by enough files to say so
            works = works or any(not a.failed and a.started_at > began for a in attempts)
        if not works:
            return None
    alert = next(iter(failing.values()))
    if len(failing) > 1:
        # One alert a stage: the failing parts weighed together, or, where
        # together they make no alert, the one with the most failures.
        together = [attempt for attempt in history if part_of(attempt) in failing]
        joined = judge(stage, together, now, cut=cut, earlier=earlier)
        if joined is None:
            name, alert = max(failing.items(), key=lambda item: item[1].failed)
            failing = {name: alert}
        else:
            alert = joined
    # A part's run cannot be followed past the rows read (`_whole_run`
    # counts the whole stage), so there it stays "at least".
    return replace(alert, where=words(list(failing)))


def judge_parts(
    stage: str,
    history: Sequence[_Attempt],
    now: datetime,
    *,
    cut: bool = False,
    earlier: frozenset[uuid.UUID] = frozenset(),
) -> StageAlert | None:
    """`judge`, over the whole history and over each library's part of it
    (and each kind of file's, for thumbnails): the one alert for the
    stage, naming the library or kind when only that part is failing."""
    whole = judge(stage, history, now, cut=cut, earlier=earlier)
    cuts: list[tuple[Callable[[_Attempt], str | None], Callable[[Sequence[str]], str]]] = [
        (lambda attempt: attempt.library, lambda names: f"in {_named(names)}")
    ]
    if stage == "generate_derivatives":
        cuts.append(
            (
                lambda attempt: KIND_WORDS.get(attempt.kind or ""),
                lambda names: f"for {_named(names)}",
            )
        )
    narrowed = [
        alert
        for part_of, words in cuts
        if (
            alert := _one_part(stage, history, now, whole, part_of, words, cut=cut, earlier=earlier)
        )
        is not None
    ]
    if not narrowed:
        return whole
    # Two ways of naming it (a library, a kind): the one that fails most.
    return max(narrowed, key=lambda alert: alert.failed / alert.of)


async def _whole_run(db: AsyncSession, alert: StageAlert) -> StageAlert:
    """`alert` with its run measured to the start, for a run longer than
    the rows read: how many files, and since when. "Since Nov 2" is the
    part that says how much is missing.

    Not for the stages in `MADE_BY`: their failures are not all on the job
    rows, so the run cannot be counted from them, and it stays "at least".
    Nor for an alert about one library or kind: the count here is of the
    whole stage.
    """
    if alert.stage in MADE_BY or alert.where:
        return alert
    last_worked = (
        await db.execute(
            select(func.max(Job.started_at)).where(
                Job.task_name == alert.stage, Job.status == "succeeded"
            )
        )
    ).scalar_one()
    failed_since = [Job.task_name == alert.stage, Job.status == "failed"]
    if last_worked is not None:
        failed_since.append(Job.started_at > last_worked)
    files, since = (
        await db.execute(
            select(
                func.count(func.distinct(func.coalesce(Job.asset_id, Job.id))),
                func.min(Job.started_at),
            ).where(*failed_since)
        )
    ).one()
    if since is None:
        return alert
    return replace(alert, in_a_row=max(alert.in_a_row, int(files)), since=_utc(since), more=False)


async def stage_alerts(db: AsyncSession, *, now: datetime | None = None) -> list[StageAlert]:
    """Stages whose recent files failed several in a row, or mostly; in
    pipeline order. Empty when nothing is failing."""
    moment = _utc(now) if now is not None else datetime.now(UTC)
    alerts: list[StageAlert] = []
    for stage in STAGES:
        history, cut = await _history(db, stage)
        earlier = await _met_earlier(db, stage, history) if cut else frozenset()
        alert = judge_parts(stage, history, moment, cut=cut, earlier=earlier)
        if alert is None:
            continue
        alerts.append(await _whole_run(db, alert) if alert.more else alert)
    return alerts


# --- saying it ---------------------------------------------------------------


def counts(alert: StageAlert) -> str:
    """How much of the stage failed, as a clause: `37 of 40 files failed in
    the last 24 hours, 31 in a row since 2026-11-02 14:02 UTC`."""
    if alert.window_hours is not None:
        window = f"in the last {alert.window_hours} hours"
        text = f"{alert.failed:,} of {alert.of:,} files failed {window}"
    else:
        text = f"{alert.failed:,} of the last {alert.of:,} files failed"
    if alert.in_a_row:
        text += f", {'at least ' if alert.more else ''}{alert.in_a_row:,} in a row"
        if alert.since is not None:
            text += f" since {_utc(alert.since).astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    return text


def title(alert: StageAlert) -> str:
    """`Transcribing speech is failing`, `... is failing in GELCO`."""
    label = alert.label or STAGES.get(alert.stage) or alert.stage
    return f"{label} is failing" + (f" {alert.where}" if alert.where else "")


def what_to_do(alert: StageAlert) -> str:
    """The fix, or where to look when none is known. The banner and the
    connector both say this, so they cannot drift apart.

    The Processing page lists failed jobs, the newest twenty. A thumbnail
    or proxy that could not be made is written on the file it would have
    been, and its job ends `succeeded`, so for those stages the page has
    no such list and none is promised."""
    if alert.fix:
        return alert.fix
    if alert.stage in MADE_BY:
        return NO_FIX
    return f"{NO_FIX} The Processing page lists the newest failures."


def alert_lines(alerts: list[StageAlert]) -> list[str]:
    """One short line per alert, for the MCP tools: the stage, how much of
    it failed, the error, and the fix or where to look. A fix that several
    stages share (a full preview disk stops three of them) is given once,
    on the first; the others point to it. Where to look when no fix is
    known is likewise said once."""
    lines = []
    given: dict[str, str] = {}  # a fix, and the alert that carries it
    pointed = False
    for alert in alerts:
        shared = "" if alert.error_files >= alert.failed else f" (on {alert.error_files:,} of them)"
        if not alert.fix:
            fix = NO_FIX if pointed else what_to_do(alert)
            pointed = pointed or fix != NO_FIX
        elif alert.fix in given:
            fix = f"Fix: the same as for {given[alert.fix]}."
        else:
            fix = f"Fix: {alert.fix}"
            given[alert.fix] = title(alert).replace(" is failing", "", 1)
        lines.append(f'{title(alert)}: {counts(alert)}. Error{shared}: "{alert.error}". {fix}')
    return lines
