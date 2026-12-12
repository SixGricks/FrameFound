"""Filesystem watcher: near-real-time pickup between reconciliation scans.

Watchdog events are treated as *hints*, never truth — SMB/NFS mounts drop and
duplicate events routinely. Every hinted path goes through the two-observation
stability gate before the shared upsert path runs.

What the events cannot be relied on for is a change another computer made.
Watchdog asks the operating system (FSEvents on macOS, inotify on Linux), and
each reports what went through that machine's own kernel. inotify's manual
says outright that it does not catch remote events on a network filesystem,
and FSEvents promises nothing about a mounted share. A shoot copied onto the
NAS from a laptop reaches the share without passing through this machine, so
no event need be raised here. That is why new footage also arrives by a
second route, the hot folders (scanner/hot.py), which lists the folders it
lands in every few minutes and offers what it finds to the same queue and
the same gate.

Departures (deletes, and moves out of a watched tree) get their own lane with
a much longer grace period. A delete event is never acted on directly: after
the grace period the path is stat'd, and only a path that is genuinely gone
flips its asset to `missing`. Nothing is ever removed from the catalogue here
— reconciliation stays the authority, this just shortens the window where the
UI lists files that are no longer there.

Moved directories are the case worth care: watchdog reports the folder move
and says nothing about the files inside it, so the destination subtree is
walked explicitly. Each file then lands in the normal indexing path, where
move detection rebinds the existing row by content instead of indexing a
duplicate.
"""

import os
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import structlog

from framefound.media.detect import media_type_for
from framefound.scanner.stability import FileObservation

log = structlog.get_logger()


def observe_file(path: Path, now: float | None = None) -> FileObservation | None:
    """What `path` looks like right now, or None when it is not there.
    `now` is the observer's clock reading, for a queue that keeps its own."""
    try:
        st = path.stat()
        with path.open("rb") as fh:
            fh.read(1)
        readable = True
    except OSError:
        try:
            st = path.stat()
        except OSError:
            return None
        readable = False
    return FileObservation(
        size_bytes=st.st_size,
        mtime_epoch=st.st_mtime,
        observed_at_epoch=time.time() if now is None else now,
        readable=readable,
    )


# A moved folder can hold a lot of files. The walk is bounded so a stray move
# of an entire archive root cannot pin a watchdog thread indefinitely; anything
# past the cap is left to the reconciliation scan, and the shortfall is logged
# rather than passed over in silence.
MAX_MOVED_TREE_FILES = 5000


@dataclass
class Candidate:
    library_id: uuid.UUID
    relative_path: str
    first: FileObservation
    queued_at: float


@dataclass
class Departure:
    """A path a watchdog event claims is gone. Believed only after a stat."""

    library_id: uuid.UUID
    relative_path: str
    is_directory: bool
    noticed_at: float


