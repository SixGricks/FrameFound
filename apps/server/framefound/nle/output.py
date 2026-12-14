"""Where a built timeline is written, and the writing of it.

`build_selects` and `build_rough_cut` used to answer with the whole FCP7
XML: 30 to 115 KB a call through the connector, which Claude read, paid
for, and then wrote to the share by hand. The file is now written here, on
the server, and the answer is its path and a short summary.

Four rules, each from something that would otherwise go wrong:

- **Inside a library, nowhere else.** The caller may name a folder, but it
  is checked against the library roots (`scanner.paths.safe_join`), links
  resolved, so a path cannot lead out of them.
- **Never a folder name FrameFound keeps for itself.** The scanner skips a
  folder that holds an entry named like one of its storage markers
  (`storage.stores.STORE_MARKERS`), and flags every file under it missing.
  A folder of such a name, or any name starting with a dot, is refused
  when the path is read and again at the moment of writing.
- **Nothing is overwritten.** A file is created only if its name is free;
  a taken name gets ` (2)`, ` (3)`. The editor's own project files sit in
  the same folders.
- **No half file under the real name.** The name is reserved with an empty
  file, the timeline is written beside it under a temporary name, and only
  a whole file takes the name. A write that fails leaves no `.xml` behind.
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
import re
import secrets
import stat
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
from framefound.scanner.paths import (
    PathLoopError,
    PathValidationError,
    relative_folder,
    safe_join,
)
from framefound.storage.reachability import unreachable_reason
from framefound.storage.stores import STORE_MARKERS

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
# Names Windows keeps for devices, with or without an extension: a file or
# folder called one of these cannot be opened on a PC.
_DEVICE_NAME = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", re.IGNORECASE)
# A drive letter with its slash (or nothing after it), as a path starts.
_DRIVE = re.compile(r"[A-Za-z]:([\\/]|$)")


class OutputError(ValueError):
    """The place asked for cannot be used. The message says why and what to
    pass instead, and is safe to show the caller."""


class _NotMounted(OSError):
    """The library's folder cannot be seen right now."""


class _CutShort(OSError):
    """The writing of the file failed part-way. `left` names what this call
    made and could not take away again; it is empty when nothing is left."""

    left: tuple[str, ...] = ()


class _TooManyCopies(FileExistsError):
    """Every numbered copy of the name is taken."""


class _OwnName(OSError):
    """The folder has a name FrameFound keeps for its own storage."""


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
    note: str = ""  # what was changed in the folder names asked for, for the answer


class Written(BaseModel):
    """Where a timeline went."""

    path: str | None = Field(
        description="The file, on the FrameFound server; null when no file was written"
    )
    local_path: str | None = Field(
        default=None,
        description="The same file as the profile's computer opens it, when the profile "
        "covers that library",
    )
    fallback: bool = Field(
        default=False,
        description="True when the file is under FrameFound's own data folder and not in a library",
    )
    note: str = Field(
        default="",
        description="Anything to know about the write: a name that was taken, or why the "
        "file is somewhere else and what to do next",
    )
    library: str = Field(default="", description="The library the file is in or was meant for")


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
    """A drive letter with its slash, or a \\\\server share. A colon alone is
    not enough: 'v6: final' is a folder name, not a drive."""
    return bool(_DRIVE.match(path)) or path.startswith("\\\\")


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
    if _DEVICE_NAME.fullmatch(stem):
        raise OutputError(
            f"'{stem}.xml' is a name Windows keeps for a device, so a PC could not open "
            "the file; nothing was written. Pass another name, such as 'Rough Cut v5.xml'."
        )
    return f"{stem}.xml"


def _own_name(part: str) -> bool:
    """A folder name the scanner reads as FrameFound's own storage, or one
    that is hidden. Every marker starts with a dot today; both are tested
    so a marker that one day does not is still refused."""
    return part.startswith(".") or part in STORE_MARKERS


def _inside(root: Path, relative: str) -> Path:
    """`safe_join`, and a link that points at itself refused on every
    Python: 3.13 resolves such a path without complaint, and the fault
    would then show only when the folder is made."""
    joined = safe_join(root, relative)
    try:
        os.stat(joined)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PathLoopError("Path holds a link that points at itself") from exc
    return joined


