"""New footage first.

On Dec 10 the day's interviews waited behind 142 other files and whatever
the library still had queued. A file copied into a hot folder (`To Sort`
unless the library says otherwise) or lying in a folder named `Interview`
is what somebody is about to edit, so its proxy, frames and transcript are
made ahead of ordinary work.

This only orders the queues. It starts nothing sooner than a free worker,
runs nothing extra, and stops no job that is already running.
"""

from collections.abc import Iterable

# Folder names that mean "people talking, wanted soon", whatever their
# capitals: GELCO keeps `<course>/<year>/Interview/`.
FIRST_FOLDER_NAMES = frozenset({"interview", "interviews"})


def is_first(relative_path: str, hot_folders: object) -> bool:
    """Whether a file's stages go ahead of ordinary work: it is in one of the
    library's hot folders, or in a folder named Interview at any depth."""
    folders = [part for part in relative_path.replace("\\", "/").split("/")[:-1] if part]
    if any(part.casefold() in FIRST_FOLDER_NAMES for part in folders):
        return True
    where = "/".join(folders) + "/"
    return any(where.startswith(hot + "/") for hot in _names(hot_folders))


def _names(setting: object) -> Iterable[str]:
    if not isinstance(setting, list):
        return []
    return [name.strip("/ ") for name in setting if isinstance(name, str) and name.strip("/ ")]
