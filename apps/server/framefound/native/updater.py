"""Updating from the System page: what `framefound update` does, started by
a button instead of a Terminal.

The update restarts every service, the API that was asked for it included.
So the API does not run it: it starts this module as a program of its own
(`python -m framefound.native.updater`), in a session of its own so that
launchd, stopping the API, does not take it down too. That program runs
`framefound update`, sends everything it says to `logs/update.log`, and
keeps `run/update.json` saying how far it got. The page reads both.

Only an install made by `framefound install` (docs/mac.md) can be updated
this way. Anything else says so, and says what to do instead.
"""

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from framefound import __version__
from framefound.native import proc
from framefound.native.layout import Layout

# How much of the log the page is given: the end of it, where the reason is.
TAIL_BYTES = 6000
# The releases named on the page before "and N more".
CHANGES_SHOWN = 20
FETCH_TIMEOUT_S = 60.0
# How long a run that was asked for is taken to be running before its
# program has said so itself.
STARTING_S = 60.0


class CannotUpdate(Exception):
    """Why an update was not started, as a sentence for the page."""


@dataclass
class Standing:
    """Where this install is against the latest release."""

    can_update: bool
    why_not: str = ""
    version: str = __version__
    commit: str = ""
    behind: int = 0
    # The newest first: one line for each change the update would bring.
    changes: list[str] = field(default_factory=list)
    # Files edited on this Mac that the release changes too. An update
    # stops rather than overwrite one (cli.why_the_pull_stopped).
    in_the_way: list[str] = field(default_factory=list)
    checked_at: str | None = None
    check_failed: str = ""


@dataclass
class Run:
    """The newest update started from the page."""

    state: str = "none"  # none | running | succeeded | failed | stopped
    started_at: str | None = None
    finished_at: str | None = None
    from_commit: str = ""
    to_commit: str = ""
    log: str = ""


def state_file(layout: Layout) -> Path:
    return layout.run / "update.json"


def check_file(layout: Layout) -> Path:
    return layout.run / "update-check.json"


def log_file(layout: Layout) -> Path:
    return layout.logs / "update.log"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _git(source: Path, *words: str, timeout: float = 30.0) -> list[str] | None:
    """What `git <words>` lists about the checkout; None when git cannot say."""
    try:
        done = proc.run(
            ["git", "-C", str(source), *words], capture=True, check=False, timeout=timeout
        )
    except proc.CommandFailed:
        return None
    if done.returncode != 0:
        return None
    return [line.strip() for line in (done.stdout or "").splitlines() if line.strip()]


def _read(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(record))
    os.replace(partial, path)


def why_not(layout: Layout) -> str:
    """Why this install cannot be updated from the page; "" when it can."""
    if not layout.env_file.is_file():
        return (
            "This FrameFound was not set up with `framefound install`, so it is "
            "updated the way it was installed (for containers: pull the new images "
            "and start them again)."
        )
    if not (layout.source / ".git").exists():
        return f"{layout.source} is not a git checkout, so there is no release to pull."
    return ""


def standing(layout: Layout, *, fetch: bool = False) -> Standing:
    """Where the install is. With `fetch`, asks the release's server first
    (the only step that leaves this Mac); without, answers from what the
    last check brought."""
    reason = why_not(layout)
    if reason:
        return Standing(can_update=False, why_not=reason)
    source = layout.source
    failed = ""
    if fetch:
        if _git(source, "fetch", "--quiet", timeout=FETCH_TIMEOUT_S) is None:
            failed = (
                "The release server did not answer, so this is as of the last check. "
                "Check this Mac's internet connection and try again."
            )
        else:
            _write(check_file(layout), {"checked_at": _now()})
    head = _git(source, "rev-parse", "--short", "HEAD") or [""]
    counted = _git(source, "rev-list", "--count", "HEAD..@{upstream}")
    behind = int(counted[0]) if counted and counted[0].isdigit() else 0
    changes = _git(source, "log", "--format=%s", f"-n{CHANGES_SHOWN}", "HEAD..@{upstream}") or []
    edited = set(_git(source, "diff", "--name-only", "HEAD") or ())
    incoming = set(_git(source, "diff", "--name-only", "HEAD...@{upstream}") or ())
    return Standing(
        can_update=True,
        commit=head[0],
        behind=behind,
        changes=changes,
        in_the_way=sorted(edited & incoming),
        checked_at=_read(check_file(layout)).get("checked_at"),
        check_failed=failed,
    )


