"""Where a built timeline is written, and the writing of it.

`build_selects` and `build_rough_cut` used to answer with the whole FCP7
XML: 30 to 115 KB a call through the connector, which Claude read, paid
for, and then wrote to the share by hand. The file is now written here, on
the server, and the answer is its path and a short summary.

Four rules, each from something that would otherwise go wrong:

- **Inside a library, nowhere else.** The caller may name a folder, but it
  is checked against the library roots (`scanner.paths.safe_join`), links
  resolved, so a path cannot lead out of them.
- **Nothing is overwritten.** A file is created only if its name is free;
  a taken name gets ` (2)`, ` (3)`. The editor's own project files sit in
  the same folders.
- **The library's own folder is never created.** When a share is not
  mounted its folder is missing, or there and empty. Creating it, or
  writing into the empty one, would put the file on the server's own disk,
  where the share hides it the moment it is mounted again.
- **A cut is not lost because a folder was not writable.** It is kept under
  FrameFound's data folder instead and the answer says so, with what to do.

The caller's path can be one of three kinds, tried in this order: a path on
their own computer, under a folder a path profile maps (it is turned back
into the server's path, the reverse of what the profiles do for clips); a
path on the server inside a library's root; or a path relative to the root
of the library the cut's first clip is in.

Nothing here imports `framefound.mcp`: the writer is for any caller that
builds a timeline.
"""

import asyncio
import errno
import os
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Library, PathMapping
from framefound.scanner.paths import PathValidationError, relative_folder, safe_join
from framefound.storage.reachability import unreachable_reason

log = structlog.get_logger()

# Where a library's timelines go when it names no output folder of its own.
DEFAULT_FOLDER = "_framefound"
# Under the data folder, for a timeline that could not be written to its share.
FALLBACK_FOLDER = "outputs"
# How many files of one name are numbered before giving up: `name (500).xml`.
MAX_COPIES = 500
# A file name's longest stem, in bytes as the disk stores it. Most file
# systems stop at 255 for the whole name; this leaves room for ` (500).xml`.
MAX_STEM_BYTES = 200
# Characters a Windows or SMB share cannot hold in a name.
_NOT_IN_NAMES = '\\/:*?"<>|'


class OutputError(ValueError):
    """The place asked for cannot be used. The message says why and what to
    pass instead, and is safe to show the caller."""


class _NotMounted(OSError):
    """The library's folder cannot be seen right now."""


class _CutShort(OSError):
    """The file was created and the writing of it then failed, so what is
    there is not the whole timeline."""


@dataclass(frozen=True)
class Destination:
    """A folder inside one library, and optionally a file name in it.

    Plain values, not database rows: it is worked out before a cut is
    recorded and used after, and a row read before that commit cannot be
    read again afterwards without going back to the database.
    """

    library_id: uuid.UUID
    library: str
    root: str  # the library's root, as the catalogue spells it
    relative: str  # the folder below the root; "" is the root itself
    filename: str | None = None  # a name the caller asked for; None: the builder's
    mapped_prefix: str | None = None  # where the named profile's computer sees the root


class Written(BaseModel):
    """Where a timeline went."""

    path: str | None = Field(
        description="The file, on the FrameFound server; null when it could not be written at all"
    )
    local_path: str | None = Field(
        default=None,
        description="The same file as the profile's computer opens it, when the profile "
        "covers that library",
    )
    fallback: bool = Field(
        default=False,
        description="True when it could not be written where it was meant to go and was "
        "kept under FrameFound's own data folder instead",
    )
    note: str = Field(
        default="",
        description="Anything to know about the write: a name that was taken, or why the "
        "file is somewhere else and what to do next",
    )


@dataclass(frozen=True)
class Timeline:
    """What an answer says about the document without sending it."""

    frames: int  # the sequence's length, in frames of its own rate
    timebase: int
    ntsc: bool
    first_file: str | None  # the first clip's file URL, as written

    @property
    def fps(self) -> float:
        return self.timebase * 1000 / 1001 if self.ntsc else float(self.timebase)

    @property
    def seconds(self) -> float:
        return self.frames / self.fps

    @property
    def rate(self) -> str:
        """The rate as an editor says it: 29.97, 23.976, 25."""
        return f"{self.fps:.3f}".rstrip("0").rstrip(".")


