"""Merge suggestions: two groups that may be the same person.

Grouping splits a person whenever lighting, age or a beard moves them far
enough, and until this nothing compared one group to another: the only
merge prompt was typing a name that already existed (roadmap, 2026-12-14,
item 2). A re-check pass now ends by comparing every group to every other
and keeping the pairs worth a look.

**How a pair is scored.** Two things must both hold:

- the two groups' references are close (`REFERENCES_AGREE`), and
- at least half of each group's own faces match the other group's
  reference (`FACES_AGREE` of them, and at least two when it has two), so
  one lucky face cannot propose a merge. The weaker side's count is the
  one shown.

**Never in the same picture.** Two groups with a face each in one frame
are two people and are never offered. It is the strongest evidence there
is, and costs one set intersection.

**"Not the same" is remembered** for the pair (`person_pair_refusals`) and
follows either side into a later merge.

**Suggesting never merges.** This module only writes suggestions. The
operator's answer moves faces (api/v1/people_merges.py).

The two bars are set from the default match bar and are not measured on a
real catalogue yet.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai import people as people_lib
from framefound.db.models import (
    Asset,
    Face,
    Person,
    PersonMerge,
    PersonMergeSuggestion,
    PersonPairRefusal,
)

log = structlog.get_logger()

# How close two groups' references must be before the pair is looked at.
# Above the default match bar on purpose: a reference is a mean, and means
# of the same person sit closer than any two of their faces do.
REFERENCES_AGREE = 0.5
# The share of the smaller group's faces that must match the other side.
FACES_AGREE = 0.5
# Kept after a pass, best first within each kind.
MOST = 200
PAGE = 2000

UNNAMED_INTO_NAMED, TWO_UNNAMED, TWO_NAMED = 1, 2, 3


def pair_key(one: uuid.UUID, two: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A pair in the order it is stored: the lower id first."""
    return (one, two) if str(one) < str(two) else (two, one)


@dataclass
class Found:
    keep: uuid.UUID
    other: uuid.UUID
    kind: int
    score: float
    agreeing: int
    compared: int


async def refused_pairs(db: AsyncSession) -> set[tuple[uuid.UUID, uuid.UUID]]:
    rows = await db.execute(select(PersonPairRefusal.a_id, PersonPairRefusal.b_id))
    return {(a, b) for a, b in rows}


async def refuse(db: AsyncSession, one: uuid.UUID, two: uuid.UUID) -> None:
    """Remember "not the same" for a pair, and drop its suggestion."""
    a, b = pair_key(one, two)
    known = (
        await db.execute(
            select(PersonPairRefusal.id).where(
                PersonPairRefusal.a_id == a, PersonPairRefusal.b_id == b
            )
        )
    ).first()
    if known is None:
        db.add(PersonPairRefusal(a_id=a, b_id=b))
    await db.execute(
        delete(PersonMergeSuggestion).where(
            or_(
                (PersonMergeSuggestion.keep_id == one) & (PersonMergeSuggestion.other_id == two),
                (PersonMergeSuggestion.keep_id == two) & (PersonMergeSuggestion.other_id == one),
            )
        )
    )