def _folder(root: Path, relative: str) -> tuple[str, str]:
    """The folder a caller typed, as it will be made: (path, note).

    A name the scanner keeps for FrameFound's storage, a hidden name and a
    name with a line break or tab in it are refused. Parts that are on the
    share already are taken as spelled, whatever is in them. Parts that
    would be made are cleaned as a file name is (a PC cannot open a folder
    called `Dec 10: "selects"?`), and the note says what each was named.
    """
    parts = relative.split("/") if relative else []
    for part in parts:
        if not part.isprintable():
            raise OutputError(
                f"The folder name {part!r} holds a line break, a tab or another character "
                "no folder name can, so nothing was written. Pass output_path without it."
            )
        if _own_name(part):
            raise OutputError(
                f"{part!r} is a name FrameFound keeps for its own storage (the scanner skips "
                "a folder that holds one, and names starting with a dot are hidden), so "
                "nothing was written. Pass a folder whose name does not start with a dot, "
                "or leave output_path out for the library's output folder."
            )
    made: list[str] = []
    changed: list[str] = []
    current = root
    for part in parts:
        name = part
        if not os.path.lexists(current / part):
            name = _plain_name(part)
            if not name:
                raise OutputError(
                    f"The folder name {part!r} has nothing in it a share can keep, so "
                    "nothing was written. Pass a plain folder name."
                )
            if _DEVICE_NAME.fullmatch(name):
                raise OutputError(
                    f"{name!r} is a name Windows keeps for a device, so a PC could not "
                    "open the folder; nothing was written. Pass another folder name."
                )
            if name != part:
                changed.append(
                    f"The folder {part!r} is named {name!r}: a share cannot hold it as typed."
                )
        made.append(name)
        current = current / name
    cleaned = "/".join(made)
    _inside(root, cleaned)
    return cleaned, " ".join(changed)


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
    renamed = ""
    try:
        relative = relative_folder(relative, "output_path", allow_empty=True)
        if folder:
            # A folder the caller typed. The library's own output folder is
            # a stored setting and is not rewritten here; `_into_library`
            # checks it when the file is written.
            relative, renamed = await asyncio.to_thread(_folder, Path(library.root_path), relative)
        elif asked:
            await asyncio.to_thread(_inside, Path(library.root_path), relative)
    except OutputError:
        raise
    except PathLoopError as exc:
        raise OutputError(
            f"{asked!r} holds a link that points at itself, so nothing was written. Pass a "
            f"folder that is really inside {library.root_path}, or leave output_path out."
        ) from exc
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
        note=renamed,
    )


# --- writing -------------------------------------------------------------------


def _reserve(candidate: Path) -> bool:
    """Take the name with an empty file. False when the name is in use: the
    open fails on anything already there, a link included, so nothing that
    exists is ever opened for writing."""
    try:
        os.close(os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))
    except FileExistsError:
        return False
    return True


def _take_back(part: Path | None, reserved: Path) -> tuple[str, ...]:
    """Remove the two files a failed write made, and name any that would
    not go.

    This is the one place this module removes a file, and it is held to
    what this very call created a moment ago: the temporary file,
    whose random name it made with an exclusive create, and the reservation,
    removed only while it is still the empty file that was put there.
    Nothing that existed before the call is removed or replaced, here or
    anywhere.
    """
    left = []
    try:
        if part is not None:
            os.unlink(part)
    except FileNotFoundError:
        pass
    except OSError:
        left.append(str(part))
    try:
        found = os.lstat(reserved)
        if stat.S_ISREG(found.st_mode) and found.st_size == 0:
            os.unlink(reserved)
        else:
            left.append(str(reserved))
    except FileNotFoundError:
        pass
    except OSError:
        left.append(str(reserved))
    return tuple(left)


