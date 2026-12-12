"""Names to start a library's glossary with, found rather than typed.

Three sources: a list kept here for a named library, the folders a library
keeps one job or place in, and the lower-third graphics an editor already
made (`Graphics/LT_Brian_Ley.png` is a name somebody spelled carefully).
Everything here is a suggestion; nothing is saved by this module.
"""

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from framefound.media.glossary import MAX_TERM, Entry

# Kept lists, by a word in the library's name (lower case). The heard-as
# spellings are the ones seen in the December transcripts or the obvious
# way the name sounds; the report shows what each would change before
# anything is.
KEPT: dict[str, tuple[Entry, ...]] = {
    "gelco": (
        Entry(
            "George E. Ley Company",
            (
                "George Eli Company",
                "George E. Lee Company",
                "George E. Lay Company",
                "George Ely Company",
                "George Elie Company",
            ),
        ),
        Entry("George E. Ley Co.", ("George Eli Co.", "George E. Lee Co.")),
        Entry("GELCO", ("Gelko", "Jelco", "Gellco", "Gel Co")),
        Entry("Brian Ley", ("Brian Lee", "Brian Lay", "Bryan Ley", "Bryan Lee")),
        Entry("Corey", ("Cory", "Kory", "Korey")),
        Entry("Antonio"),
        Entry("Junior"),
        Entry("Rafa", ("Raffa", "Rapha")),
        Entry("Jeff Emmel", ("Jeff Emil", "Jeff Emmal", "Jeff Emel")),
        Entry("Chris Gibbons", ("Chris Gibbins", "Kris Gibbons")),
        Entry("Jim Lanza", ("Jim Lonza", "Jim Lansa")),
        Entry("John Chassard", ("John Chassar", "John Shassard", "John Chasard")),
        Entry("Andrew Mallick", ("Andrew Malik", "Andrew Mallik", "Andrew Malick")),
        Entry("Mallick", ("Malik", "Mallik", "Malick")),
        Entry("David Gallagher", ("David Gallaher", "David Galagher")),
        Entry("Tom Campbell", ("Tom Cambell", "Tom Camble")),
        Entry("Joel Brown"),
    ),
}

_LOWER_THIRD = re.compile(r"^LT[_\- ]+(.+)$", re.IGNORECASE)
_DATE = re.compile(r"^\d{2,4}([-_. ]\d{1,2}){1,2}[-_. ]*|[-_. ]*\d{2,4}([-_. ]\d{1,2}){1,2}$")


def kept(library_name: str) -> list[Entry]:
    lowered = library_name.casefold()
    return [entry for key, entries in KEPT.items() if key in lowered for entry in entries]


def _words(stem: str) -> str:
    return " ".join(stem.replace("_", " ").replace("-", " ").split())


def lower_third_names(paths: Iterable[str]) -> list[str]:
    """Names on lower-third graphics: `…/Graphics/LT_Brian_Ley.png` is
    "Brian Ley". Paths are relative, with forward slashes."""
    found: dict[str, str] = {}
    for raw in paths:
        path = PurePosixPath(raw)
        if path.parent.name.casefold() != "graphics" or path.suffix.casefold() != ".png":
            continue
        match = _LOWER_THIRD.match(path.stem)
        if match is None:
            continue
        name = _words(match.group(1))
        if 1 < len(name) <= MAX_TERM and not name.isdigit():
            found.setdefault(name.casefold(), name)
    return sorted(found.values())


def folder_names(paths: Iterable[str], under: str) -> list[str]:
    """The folders directly inside `under` (relative to the library's root;
    "" for the root itself), as names: a leading or trailing date is taken
    off, and a folder that is only a date or a number is skipped."""
    base = PurePosixPath(under.strip("/")).parts if under.strip("/") else ()
    found: dict[str, str] = {}
    for raw in paths:
        parts = PurePosixPath(raw).parts
        # The folder, then at least a file inside it.
        if len(parts) < len(base) + 2 or parts[: len(base)] != base:
            continue
        name = _words(_DATE.sub("", parts[len(base)])).strip()
        if len(name) < 3 or len(name) > MAX_TERM or name.replace(" ", "").isdigit():
            continue
        if name.startswith((".", "_")):
            continue
        found.setdefault(name.casefold(), name)
    return sorted(found.values())


def merged(existing: list[Entry], more: Iterable[Entry]) -> tuple[list[Entry], list[Entry]]:
    """`existing` with the entries of `more` it does not already have, and
    those additions on their own. A term already there keeps its own
    heard-as spellings: somebody may have taken one out on purpose."""
    have = {entry.term.casefold() for entry in existing}
    spoken = {v.casefold() for entry in existing for v in entry.heard_as}
    added: list[Entry] = []
    for entry in more:
        key = entry.term.casefold()
        if key in have or key in spoken:
            continue
        variants = tuple(
            v for v in entry.heard_as if v.casefold() not in have and v.casefold() not in spoken
        )
        have.add(key)
        spoken.update(v.casefold() for v in variants)
        added.append(Entry(entry.term, variants))
    return [*existing, *added], added