async def carry_refusals(db: AsyncSession, gone: uuid.UUID, into: uuid.UUID) -> None:
    """`gone` is being merged into `into`: every refusal that named `gone`
    now names `into`, so a refused pair is not offered again under a new id."""
    rows = (
        (
            await db.execute(
                select(PersonPairRefusal).where(
                    or_(PersonPairRefusal.a_id == gone, PersonPairRefusal.b_id == gone)
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return
    have = await refused_pairs(db)
    for row in rows:
        partner = row.b_id if row.a_id == gone else row.a_id
        await db.delete(row)
        if partner == into:
            continue  # the two were merged after all; nothing to remember
        key = pair_key(partner, into)
        if key not in have:
            have.add(key)
            db.add(PersonPairRefusal(a_id=key[0], b_id=key[1]))
    await db.flush()


async def drop_for(db: AsyncSession, person_id: uuid.UUID, forgotten: bool = False) -> None:
    """A person's row is about to go. Their suggestions go with them, and so
    do the merges into them, which can no longer be undone. The database
    does this itself on PostgreSQL; said here so SQLite agrees.

    `forgotten` is for a person removed on request: nothing that describes
    them stays, so the record of their own merge into somebody (it holds
    their reference) and what was said about pairs go as well."""
    await db.execute(
        delete(PersonMergeSuggestion).where(
            or_(
                PersonMergeSuggestion.keep_id == person_id,
                PersonMergeSuggestion.other_id == person_id,
            )
        )
    )
    await db.execute(delete(PersonMerge).where(PersonMerge.target_id == person_id))
    if forgotten:
        await db.execute(delete(PersonMerge).where(PersonMerge.source_id == person_id))
        await db.execute(
            delete(PersonPairRefusal).where(
                or_(PersonPairRefusal.a_id == person_id, PersonPairRefusal.b_id == person_id)
            )
        )


async def find(db: AsyncSession) -> list[Found]:
    """The pairs worth offering now. Reads only."""
    import numpy as np

    people = (await db.execute(select(Person.id, Person.name, Person.prototype))).all()
    if len(people) < 2:
        return []
    names = {pid: name for pid, name, _ in people}
    stored = {pid: prototype for pid, _, prototype in people if prototype is not None}

    # Every face that is somebody's: a named person's confirmed faces, an
    # unnamed group's members. Not on a paired proxy, as the page counts.
    wanted = (
        select(Face.id, Face.person_id, Face.frame_id, Face.source, Face.embedding)
        .where(
            Face.person_id.is_not(None),
            Face.embedding.is_not(None),
            Face.source.in_(("confirmed", "detected")),
            Face.asset_id.not_in(select(Asset.id).where(Asset.proxy_of_id.is_not(None))),
        )
        .order_by(Face.id)
        .limit(PAGE)
    )
    vectors: dict[uuid.UUID, list[Any]] = defaultdict(list)
    frames: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    last: uuid.UUID | None = None
    while True:
        page = (await db.execute(wanted if last is None else wanted.where(Face.id > last))).all()
        if not page:
            break
        last = page[-1][0]
        for _face_id, person_id, frame_id, source, embedding in page:
            if person_id is None or person_id not in names:
                continue
            # Every face counts for "in the same picture", guess or not.
            frames[person_id].add(frame_id)
            # A named person is judged by what the operator confirmed.
            if names[person_id] and source != "confirmed":
                continue
            vectors[person_id].append(np.asarray(embedding, dtype="float32"))

    ids = [pid for pid in names if vectors.get(pid)]
    if len(ids) < 2:
        return []
    members = {pid: np.stack(vectors[pid]) for pid in ids}
    references = np.zeros((len(ids), members[ids[0]].shape[1]), dtype="float32")
    for row, pid in enumerate(ids):
        mean = (
            np.asarray(stored[pid], dtype="float32")
            if names[pid] and pid in stored
            else members[pid].mean(axis=0)
        )
        norm = float(np.linalg.norm(mean))
        references[row] = mean / norm if norm > 0 else mean

    refused = await refused_pairs(db)
    close = references @ references.T
    found: list[Found] = []
    for i, j in zip(*np.where(np.triu(close, k=1) >= REFERENCES_AGREE), strict=True):
        one, two = ids[int(i)], ids[int(j)]
        if pair_key(one, two) in refused:
            continue
        if frames[one] & frames[two]:
            continue  # seen together: two people
        # The side that stays: the named one, else the larger.
        named_one, named_two = bool(names[one]), bool(names[two])
        if named_one != named_two:
            keep, other = (one, two) if named_one else (two, one)
            kind = UNNAMED_INTO_NAMED
        else:
            keep, other = (one, two) if len(members[one]) >= len(members[two]) else (two, one)
            kind = TWO_NAMED if named_one else TWO_UNNAMED
        # Do the faces agree, not only the two means? Asked of each side
        # against the other's reference, and the weaker answer is the one
        # kept: a group of one right face and two strangers has a reference
        # near enough for the other side's faces to match it.
        agreeing, compared = 0, 0
        enough = True
        for mine, theirs in ((int(i), int(j)), (int(j), int(i))):
            faces = members[ids[mine]]
            agree = int((faces @ references[theirs] >= people_lib.DEFAULT_THRESHOLD).sum())
            if agree < min(2, len(faces)) or agree < FACES_AGREE * len(faces):
                enough = False
                break
            if compared == 0 or agree * compared < agreeing * len(faces):
                agreeing, compared = agree, len(faces)
        if not enough:
            continue
        found.append(
            Found(keep, other, kind, round(float(close[int(i), int(j)]), 4), agreeing, compared)
        )
    found.sort(key=lambda f: (f.kind, -f.score))
    return found[:MOST]


async def refresh(db: AsyncSession) -> int:
    """Make the suggestions again. A pair marked "later" stays marked."""
    found = await find(db)
    later = {
        pair_key(keep, other)
        for keep, other in await db.execute(
            select(PersonMergeSuggestion.keep_id, PersonMergeSuggestion.other_id).where(
                PersonMergeSuggestion.later.is_(True)
            )
        )
    }
    await db.execute(delete(PersonMergeSuggestion))
    for pair in found:
        db.add(
            PersonMergeSuggestion(
                keep_id=pair.keep,
                other_id=pair.other,
                kind=pair.kind,
                score=pair.score,
                agreeing=pair.agreeing,
                compared=pair.compared,
                later=pair_key(pair.keep, pair.other) in later,
            )
        )
    await db.commit()
    log.info("faces.merge_suggestions", suggested=len(found))
    return len(found)