def _fill(reserved: Path, text: str | bytes) -> None:
    """Put `text` under the reserved name, whole or not at all.

    The text is written to a temporary name beside it and moved onto the
    reservation only when every byte is on the disk. A network share often
    reports a full disk or a quota when the file is closed, not when it is
    written, so the close is inside the same `try` as the write. No hard
    link is used: SMB shares refuse them.
    """
    part = reserved.with_name(f".{reserved.stem}.{secrets.token_hex(4)}.part")
    mine = False  # whether the temporary file is this call's to take away
    try:
        # A timeline is text; a sound file is bytes.
        mode: dict[str, Any] = (
            {"mode": "xb"}
            if isinstance(text, bytes)
            else {"mode": "x", "encoding": "utf-8", "newline": ""}
        )
        with open(part, **mode) as handle:
            mine = True
            handle.write(text)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError as exc:
                # A file system with no fsync says so with one of these; the
                # close below still reports a write that was lost.
                if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                    raise
        # Replaces only the empty file `_reserve` made for this call.
        os.replace(part, reserved)
    except OSError as exc:
        short = _CutShort(exc.errno, exc.strerror or str(exc), str(reserved))
        short.left = _take_back(part if mine else None, reserved)
        raise short from exc


def _create(folder: Path, name: str, text: str | bytes) -> Path:
    """Write `text` to a new file called `name` in `folder`, or to the first
    free ` (2)`, ` (3)` of it. Two builds of one title at the same moment
    cannot both get the name, and nothing already there is ever written
    over."""
    stem, suffix = name[:-4], name[-4:]
    for copy in range(1, MAX_COPIES + 1):
        candidate = folder / (name if copy == 1 else f"{stem} ({copy}){suffix}")
        if not _reserve(candidate):
            continue
        _fill(candidate, text)
        return candidate
    raise _TooManyCopies(errno.EEXIST, f"there are already {MAX_COPIES} files named like {name}")


def _into_library(
    root: Path, relative: str, name: str, text: str | bytes, known_assets: int
) -> Path:
    """Write the file into a folder of a library, making the folders that
    are missing below the root, and never the root."""
    reason = unreachable_reason(root, known_assets)
    if reason is not None:
        raise _NotMounted(reason[0].lower() + reason[1:].rstrip("."))
    # Checked again at the moment of writing: a link can appear after the
    # path was accepted. `_inside`, so a link that points at itself is
    # named as that on Python 3.13 too, which resolves it without complaint.
    folder = _inside(root, relative)
    current = root.resolve()
    # The default folder is a stored library setting, and a link can lead
    # to a folder of another name: both spellings are checked, here, so no
    # folder the scanner would take for FrameFound's storage is ever made.
    for part in (*relative.split("/"), *folder.relative_to(current).parts):
        if _own_name(part):
            raise _OwnName(
                errno.EPERM,
                f"{part} is a name FrameFound keeps for its own storage, and the scanner "
                "would skip every file beside it",
            )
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


