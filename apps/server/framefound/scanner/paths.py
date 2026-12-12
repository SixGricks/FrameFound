"""Path validation against the media-root allowlist.

Threat model: path traversal / arbitrary file read. Every library root must
resolve inside the configured media root; every relative path must resolve
inside its library root. Symlinks are resolved before checking, so a link
pointing outside the allowlist is rejected.
"""

from pathlib import Path


class PathValidationError(ValueError):
    """Raised when a path escapes the allowlist. Message is safe to display."""


class PathLoopError(PathValidationError):
    """A link in the path points back at itself, so the path leads nowhere.
    A kind of `PathValidationError`, so every caller that refuses an escape
    refuses this too."""


def validate_library_root(candidate: str, media_root: Path) -> Path:
    path = Path(candidate)
    if not path.is_absolute():
        raise PathValidationError("Library path must be absolute")
    try:
        resolved = path.resolve(strict=True)
        allowed = media_root.resolve(strict=True)
    except OSError as exc:
        raise PathValidationError("Library path does not exist or is not accessible") from exc
    if not resolved.is_dir():
        raise PathValidationError("Library path must be a folder")
    if resolved != allowed and allowed not in resolved.parents:
        raise PathValidationError("Library path must be inside the configured media root")
    return resolved


def safe_join(root: Path, relative: str) -> Path:
    """Join a stored relative path to its library root, refusing escapes."""
    try:
        joined = (root / relative).resolve()
        resolved_root = root.resolve()
    except RuntimeError as exc:
        # Python 3.12 and older raise this for a link that points at itself
        # (3.13 returns the path unresolved). It is an unusable path, not a
        # fault in the caller, so it is refused like any other.
        raise PathLoopError("Path holds a link that points at itself") from exc
    if joined != resolved_root and resolved_root not in joined.parents:
        raise PathValidationError("Path escapes the library root")
    return joined


def relative_folder(value: str, what: str = "A folder", allow_empty: bool = False) -> str:
    """`value` as a folder path relative to a library's root: forward
    slashes, no leading or trailing slash, and no way out of the root.

    Raises ValueError saying what is wrong (`what` names the setting, for
    the message). A library setting holds this, and `safe_join` still checks
    the joined path when it is used: this is the readable refusal at the
    time of saving, not the guard.
    """
    cleaned = value.strip().replace("\\", "/").strip("/")
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError(f"{what} needs a name, relative to the library's root")
    parts = cleaned.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{what} must be a plain path inside the library, without '..'")
    if any("\x00" in part for part in parts):
        raise ValueError(f"{what} holds a character no folder name can")
    return "/".join(parts)