def read_timeline(xml: str) -> Timeline | None:
    """The length and rate of the sequence in a document one of the builders
    just wrote, and its first file. None for anything else: the answer then
    leaves the frame count out rather than fail over a summary line."""
    try:
        root = ET.fromstring(xml)  # noqa: S314 - the document this server just built
        sequence = root.find(".//sequence")
        if sequence is None:
            return None
        timebase = int(sequence.findtext("rate/timebase") or 0)
        if timebase <= 0:
            return None
        first = root.find(".//pathurl")
        return Timeline(
            frames=int(sequence.findtext("duration") or 0),
            timebase=timebase,
            ntsc=sequence.findtext("rate/ntsc") == "TRUE",
            first_file=first.text if first is not None else None,
        )
    except (ET.ParseError, ValueError):
        return None


# --- reading what the caller asked for -------------------------------------------


def _windows(path: str) -> bool:
    """A drive letter or a \\\\server share: how `panel._translate` tells."""
    return ":" in path[:3] or path.startswith("\\\\")


def _absolute(path: str) -> bool:
    return path.startswith("/") or _windows(path)


def below(path: str, prefix: str) -> str | None:
    """What of `path` lies below the folder `prefix`, with forward slashes
    ("" when they are the same folder); None when `path` is somewhere else.

    A Windows prefix is compared the way Windows compares: either slash,
    any case. `Y:\\Intel` holds `y:/intel/Projects`; `/Volumes/GELCO` does
    not hold `/Volumes/GELCO 2`.
    """
    windows = _windows(prefix)
    if windows:
        path, prefix = path.replace("\\", "/"), prefix.replace("\\", "/")
    base = prefix.rstrip("/")
    if not base:
        return None
    head, rest = path[: len(base)], path[len(base) :]
    same = head.lower() == base.lower() if windows else head == base
    if not same or (rest and not rest.startswith("/")):
        return None
    return rest.strip("/")


def _longest(path: str, folders: Sequence[tuple[str, uuid.UUID]]) -> tuple[uuid.UUID, str] | None:
    """The library whose folder holds `path`, and what is below it. Of two
    folders one inside the other, the inner one: it is the more exact."""
    for prefix, library_id in sorted(folders, key=lambda f: len(f[0]), reverse=True):
        rest = below(path, prefix)
        if rest is not None:
            return library_id, rest
    return None


def _plain_name(text: str) -> str:
    """`text` as a name a share can hold, or "" when nothing of it can be
    kept. What cannot be in a name becomes a dash; a name too long for a
    directory entry is shortened."""
    stem = "".join("-" if ch in _NOT_IN_NAMES else ch for ch in text if ch.isprintable())
    # Windows drops a trailing dot or space; a leading dot hides the file.
    stem = stem.strip(" .")
    while len(stem.encode()) > MAX_STEM_BYTES:
        stem = stem[:-1].rstrip(" .")
    return stem


def file_name(name: str) -> str:
    """`name` as a file a share can hold, ending `.xml`.

    The builders make their names from a title, which can be any length; a
    caller's own name can hold anything. A name the disk refuses would lose
    the cut, so it is made safe here rather than tried.
    """
    stem = name.strip()
    if stem.lower().endswith(".xml"):
        stem = stem[:-4]
    stem = _plain_name(stem)
    if not stem:
        raise OutputError("The file needs a name before .xml, such as 'Rough Cut v5.xml'.")
    return f"{stem}.xml"


def _split(asked: str) -> tuple[str, str | None]:
    """(folder, file name) of what was asked for. A last part ending `.xml`
    is the file's name; anything else is all folder."""
    cut = max(asked.rfind("/"), asked.rfind("\\"))
    last = asked[cut + 1 :]
    if last.lower().endswith(".xml"):
        return asked[: cut + 1], last
    return asked, None


def _nowhere(
    asked: str, libraries: Sequence[Library], profile: str, mapped: Mapping[uuid.UUID, str]
) -> str:
    """The refusal for a path that is in no library: the reason, then what
    would have worked, with the real folders named."""
    places = []
    for library in libraries[:6]:
        place = f"{library.name} is {library.root_path}"
        if library.id in mapped:
            place += f" ({mapped[library.id]} on {profile})"
        places.append(place)
    return (
        f"{asked!r} is not inside a library, so nothing was written. Pass output_path as a "
        "folder, or a name ending .xml, inside one: "
        + ("; ".join(places) or "there are no libraries yet")
        + ". A path relative to the library's root works too ('Projects/Dec 10'). Leave "
        "output_path out to use the library's output folder."
    )