class WatchQueue:
    """Thread-safe pending set fed by watchdog threads and the hot-folder
    pass, drained by the scanner's async loop.

    `clock` is where every "when" in the queue comes from: the wall clock,
    or a test's own, so the waiting the gate does can be stepped through
    without sleeping.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._items: dict[tuple[uuid.UUID, str], Candidate] = {}
        self._departures: dict[tuple[uuid.UUID, str], Departure] = {}

    def observe(self, path: Path) -> FileObservation | None:
        """`observe_file`, timed by this queue's clock."""
        return observe_file(path, self._clock())

    def offer(self, library_id: uuid.UUID, root: Path, abs_path: str) -> None:
        path = Path(abs_path)
        if media_type_for(path.name) is None or path.name.startswith("."):
            return
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            return
        observation = self.observe(path)
        if observation is None:
            return
        with self._lock:
            key = (library_id, rel)
            existing = self._items.get(key)
            if existing is None or existing.first.size_bytes != observation.size_bytes:
                self._items[key] = Candidate(library_id, rel, observation, self._clock())
            # A path that just arrived is no longer a departure: an editor that
            # saves by replacing a file emits delete-then-create, and acting on
            # the delete would flap the asset to `missing` and straight back.
            self._departures.pop(key, None)

    def offer_tree(self, library_id: uuid.UUID, root: Path, abs_dir: str) -> None:
        """Queue every media file under a directory that has just appeared.

        Watchdog reports a directory move as one event and stays silent about
        its contents, so a folder dragged between libraries would otherwise go
        unnoticed until the next reconciliation scan.
        """
        seen = 0
        for dirpath, dirnames, filenames in os.walk(abs_dir):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in filenames:
                if seen >= MAX_MOVED_TREE_FILES:
                    log.warning(
                        "watcher.moved_tree_truncated",
                        directory=abs_dir,
                        limit=MAX_MOVED_TREE_FILES,
                        note="remainder picked up by the next reconciliation scan",
                    )
                    return
                self.offer(library_id, root, os.path.join(dirpath, name))
                seen += 1

    def depart(self, library_id: uuid.UUID, root: Path, abs_path: str, is_directory: bool) -> None:
        path = Path(abs_path)
        if not is_directory and (media_type_for(path.name) is None or path.name.startswith(".")):
            return
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            return
        with self._lock:
            key = (library_id, rel)
            self._items.pop(key, None)
            self._departures.setdefault(
                key, Departure(library_id, rel, is_directory, self._clock())
            )

    def departures_due(self, min_age_seconds: float) -> list[Departure]:
        cutoff = self._clock() - min_age_seconds
        with self._lock:
            ready = [d for d in self._departures.values() if d.noticed_at <= cutoff]
            for departure in ready:
                del self._departures[(departure.library_id, departure.relative_path)]
            return ready

    def due(self, min_age_seconds: float) -> list[Candidate]:
        cutoff = self._clock() - min_age_seconds
        with self._lock:
            ready = [c for c in self._items.values() if c.queued_at <= cutoff]
            for candidate in ready:
                del self._items[(candidate.library_id, candidate.relative_path)]
            return ready

    def put_back(self, candidates: Sequence[Candidate]) -> None:
        """Return candidates `due` handed out and nobody got to. Each keeps
        its first look and its place in the queue; one whose path has been
        offered again since is left to the newer entry."""
        with self._lock:
            for candidate in candidates:
                self._items.setdefault((candidate.library_id, candidate.relative_path), candidate)

    def requeue(self, candidate: Candidate, observation: FileObservation) -> None:
        """Still unstable: keep watching with the fresher observation."""
        with self._lock:
            self._items[(candidate.library_id, candidate.relative_path)] = Candidate(
                candidate.library_id, candidate.relative_path, observation, self._clock()
            )


def start_observer(library_id: uuid.UUID, root: Path, queue: WatchQueue) -> object | None:
    """Start a watchdog observer for one library. Returns None when watchdog
    is unavailable or the backend refuses the path (network mounts often do —
    reconciliation scans remain the source of truth)."""
    try:
        from watchdog.events import FileSystemEvent, FileSystemEventHandler
        from watchdog.observers import Observer
    except ImportError:
        log.warning("watcher.watchdog_unavailable")
        return None

    class Handler(FileSystemEventHandler):
        def on_created(self, event: FileSystemEvent) -> None:
            if not event.is_directory:
                queue.offer(library_id, root, os.fsdecode(event.src_path))

        def on_modified(self, event: FileSystemEvent) -> None:
            if not event.is_directory:
                queue.offer(library_id, root, os.fsdecode(event.src_path))

        def on_deleted(self, event: FileSystemEvent) -> None:
            queue.depart(library_id, root, os.fsdecode(event.src_path), event.is_directory)

        def on_moved(self, event: FileSystemEvent) -> None:
            src = os.fsdecode(event.src_path)
            dest = os.fsdecode(event.dest_path)
            queue.depart(library_id, root, src, event.is_directory)
            if event.is_directory:
                # Off the observer thread: a large tree would otherwise stall
                # every other event behind the walk.
                threading.Thread(
                    target=queue.offer_tree, args=(library_id, root, dest), daemon=True
                ).start()
            else:
                queue.offer(library_id, root, dest)

    try:
        observer = Observer()
        observer.schedule(Handler(), str(root), recursive=True)
        observer.daemon = True
        observer.start()
        log.info("watcher.started", root=str(root))
        return observer
    except OSError:
        log.warning("watcher.start_failed", root=str(root))
        return None