def _alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _tail(path: Path, start: int) -> str:
    """The end of the log, from where this run began writing."""
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(min(start, size), size - TAIL_BYTES))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def last_run(layout: Layout) -> Run:
    record = _read(state_file(layout))
    if not record:
        return Run()
    if record.get("finished_at"):
        state = "succeeded" if record.get("exit_code") == 0 else "failed"
    elif _alive(record.get("pid")) or _starting(record):
        state = "running"
    else:
        # Started, never finished, and no longer there: the Mac was
        # restarted or the program was stopped part way.
        state = "stopped"
    return Run(
        state=state,
        started_at=record.get("started_at"),
        finished_at=record.get("finished_at"),
        from_commit=str(record.get("from_commit") or ""),
        to_commit=str(record.get("to_commit") or ""),
        log=_tail(log_file(layout), int(record.get("log_from") or 0)),
    )


def _starting(record: dict[str, Any]) -> bool:
    """Whether the record is of a run asked for moments ago whose program
    has not yet written its own pid: running, as far as anyone can tell."""
    if record.get("pid") is not None:
        return False
    try:
        began = datetime.fromisoformat(str(record.get("started_at")))
    except ValueError:
        return False
    return (datetime.now(UTC) - began).total_seconds() < STARTING_S


def start(layout: Layout, *, spawn: Callable[..., Any] = subprocess.Popen) -> Run:
    """Start the update as its own program and return at once.

    The run's record is written here, whole, before the program exists,
    and never by this side again: from then on the program is the only
    writer. Written after the spawn, a quick program could read the last
    run's record, or have its ending overwritten by this side's start."""
    reason = why_not(layout)
    if reason:
        raise CannotUpdate(reason)
    if last_run(layout).state == "running":
        raise CannotUpdate("An update is already running.")
    log = log_file(layout)
    log.parent.mkdir(parents=True, exist_ok=True)
    began = log.stat().st_size if log.is_file() else 0
    head = _git(layout.source, "rev-parse", "--short", "HEAD") or [""]
    record = {"pid": None, "started_at": _now(), "from_commit": head[0], "log_from": began}
    _write(state_file(layout), record)
    try:
        with log.open("ab") as out:
            spawn(
                [str(layout.python), "-m", "framefound.native.updater"],
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                cwd=str(layout.home),
                # Its own session and process group: launchd ends the API's
                # group when it stops the API, and this must outlive that.
                start_new_session=True,
            )
    except OSError as err:
        _write(state_file(layout), {**record, "finished_at": _now(), "exit_code": 1})
        raise CannotUpdate(f"The update could not be started ({err.strerror or err}).") from err
    return last_run(layout)


def run(layout: Layout, *, call: Callable[..., Any] = subprocess.run) -> int:
    """The program `start` starts: run `framefound update`, wait for it, and
    write down how it ended. It only waits, so it does not matter that the
    code underneath it is replaced while it does."""
    path = state_file(layout)
    asked = _read(path)
    if asked.get("finished_at") or asked.get("pid") is not None:
        # Not the record `start` just wrote (run by hand, or an old run's):
        # nothing of it belongs to this run.
        asked = {}
    record: dict[str, Any] = {
        "pid": os.getpid(),
        "started_at": asked.get("started_at") or _now(),
        "from_commit": asked.get("from_commit")
        or (_git(layout.source, "rev-parse", "--short", "HEAD") or [""])[0],
        "log_from": asked.get("log_from") or 0,
    }
    _write(path, record)
    print(f"--- update started {record['started_at']} ---", flush=True)
    code = 1
    try:
        done = call(
            [str(layout.python), "-m", "framefound.native", "update"],
            stdin=subprocess.DEVNULL,
            check=False,
        )
        code = int(done.returncode)
    finally:
        head = _git(layout.source, "rev-parse", "--short", "HEAD") or [""]
        record.update({"finished_at": _now(), "exit_code": code, "to_commit": head[0]})
        with contextlib.suppress(OSError):
            _write(path, record)
        print(f"--- update ended with exit code {code} ---", flush=True)
    return code


def as_dict(found: Standing | Run) -> dict[str, Any]:
    return asdict(found)


if __name__ == "__main__":
    sys.exit(run(Layout.default()))