async def destination(
    db: AsyncSession,
    output_path: str | None,
    *,
    library_id: uuid.UUID | None,
    profile: str | None = None,
) -> Destination:
    """Where to write: `output_path` read as one of its three kinds, or with
    none given, the output folder of the library `library_id` (the one the
    cut's first clip is in).

    Raises `OutputError` for a path that is in no library or that leads out
    of one. That is checked here, before anything is built or recorded, so
    a refused call leaves nothing behind.
    """
    libraries = list((await db.execute(select(Library).order_by(Library.name))).scalars().all())
    by_id = {library.id: library for library in libraries}
    mappings = (await db.execute(select(PathMapping))).scalars().all()
    named = (profile or "").strip()
    mapped = {m.library_id: m.mapped_prefix for m in mappings if named and m.profile_name == named}
    home = by_id.get(library_id) if library_id is not None else None

    asked = (output_path or "").strip()
    folder, name = _split(asked)
    filename = file_name(name) if name is not None else None
    found: tuple[uuid.UUID, str] | None = None
    if folder:
        # On the caller's computer, where they named it; then on the server.
        found = _longest(folder, [(prefix, lid) for lid, prefix in mapped.items()])
        found = found or _longest(folder, [(lib.root_path, lib.id) for lib in libraries])
        if found is None and not named:
            # No computer was named, so any profile's folder will do, as long
            # as they do not disagree about which library it is.
            under = [
                (m, rest) for m in mappings if (rest := below(folder, m.mapped_prefix)) is not None
            ]
            hits = {(m.library_id, rest) for m, rest in under}
            if len(hits) > 1:
                names = sorted({m.profile_name for m, _ in under})
                raise OutputError(
                    f"{asked!r} is under the folders of more than one computer "
                    f"({', '.join(names)}), and they lead to different places. Pass `profile` "
                    "to say which computer the path is on."
                )
            found = next(iter(hits), None)
        if found is None and _absolute(folder):
            raise OutputError(_nowhere(asked, libraries, named, mapped))

    if found is not None:
        library, relative = by_id[found[0]], found[1]
    else:
        # Relative to the first clip's library; a bare name, or nothing at
        # all, goes to that library's output folder.
        if home is None:
            raise OutputError(
                "There is no library to write into: the cut's first clip is not in the "
                "catalogue. Pass output_path as a folder inside a library."
            )
        library, relative = home, folder or home.output_folder or DEFAULT_FOLDER
    try:
        relative = relative_folder(relative, "output_path", allow_empty=True)
        if asked:
            await asyncio.to_thread(safe_join, Path(library.root_path), relative)
    except PathValidationError as exc:
        raise OutputError(
            f"{asked!r} leads outside the library {library.name} (a link in that path "
            "points elsewhere), so nothing was written. Pass a folder that is really inside "
            f"{library.root_path}."
        ) from exc
    except ValueError as exc:
        raise OutputError(
            f"{exc}; nothing was written. Pass a folder inside {library.name} "
            f"({library.root_path}), or leave output_path out for its output folder."
        ) from exc
    return Destination(
        library_id=library.id,
        library=library.name,
        root=library.root_path,
        relative=relative,
        filename=filename,
        mapped_prefix=mapped.get(library.id),
    )


# --- writing -------------------------------------------------------------------


def _create(folder: Path, name: str, text: str) -> Path:
    """Write `text` to a new file called `name` in `folder`, or to the first
    free ` (2)`, ` (3)` of it. The file is opened so that an existing one
    makes the open fail: two builds of one title at the same moment cannot
    both get the name, and nothing already there is ever written over."""
    stem = name[:-4]
    for copy in range(1, MAX_COPIES + 1):
        candidate = folder / (name if copy == 1 else f"{stem} ({copy}).xml")
        try:
            with open(candidate, "x", encoding="utf-8", newline="") as handle:
                try:
                    handle.write(text)
                    handle.flush()
                except OSError as exc:
                    raise _CutShort(exc.errno, exc.strerror, str(candidate)) from exc
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError(errno.EEXIST, f"there are already {MAX_COPIES} files named like {name}")


def _into_library(root: Path, relative: str, name: str, text: str, known_assets: int) -> Path:
    """Write the file into a folder of a library, making the folders that
    are missing below the root, and never the root."""
    reason = unreachable_reason(root, known_assets)
    if reason is not None:
        raise _NotMounted(reason[0].lower() + reason[1:].rstrip("."))
    # Checked again at the moment of writing: a link can appear after the
    # path was accepted.
    folder = safe_join(root, relative)
    current = root.resolve()
    for part in folder.relative_to(current).parts:
        current = current / part
        try:
            # One level at a time, so a root that has just gone (the share
            # dropped) fails here instead of being made on the local disk.
            os.mkdir(current)
        except FileExistsError:
            if not current.is_dir():
                raise NotADirectoryError(errno.ENOTDIR, "not a folder", str(current)) from None
    return _create(folder, name, text)