def _into_data_dir(folder: Path, name: str, text: str | bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return _create(folder, name, text)


def _why(exc: Exception) -> str:
    """Why a write failed, as a clause for the answer."""
    if isinstance(exc, _NotMounted):
        return str(exc)
    if isinstance(exc, _OwnName | _TooManyCopies):
        return exc.strerror or str(exc)
    if isinstance(exc, PathLoopError) or getattr(exc, "errno", None) == errno.ELOOP:
        return "a link in that path points at itself"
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
        if exc.errno == errno.ENAMETOOLONG:
            return "a name in that path is too long for the disk"
        return exc.strerror or str(exc) or type(exc).__name__
    return str(exc) or type(exc).__name__


def _cause(exc: Exception) -> Exception:
    """The error the disk gave, for a write that stopped part-way: it says
    what kind of failure it was (no permission, no such folder)."""
    inner = exc.__cause__
    return inner if isinstance(exc, _CutShort) and isinstance(inner, Exception) else exc


def _reason(exc: Exception) -> str:
    """`_why`, and for a write that stopped part-way, what became of the
    file: nobody must take a half file for the timeline."""
    why = _why(_cause(exc))
    if isinstance(exc, _CutShort):
        if exc.left:
            why += f", and an unfinished file could not be removed: {', '.join(exc.left)}"
        else:
            why += " (the unfinished file was removed)"
    return why


def _next(exc: Exception) -> str:
    """What to do about a write that failed, chosen by what went wrong."""
    exc = _cause(exc)
    code = getattr(exc, "errno", None)
    if isinstance(exc, _NotMounted):
        return "mount the share"
    if isinstance(exc, _OwnName):
        return (
            "change the library's output folder on the Libraries page to a name that does "
            "not start with a dot, or pass output_path"
        )
    if isinstance(exc, _TooManyCopies):
        return "pass output_path with another file name"
    if isinstance(exc, PathLoopError) or code == errno.ELOOP:
        return "remove or repair that link on the share, or pass another output_path"
    if isinstance(exc, PathValidationError):
        return "pass an output_path that is really inside the library"
    if code in (errno.ENOSPC, errno.EDQUOT):
        return "free some space on that share, or pass an output_path in another library"
    if code == errno.ENAMETOOLONG:
        return "pass output_path with a shorter folder name"
    if isinstance(exc, FileNotFoundError):
        return "mount the share"
    return "make that folder writable by FrameFound, or pass another output_path"


def _joined(*parts: str) -> str:
    return "/".join([parts[0].rstrip("/"), *(p for p in parts[1:] if p)])


def _data_folder(library: str) -> Path:
    return get_settings().data_dir / FALLBACK_FOLDER / (_plain_name(library) or "library")


def _name(asked: str) -> str:
    try:
        return file_name(asked)
    except OutputError:
        return "timeline.xml"


async def _record(
    db: AsyncSession,
    *,
    tool: str,
    title: str,
    library: str,
    path: str,
    size: int,
    fallback: bool,
    actor: uuid.UUID | None,
    by: str,
    detail: Mapping[str, Any] | None,
) -> None:
    """A file that was written goes in the log and the audit log, with who
    asked for it."""
    log.info("timeline.written", tool=tool, path=path, bytes=size, fallback=fallback, by=by)
    db.add(
        AuditLog(
            event="timeline.written",
            actor_user_id=actor,
            detail={
                "tool": tool,
                "title": title,
                "library": library,
                "path": path,
                "bytes": size,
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


def _taken(asked: str, made: str) -> str:
    return (
        ""
        if made == asked
        else f"{asked} was already there and was left as it is; this one is {made}."
    )


async def keep(
    db: AsyncSession,
    text: str,
    *,
    library: str,
    filename: str,
    tool: str,
    title: str,
    actor: uuid.UUID | None = None,
    by: str = "",
    detail: Mapping[str, Any] | None = None,
) -> Written:
    """Write a built timeline under FrameFound's own data folder
    (`<data folder>/outputs/<library>`) and nowhere else: for a caller that
    may not write into a library. No library's folder is read or touched.

    Never raises over the disk: when the file cannot be written, `path` is
    None and the caller still has the text to hand back.
    """
    name = _name(filename)
    kept = _data_folder(library)
    try:
        made = await asyncio.to_thread(_into_data_dir, kept, name, text)
    except OSError as exc:
        log.warning("timeline.not_written", tool=tool, meant=str(kept), why=_why(exc), by=by)
        return Written(
            path=None,
            library=library,
            note=f"Could not write to FrameFound's own folder {kept} ({_reason(exc)}), so no "
            "file was written.",
        )
    await _record(
        db,
        tool=tool,
        title=title,
        library=library,
        path=str(made),
        size=len(text.encode()),
        fallback=True,
        actor=actor,
        by=by,
        detail=detail,
    )
    return Written(path=str(made), fallback=True, note=_taken(name, made.name), library=library)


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
    is away, the mount is read-only, the disk is full) sends the file to
    `<data folder>/outputs/<library>` instead, and the note says why and
    what to do; if that fails too, `path` is None and the caller still has
    the text to hand back. A file that was written is recorded in the audit
    log, in the session given (which this commits), with who asked.
    """
    name = _name(where.filename or filename)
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
        note = " ".join(said for said in (where.note, _taken(name, made.name)) if said)
        if where.mapped_prefix:
            from framefound.api.v1.panel import _translate

            root = where.root.rstrip("/")
            local_path = _translate(
                _joined(root, where.relative, made.name), root, where.mapped_prefix
            )
    except (OSError, PathValidationError) as exc:
        why = _reason(exc)
        kept = _data_folder(where.library)
        try:
            made = await asyncio.to_thread(_into_data_dir, kept, name, text)
        except OSError as second:
            note = (
                f"Could not write to {meant} ({why}) or to FrameFound's own folder {kept} "
                f"({_reason(second)}), so no file was written."
            )
            log.warning("timeline.not_written", tool=tool, meant=meant, why=why, by=by)
            return Written(path=None, note=note, library=where.library)
        path, fallback = str(made), True
        note = (
            f"Could not write to {meant}: {why}. The timeline is kept on the FrameFound "
            f"server instead, at {path}. Next: {_next(exc)}, then build it again; or call "
            "again with return_xml=true to get the XML itself."
        )

    await _record(
        db,
        tool=tool,
        title=title,
        library=where.library,
        path=path,
        size=len(text.encode()),
        fallback=fallback,
        actor=actor,
        by=by,
        detail=detail,
    )
    return Written(
        path=path, local_path=local_path, fallback=fallback, note=note, library=where.library
    )


# --- sound the Speaker made ------------------------------------------------------

# Below a library's output folder, so narration is not mixed in with timelines.
NARRATION_FOLDER = "Narration"


def audio_name(title: str) -> str:
    """`title` as a file a share can hold, ending `.wav`."""
    stem = title.strip()
    if stem.lower().endswith(".wav"):
        stem = stem[:-4]
    stem = _plain_name(stem)
    if not stem or _DEVICE_NAME.fullmatch(stem):
        stem = "Narration"
    return f"{stem}.wav"


async def write_audio(
    db: AsyncSession,
    library_id: uuid.UUID,
    data: bytes,
    *,
    title: str,
    actor: uuid.UUID | None = None,
    by: str = "",
    detail: Mapping[str, Any] | None = None,
) -> Written:
    """Write a WAV the Speaker made into `Narration` under a library's output
    folder, as a new file, by the same rules as a timeline: nothing is
    written over, no half file takes the name, and a folder that cannot be
    written sends the file to FrameFound's own data folder with a note.

    Raises `OutputError` when the library does not exist. Never raises over
    the disk: `path` is None when no file could be written anywhere.
    """
    where = await destination(db, None, library_id=library_id)
    relative = _joined(where.relative, NARRATION_FOLDER) if where.relative else NARRATION_FOLDER
    name = audio_name(title)
    known = (
        await db.execute(
            select(func.count()).select_from(Asset).where(Asset.library_id == where.library_id)
        )
    ).scalar_one()
    meant = _joined(where.root, relative)
    fallback = False
    try:
        made = await asyncio.to_thread(
            _into_library, Path(where.root), relative, name, data, int(known)
        )
        path = _joined(where.root, relative, made.name)
        note = _taken(name, made.name)
    except (OSError, PathValidationError) as exc:
        why = _reason(exc)
        kept = _data_folder(where.library)
        try:
            made = await asyncio.to_thread(_into_data_dir, kept, name, data)
        except OSError as second:
            log.warning("speech.not_written", meant=meant, why=why, by=by)
            return Written(
                path=None,
                library=where.library,
                note=f"Could not write to {meant} ({why}) or to FrameFound's own folder "
                f"{kept} ({_reason(second)}), so no file was written.",
            )
        path, fallback = str(made), True
        note = (
            f"Could not write to {meant}: {why}. The file is kept on the FrameFound server "
            f"instead, at {path}. Next: check that {meant} is there and that FrameFound "
            "may write to it, then read the script again."
        )
    log.info("speech.written", path=path, bytes=len(data), fallback=fallback, by=by)
    db.add(
        AuditLog(
            event="speech.written",
            actor_user_id=actor,
            detail={
                "title": title,
                "library": where.library,
                "path": path,
                "bytes": len(data),
                "fallback": fallback,
                "synthetic": True,
                **(detail or {}),
            },
        )
    )
    return Written(path=path, fallback=fallback, note=note, library=where.library)
