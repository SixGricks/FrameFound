"""A library's glossary: the names its people actually say.

Speech recognition spells a name it has never seen the way it sounds —
"George Eli Company", "Malik", "Cory". A glossary entry is the right
spelling and, optionally, the wrong ones it has been heard as. It is used
twice: the terms are given to the recogniser as hints before it listens, and
the known mis-hearings are put right in what it wrote afterwards.

Stored on the library as a list of `{"term": ..., "heard_as": [...]}`. The
web page edits it as lines of `Term = heard as, heard as`.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

MAX_ENTRIES = 300
MAX_TERM = 80
MAX_HEARD_AS = 12
# Whisper keeps roughly the last 224 tokens of a prompt; past that the hints
# start pushing each other out. About four characters to a token.
HINT_CHARS = 800


class BadGlossary(ValueError):
    """An entry the glossary cannot hold; the message says which and why."""


@dataclass(frozen=True)
class Entry:
    term: str
    heard_as: tuple[str, ...] = ()

    def stored(self) -> dict[str, Any]:
        return {"term": self.term, "heard_as": list(self.heard_as)}


@dataclass(frozen=True)
class Change:
    """One spelling put right: what was written, and what it is now."""

    heard: str
    term: str


def _tidy(text: str) -> str:
    return " ".join(str(text).split())


def _key(text: str) -> str:
    return _tidy(text).casefold()


def entries(raw: Any) -> list[Entry]:
    """The entries stored on a library, skipping anything unreadable. Never
    raises: a glossary somebody saved before a rule changed must not stop a
    transcript being made."""
    found: list[Entry] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        term = _tidy(item.get("term") or "")
        if not term:
            continue
        heard = item.get("heard_as")
        variants = tuple(_tidy(v) for v in heard if _tidy(v)) if isinstance(heard, list) else ()
        found.append(Entry(term=term, heard_as=variants))
    return found


def checked(raw: Iterable[Any]) -> list[Entry]:
    """Entries somebody is saving, cleaned, or BadGlossary saying what is
    wrong. Duplicates of a term are merged; a spelling may belong to one
    term only, because otherwise the fix would depend on the order."""
    merged: dict[str, Entry] = {}
    for item in raw:
        if isinstance(item, Entry):
            term, heard = item.term, list(item.heard_as)
        elif isinstance(item, dict):
            term, heard = item.get("term") or "", item.get("heard_as") or []
        else:
            raise BadGlossary("Each glossary entry needs a term")
        term = _tidy(term)
        if not term:
            raise BadGlossary("Each glossary entry needs a term")
        if len(term) > MAX_TERM:
            raise BadGlossary(f"'{term[:30]}…' is too long (at most {MAX_TERM} characters)")
        if not isinstance(heard, list | tuple):
            raise BadGlossary(f"'{term}': the heard-as spellings must be a list")
        variants: list[str] = []
        for variant in heard:
            clean = _tidy(variant)
            if not clean or clean == term or clean in variants:
                continue
            if len(clean) > MAX_TERM:
                raise BadGlossary(f"'{clean[:30]}…' is too long (at most {MAX_TERM} characters)")
            variants.append(clean)
        before = merged.get(_key(term))
        if before is not None:
            variants = [*before.heard_as, *(v for v in variants if v not in before.heard_as)]
            term = before.term
        if len(variants) > MAX_HEARD_AS:
            raise BadGlossary(f"'{term}' has more than {MAX_HEARD_AS} heard-as spellings")
        merged[_key(term)] = Entry(term=term, heard_as=tuple(variants))
    if len(merged) > MAX_ENTRIES:
        raise BadGlossary(f"A glossary holds at most {MAX_ENTRIES} terms")
    owner: dict[str, str] = {}
    for entry in merged.values():
        for variant in entry.heard_as:
            key = _key(variant)
            if key in merged and merged[key].term != entry.term:
                raise BadGlossary(
                    f"'{variant}' is a term of its own and also a mis-hearing of '{entry.term}'"
                )
            if owner.setdefault(key, entry.term) != entry.term:
                raise BadGlossary(
                    f"'{variant}' is listed as a mis-hearing of both '{owner[key]}' "
                    f"and '{entry.term}'"
                )
    return list(merged.values())


def from_lines(text: str) -> list[Entry]:
    """The page's form: one term a line, `Term = heard as, heard as`."""
    raw: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        term, _, heard = line.partition("=")
        raw.append({"term": term, "heard_as": [v for v in heard.split(",") if v.strip()]})
    return checked(raw)


def hints(glossary: list[Entry]) -> str | None:
    """The terms as one line for the recogniser, in the glossary's order and
    cut where it would stop reading. None when there is nothing to say."""
    line = ""
    for entry in glossary:
        more = entry.term if not line else f"{line}, {entry.term}"
        if len(more) > HINT_CHARS:
            break
        line = more
    return line or None


def _pattern(spelling: str) -> re.Pattern[str]:
    # Words may be separated by any run of spaces. A full stop after an
    # initial is optional ("George E Ley" is "George E. Ley"); one after the
    # last word is matched only when the spelling has it ("Co."), so the
    # full stop that ends a sentence after "Corey" is left where it is.
    words = spelling.split()
    parts = []
    for index, word in enumerate(words):
        last = index == len(words) - 1
        dotted = word.endswith(".")
        parts.append(re.escape(word.rstrip(".")) + (r"\.?" if dotted or not last else ""))
    return re.compile(rf"(?<!\w){'\\s+'.join(parts)}(?!\w)", re.IGNORECASE)


def _plain_word(term: str) -> bool:
    return " " not in term and term[1:].islower() and term.isalpha()


def fix(text: str, glossary: list[Entry]) -> tuple[str, list[Change]]:
    """`text` with every known mis-hearing replaced by its term, and each
    term written the way the glossary writes it (so "gelco" is "GELCO").
    Longer spellings go first, so "George Eli Company" is put right before
    "Eli" could be. Returns the text and what changed, in reading order."""
    spellings: list[tuple[str, str]] = []
    for entry in glossary:
        # A plain one-word name ("Junior") is not re-capitalised wherever the
        # word appears: "the junior crew" is not him. Its mis-hearings are
        # still put right.
        if not _plain_word(entry.term):
            spellings.append((entry.term, entry.term))
        spellings.extend((variant, entry.term) for variant in entry.heard_as)
    spellings.sort(key=lambda pair: len(pair[0]), reverse=True)

    taken: list[tuple[int, int, str]] = []
    for spelling, term in spellings:
        for match in _pattern(spelling).finditer(text):
            start, end = match.span()
            if any(start < other_end and other_start < end for other_start, other_end, _ in taken):
                continue
            taken.append((start, end, term))
    taken.sort()
    out: list[str] = []
    changes: list[Change] = []
    at = 0
    for start, end, term in taken:
        written = text[start:end]
        out.append(text[at:start])
        out.append(term)
        at = end
        if written != term:
            changes.append(Change(heard=written, term=term))
    out.append(text[at:])
    return "".join(out), changes


def as_lines(glossary: list[Entry]) -> str:
    return "\n".join(
        f"{e.term} = {', '.join(e.heard_as)}" if e.heard_as else e.term for e in glossary
    )