def _into_data_dir(folder: Path, name: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return _create(folder, name, text)


def _why(exc: Exception) -> str:
    """Why a write failed, as a clause for the answer."""
    if isinstance(exc, _NotMounted):
        return str(exc)
    if isinstance(exc, PathValidationError):
        return "a link in that path leads outside the library"
    if isinstance(exc, PermissionError):
        return "FrameFound is not allowed to write there"
    if isinstance(exc, FileNotFoundError):
        return "the folder is not there (is the share mounted?)"
    if isinstance(exc, NotADirectoryError):
        return "part of that path is a file, not a folder"
    if isinstance(exc, OSError):
        if exc.errno == errno.EROFS:
            return "it is mounted read-only"
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            return "the disk is full"
        return exc.strerror or str(exc) or type(exc).__name__
    return str(exc) or type(exc).__name__


def _joined(*parts: str) -> str:
    return "/".join([parts[0].rstrip("/"), *(p for p in parts[1:] if p)])


async def write(
    db: AsyncSession,
    where: Destination,
    text: str,
    *,
    filename: str,
    tool: str,
    title: str,
    actor: uuid.UUID | None = None,
    by: str = "",
    detail: Mapping[str, Any] | None = None,
) -> Written:
    """Write a built timeline to `where` as a new file, and say where it went.

    Never raises over the disk. A folder that cannot be written (the share
    is away, the mount is read-only) sends the file to
    `<data folder>/outputs/<library>` instead, and the note says why and
    what to do; if that fails too, `path` is None and the caller still has
    the text to hand back. A file that was written is recorded in the audit
    log, in the session given (which this commits), with who asked.
    """
    try:
        name = file_name(where.filename or filename)
    except OutputError:
        name = "timeline.xml"
    known = (
        await db.execute(
            select(func.count()).select_from(Asset).where(Asset.library_id == where.library_id)
        )
    ).scalar_one()
    meant = _joined(where.root, where.relative)
    path: str | None = None
    local_path: str | None = None
    fallback = False
    try:
        made = await asyncio.to_thread(
            _into_library, Path(where.root), where.relative, name, text, int(known)
        )
        path = _joined(where.root, where.relative, made.name)
        note = (
            ""
            if made.name == name
            else f"{name} was already there and was left as it is; this one is {made.name}."
        )
        if where.mapped_prefix:
            from framefound.api.v1.panel import _translate

            root = where.root.rstrip("/")
            local_path = _translate(
                _joined(root, where.relative, made.name), root, where.mapped_prefix
            )
    except (OSError, PathValidationError) as exc:
        why = _why(exc)
        if isinstance(exc, _CutShort):
            # Nothing is deleted, this included; it is named so that nobody
            # takes it for the timeline.
            why += f", and an incomplete file was left at {exc.filename}"
        fix = (
            "mount the share"
            if isinstance(exc, _NotMounted | FileNotFoundError)
            else "make that folder writable by FrameFound, or pass another output_path"
        )
        kept = get_settings().data_dir / FALLBACK_FOLDER / (_plain_name(where.library) or "library")
        try:
            made = await asyncio.to_thread(_into_data_dir, kept, name, text)
            path, fallback = str(made), True
            note = (
                f"Could not write to {meant}: {why}. The timeline is kept on the FrameFound "
                f"server instead, at {path}. Next: {fix}, then build it again; or call again "
                "with return_xml=true to get the XML itself."
            )
        except OSError as second:
            note = (
                f"Could not write to {meant} ({why}) or to FrameFound's own folder {kept} "
                f"({_why(second)}), so no file was written."
            )
            log.warning("timeline.not_written", tool=tool, meant=meant, why=why, by=by)
            return Written(path=None, note=note)

    log.info(
        "timeline.written", tool=tool, path=path, bytes=len(text.encode()), fallback=fallback, by=by
    )
    db.add(
        AuditLog(
            event="timeline.written",
            actor_user_id=actor,
            detail={
                "tool": tool,
                "title": title,
                "library": where.library,
                "path": path,
                "bytes": len(text.encode()),
                "fallback": fallback,
                **(detail or {}),
            },
        )
    )
    try:
        await db.commit()
    except Exception:
        # The file is written and the answer must say so; the missing row is
        # in the log line above.
        await db.rollback()
        log.warning("timeline.audit_failed", path=path, exc_info=True)
    return Written(path=path, local_path=local_path, fallback=fallback, note=note)
