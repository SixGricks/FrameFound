"""Re-check faces: carry what was learned back to the whole catalogue.

Naming, confirming and merging already teach a person's reference face and
match bar (`_relearn` in api/v1/people.py). Until this pass nothing took
that back to the faces already found: only a newly detected face was
compared to named people, and grouping never looked at the groups it had
already made, so each scan could open another unnamed group for somebody
who already had five (roadmap, 2026-12-14).

One pass does these things, in this order:

0. **What is already wrong is taken back** (2026-12-19). A person is in a
   picture once: where a person or a group holds two faces from one frame,
   the better one stays and the other is let go. An unreviewed guess that
   no longer looks like its person, or is in a picture from before they
   were born, is let go. An unnamed group that holds more than one person
   is taken apart: the largest part keeps the group (ai/face_groups.py).
   Everything let go is a face that is nobody again, and the steps below
   place it like any other, except back where it came from.
1. **Small faces are left out.** A face under 40 pixels on its frame is
   interpolation, not identity (ai/faces.py refuses new ones). Old ones are
   never matched or grouped by a pass. A pass that was asked for by hand
   also sets them aside: `source='small'`, in no group. Nothing is deleted.
2. **Every face that is nobody yet** (loose, or in an unnamed group) is
   compared to every named person. At or above the person's own bar it
   joins them as an unreviewed guess, the rule a new detection gets. Between
   the search floor and the bar it becomes a suggestion and does not move.
3. **Loose faces that still match nobody** are compared to the unnamed
   groups that exist, so a group grows instead of a twin being opened.
4. **What is left** is grouped among itself, as before.

Dates count (ai/people.py, "ages"): a person with a birthday is never
given a picture from before it, and a child is compared to how they looked
around the picture's date.

Three things are never done: a face the operator refused for a person is
not offered to that person again; two faces in one frame are never given to
one person (they are two people); and nothing is confirmed. Every join is a
guess in the person's review queue and every suggestion waits for an answer.

A pass reports before it changes anything. `plan` only reads; `apply`
writes what a plan holds. The People page shows the report and asks; the
automatic passes (after a review session, and overnight) apply at once
because all they do can be undone from the review queue.

Each guess and suggestion carries the run that made it, so the next report
can say how many of the last pass's the operator accepted and refused. That
figure is how we know whether it is learning.
"""

import asyncio
import math
import threading
import uuid
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framefound.ai import face_groups
from framefound.ai import people as people_lib
from framefound.ai.faces import MIN_FACE_PIXELS
from framefound.db.models import Asset, Face, FaceRecheckRun, Frame, Person

log = structlog.get_logger()

# A face set aside for being too small to tell anybody by.
SMALL = "small"
# How long a review session is given to finish before its pass starts: a
# session of fifty confirmations asks for one pass, not fifty.
HOLD = timedelta(minutes=5)
# A run that has not said anything for this long belonged to a worker that
# died.
STALE_AFTER = timedelta(minutes=15)
ACTIVE = ("queued", "reporting", "applying")
# Rows read, and written, at a time.
CHUNK = 500
# People named in a report, most faces first. The counts cover everybody.
NAMED_IN_REPORT = 12

Progress = Callable[[str, int, int], Awaitable[None]]


def _reviewable() -> Any:
    """Not on a paired Premiere proxy (ADR-0021): the same faces the People
    page counts and shows."""
    return Face.asset_id.not_in(select(Asset.id).where(Asset.proxy_of_id.is_not(None)))


def round_key(embedding: Sequence[float] | None) -> str:
    """A stable key for a face vector, so a refusal can be looked up
    (the same key `detect_faces` uses)."""
    if embedding is None or len(embedding) == 0:
        return ""
    return ",".join(f"{float(v):.3f}" for v in embedding[:16])


@dataclass
class Plan:
    """What a pass would change. Ids, so `apply` writes exactly this."""

    considered: int = 0
    # (face, person, similarity)
    joins: list[tuple[uuid.UUID, uuid.UUID, float]] = field(default_factory=list)
    suggestions: list[tuple[uuid.UUID, uuid.UUID, float]] = field(default_factory=list)
    # (face, unnamed group)
    grows: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    new_groups: list[list[uuid.UUID]] = field(default_factory=list)
    small: list[uuid.UUID] = field(default_factory=list)
    # Faces let go of before anything else: (face, who held it).
    releases: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    # Why they were let go, counted.
    doubles: int = 0
    not_born: int = 0
    unlike: int = 0
    split_off: int = 0
    groups_split: int = 0
    # Faces refused for an unnamed group and left in it, where no pass
    # looked at them again. They are let go; the refusal is kept.
    stranded: int = 0
    # A second *confirmed* face of a named person in one frame: (face,
    # person, similarity). Only a pass asked for by hand takes these back,
    # and as a suggestion, so one click says "it is them after all".
    untwins: list[tuple[uuid.UUID, uuid.UUID, float]] = field(default_factory=list)
    # Faces whose frame could not be read, so their size is not known. They
    # are treated as large enough.
    unmeasured: int = 0
    names: dict[uuid.UUID, str] = field(default_factory=dict)
    # Were people compared by their nearest look, or by the one mean?
    looks: bool = False
    # Unnamed groups that lose or gain faces: their reference is made again.
    touched_groups: set[uuid.UUID] = field(default_factory=set)

    @property
    def changes(self) -> int:
        return (
            len(self.joins)
            + len(self.suggestions)
            + len(self.grows)
            + sum(len(group) for group in self.new_groups)
            + len(self.small)
            + len(self.releases)
            + len(self.untwins)
            + self.stranded
        )

    def summary(self, *, sets_small_aside: bool) -> dict[str, Any]:
        joins = Counter(person for _, person, _ in self.joins)
        offered = Counter(person for _, person, _ in self.suggestions)
        people = sorted(
            set(joins) | set(offered), key=lambda p: (-(joins[p] + offered[p]), self.names[p])
        )
        return {
            "considered": self.considered,
            "joins": len(self.joins),
            "suggestions": len(self.suggestions),
            "groups_grown": len({group for _, group in self.grows}),
            "faces_into_groups": len(self.grows),
            "new_groups": len(self.new_groups),
            "faces_into_new_groups": sum(len(group) for group in self.new_groups),
            "small": len(self.small),
            "let_go": len(self.releases),
            "doubles": self.doubles,
            "not_born": self.not_born,
            "unlike": self.unlike,
            "split_off": self.split_off,
            "groups_split": self.groups_split,
            "stranded": self.stranded,
            "confirmed_doubles": len(self.untwins),
            "takes_confirmed_doubles": sets_small_aside,
            "sets_small_aside": sets_small_aside,
            "looks": self.looks,
            "unmeasured": self.unmeasured,
            "people": [
                {
                    "id": str(person),
                    "name": self.names[person],
                    "joins": joins[person],
                    "suggestions": offered[person],
                }
                for person in people[:NAMED_IN_REPORT]
            ],
            "people_more": max(0, len(people) - NAMED_IN_REPORT),
        }


def _sizes(data_dir: Path, paths: Sequence[str]) -> dict[str, tuple[int, int] | None]:
    """The size of each frame as it is on disk now. None: it could not be
    read. Only the header is read."""
    from PIL import Image

    found: dict[str, tuple[int, int] | None] = {}
    for relative in paths:
        try:
            with Image.open(data_dir / relative) as image:
                found[relative] = image.size
        except Exception:
            found[relative] = None
    return found


async def _nothing(_phase: str, _done: int, _total: int) -> None:
    return None


async def plan(
    db: AsyncSession,
    data_dir: Path,
    *,
    match_named: bool = True,
    measure_small: bool = True,
    join_unreviewed: bool = True,
    use_looks: bool = False,
    tidy: bool = True,
    progress: Progress = _nothing,
) -> Plan:
    """Work out what a pass would change. Reads only.

    `match_named=False, measure_small=False, tidy=False` is grouping
    alone: what the scanner asks for when new faces have arrived.
    """
    import numpy as np

    out = Plan()
    out.looks = use_looks

    named = (
        await db.execute(
            select(
                Person.id,
                Person.name,
                Person.prototype,
                Person.threshold,
                Person.looks,
                Person.born_on,
                Person.eras,
                Person.born_estimate,
            ).where(Person.name != "", Person.prototype.is_not(None))
        )
    ).all()
    out.names = {row[0]: row[1] for row in named}
    column_of = {row[0]: p for p, row in enumerate(named)}
    unnamed_ids = select(Person.id).where(Person.name == "").scalar_subquery()

    # Faces that are nobody yet: loose, or in a group nobody has named.
    # `detected` only: a confirmed face is the operator's word, a refused
    # one is kept where it is so the refusal is remembered, and a small one
    # has been set aside already.
    #
    # With `tidy`, the unreviewed guesses named people hold are read too:
    # they stay where they are unless step 0 lets them go.
    nobody = (
        Face.embedding.is_not(None),
        Face.source == "detected",
        _reviewable(),
        or_(Face.person_id.is_(None), Face.person_id.in_(unnamed_ids)),
    )
    read = nobody if not tidy else (*nobody[:3],)
    total = int(
        (await db.execute(select(func.count()).select_from(Face).where(*read))).scalar_one()
    )
    if total == 0 and not tidy:
        return out

    ids: list[uuid.UUID] = []
    group_of: list[uuid.UUID | None] = []
    frames: list[uuid.UUID] = []
    boxes: list[tuple[float, float]] = []
    paths: list[str | None] = []
    slots: list[tuple[uuid.UUID | None, str | None]] = []
    # When each picture was taken, in seconds; nan when it is not known.
    taken_at: list[float] = []
    # How old each face looks; nan when the age model has not read it.
    looked: list[float] = []
    # The named person an unreviewed guess is with, if any.
    held_by: list[uuid.UUID | None] = []
    named_holders = (
        set((await db.execute(select(Person.id).where(Person.name != ""))).scalars().all())
        if tidy
        else set()
    )
    matrix = np.zeros((total, 0), dtype="float32")
    # Read a page at a time, by id, with each page finished before progress
    # is written: progress is a commit from another session, and on SQLite a
    # commit waits for every open read (the read would wait for it in turn).
    columns = (
        select(
            Face.id,
            Face.person_id,
            Face.frame_id,
            Face.embedding,
            Face.box_w,
            Face.box_h,
            Face.suggested_person_id,
            Face.suggestion_state,
            Frame.relative_path,
            Asset.captured_at,
            Face.age,
        )
        .outerjoin(Frame, Frame.id == Face.frame_id)
        .outerjoin(Asset, Asset.id == Face.asset_id)
        .where(*read)
        .order_by(Face.id)
        .limit(CHUNK * 4)
    )
    last: uuid.UUID | None = None
    while len(ids) < total:
        page = (await db.execute(columns if last is None else columns.where(Face.id > last))).all()
        if not page:
            break
        last = page[-1][0]
        for (
            face_id,
            person_id,
            frame_id,
            embedding,
            box_w,
            box_h,
            s_person,
            s_state,
            path,
            captured,
            looks_age,
        ) in page:
            vector = np.asarray(embedding, dtype="float32")
            if matrix.shape[1] == 0:
                matrix = np.zeros((total, vector.shape[0]), dtype="float32")
            if len(ids) >= total or vector.shape[0] != matrix.shape[1]:
                continue  # arrived since the count, or not a face vector
            matrix[len(ids)] = vector
            ids.append(face_id)
            with_named = person_id in named_holders
            group_of.append(None if with_named else person_id)
            held_by.append(person_id if with_named else None)
            taken_at.append(_aware(captured).timestamp() if captured is not None else math.nan)
            looked.append(
                float(looks_age) if looks_age is not None and looks_age >= 0 else math.nan
            )
            frames.append(frame_id)
            boxes.append((float(box_w), float(box_h)))
            paths.append(path)
            slots.append((s_person, s_state))
        await progress("Reading faces", len(ids), total)
    count = len(ids)
    if matrix.shape[1] == 0:
        from framefound.ai.faces import DIMENSIONS

        matrix = np.zeros((0, DIMENSIONS), dtype="float32")
    matrix = matrix[:count]
    await progress("Reading faces", count, count)
    when = np.asarray(taken_at, dtype="float64")
    looks_like = np.asarray(looked, dtype="float64")
    row_of = {face_id: i for i, face_id in enumerate(ids)}

    # 1. Small faces. Measured against the frame as it is on disk.
    usable = np.ones(count, dtype=bool)
    if measure_small:
        wanted = sorted({p for i, p in enumerate(paths) if p and held_by[i] is None})
        sizes: dict[str, tuple[int, int] | None] = {}
        for start in range(0, len(wanted), CHUNK * 4):
            part = wanted[start : start + CHUNK * 4]
            sizes.update(await asyncio.to_thread(_sizes, data_dir, part))
            await progress("Measuring faces", min(start + len(part), len(wanted)), len(wanted))
        for i in range(count):
            if held_by[i] is not None:
                continue  # a named person's guess: theirs to answer
            where = paths[i]
            size = sizes.get(where) if where else None
            if size is None:
                out.unmeasured += 1
                continue
            if max(boxes[i][0] * size[0], boxes[i][1] * size[1]) < MIN_FACE_PIXELS:
                usable[i] = False
                out.small.append(ids[i])
                if group_of[i] is not None:
                    out.touched_groups.add(group_of[i])  # type: ignore[arg-type]

    # Frames each person or group already has a face in: two faces in one
    # frame are two people.
    taken: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    # (holder, frame) -> every face of that holder in that frame.
    shared: dict[tuple[uuid.UUID, uuid.UUID], list[tuple[uuid.UUID, str, bool, float]]] = (
        defaultdict(list)
    )
    for holder, frame_id, face_id, source, twin_ok, likeness, sureness in await db.execute(
        select(
            Face.person_id,
            Face.frame_id,
            Face.id,
            Face.source,
            Face.twin_ok,
            Face.similarity,
            Face.detection_score,
        ).where(Face.person_id.is_not(None), Face.source.not_in(("rejected", SMALL)), _reviewable())
    ):
        if holder is not None:
            taken[holder].add(frame_id)
            if tidy:
                shared[(holder, frame_id)].append(
                    (face_id, source, bool(twin_ok), float(likeness or 0.0) + 1e-3 * sureness)
                )

    named_ids = [row[0] for row in named]
    # What each person is compared by: their looks, each with its own
    # bar, when that is on and they have them; else the one mean.
    person_refs = [
        people_lib.references(prototype, threshold, looks, use_looks)
        for _, _, prototype, threshold, looks, _, _, _ in named
    ]
    # A face's score for a person is its likeness to their nearest look,
    # and the bar it must reach is that look's.
    scores = np.zeros((count, len(named_ids)), dtype="float32")
    bars = np.full((count, len(named_ids)), 2.0, dtype="float32")
    # Per person with a birthday: the faces that may only be offered to
    # them (a child at an age nobody has confirmed them at).
    offer_only: dict[int, Any] = {}
    born_before: dict[int, Any] = {}
    # Per person: the faces whose looks do not fit the age they were.
    looks_off: dict[int, Any] = {}
    if named and (match_named or tidy):
        for p, refs in enumerate(person_refs):
            if not refs:
                continue  # nothing to compare: nobody reaches a bar of 2
            to_looks = matrix @ np.asarray([ref for ref, _ in refs], dtype="float32").T
            nearest = to_looks.argmax(axis=1)
            scores[:, p] = to_looks[np.arange(count), nearest]
            bars[:, p] = np.asarray([bar for _, bar in refs], dtype="float32")[nearest]
            born, eras = named[p][5] or named[p][7], named[p][6]
            exact = named[p][5] is not None
            if born is None:
                continue
            born_at = datetime(born.year, born.month, born.day, tzinfo=UTC).timestamp()
            with np.errstate(invalid="ignore"):
                age = (when - born_at) / people_lib.YEAR.total_seconds()
                before = age < -(
                    people_lib.BIRTH_GRACE / people_lib.YEAR if exact else people_lib.ESTIMATE_GRACE
                )
                child = (age >= 0) & (age < people_lib.CHILD_UNTIL) | (age < 0) & ~before
                # The age the face looks against the age they were, where
                # one of the two is a child's (people_lib.looks_verdict).
                was = np.clip(age, 0, None)
                gap = np.abs(looks_like - was)
                room = np.maximum(people_lib.LOOKS_ROOM, people_lib.LOOKS_SHARE * was)
                asked = (was < people_lib.CHILD_UNTIL) | (looks_like < people_lib.CHILD_UNTIL)
                doubt = asked & (gap > room)
                before = before | (asked & (gap > people_lib.LOOKS_NEVER * room))
            born_before[p] = before
            scores[before, p] = -1.0
            only = np.zeros(count, dtype=bool)
            lowest_bar = min(bar for _, bar in refs)
            years = np.floor(np.clip(np.nan_to_num(age, nan=-1.0), 0, None)).astype(int)
            for year in sorted({int(y) for y in years[child]}):
                rows_at = np.flatnonzero(child & (years == year))
                reference = people_lib.era_reference(eras, float(year))
                if reference is None:
                    only[rows_at] = True
                    continue
                scores[rows_at, p] = matrix[rows_at] @ np.asarray(reference, dtype="float32")
                bars[rows_at, p] = lowest_bar
            scores[before, p] = -1.0
            offer_only[p] = only | doubt
            looks_off[p] = doubt
    floors = np.maximum(people_lib.DISCOVERY_FLOOR, bars - people_lib.DISCOVERY_MARGIN)

    # 0. Take back what is already wrong. `came_from` is where a face let go
    # was, so nothing below puts it back there.
    came_from: dict[int, uuid.UUID] = {}
    # Let go only because of the age they look: may be offered back to the
    # same person, as a suggestion to answer.
    ask_again: set[int] = set()

    def let_go(i: int) -> None:
        holder = held_by[i] or group_of[i]
        if holder is None or i in came_from:
            return
        came_from[i] = holder
        out.releases.append((ids[i], holder))
        if group_of[i] is not None:
            out.touched_groups.add(holder)
        held_by[i] = None
        group_of[i] = None

    if tidy:
        # An unnamed group's faces have no score of their own yet: by their
        # likeness to the group as it stands.
        by_group: dict[uuid.UUID, list[int]] = defaultdict(list)
        for i in range(count):
            if group_of[i] is not None:
                by_group[group_of[i]].append(i)  # type: ignore[index]
        to_group: dict[uuid.UUID, float] = {}
        for rows_in in by_group.values():
            mean = matrix[rows_in].mean(axis=0)
            norm = float(np.linalg.norm(mean))
            alike = matrix[rows_in] @ (mean / norm if norm > 0 else mean)
            for i, value in zip(rows_in, alike, strict=True):
                to_group[ids[i]] = float(value)

        # One person, once a picture.
        for (holder, _frame), faces_there in shared.items():
            # One the operator said is them too (a mirror) is not in question.
            asked = [f for f in faces_there if not f[2]]
            if len(asked) < 2:
                continue
            ranked = sorted(
                asked,
                key=lambda f: (f[1] != "confirmed", -to_group.get(f[0], f[3]), str(f[0])),
            )
            for face_id, source, _twin_ok, likeness in ranked[1:]:
                if source == "confirmed":
                    if holder in out.names:
                        out.untwins.append((face_id, holder, round(likeness, 4)))
                elif face_id in row_of:
                    out.doubles += 1
                    let_go(row_of[face_id])

        # A named person's guess that is not like them any more, or is from
        # before they were born.
        for i in range(count):
            person = held_by[i]
            if person is None or person not in column_of:
                continue
            p = column_of[person]
            if p in born_before and bool(born_before[p][i]):
                out.not_born += 1
                let_go(i)
            elif float(scores[i, p]) < float(floors[i, p]):
                out.unlike += 1
                let_go(i)
            elif (
                match_named
                and p in looks_off
                and bool(looks_off[p][i])
                and i not in came_from
                # The one suggestion slot must be free, or theirs already.
                and (slots[i][0] is None or (slots[i][0] == person and slots[i][1] == "pending"))
            ):
                # A guess that would only be offered today: back to a
                # suggestion, not left joined.
                out.unlike += 1
                let_go(i)
                ask_again.add(i)
                taken[person].discard(frames[i])

        # An unnamed group that holds more than one person.
        for group, rows_in in sorted(by_group.items(), key=lambda item: str(item[0])):
            rows_in = [i for i in rows_in if group_of[i] == group and usable[i]]
            if len(rows_in) < 2:
                continue
            parts, alone = face_groups.split(matrix[rows_in])
            leaving = [rows_in[k] for part in parts[1:] for k in part] + [rows_in[k] for k in alone]
            if not leaving:
                continue
            out.groups_split += 1
            out.split_off += len(leaving)
            for i in leaving:
                let_go(i)

    if tidy:
        out.stranded = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(Face)
                    .where(Face.source == "rejected", Face.person_id.in_(unnamed_ids))
                )
            ).scalar_one()
        )

    # Who is nobody now: what the steps below place.
    out.considered = sum(1 for i in range(count) if held_by[i] is None)

    joined: set[int] = set()
    if match_named and named:
        # What the operator has refused, per person.
        refused: set[tuple[uuid.UUID, str]] = set()
        for said_no, embedding in await db.execute(
            select(Face.person_id, Face.embedding).where(
                Face.source == "rejected",
                Face.person_id.in_(named_ids),
                Face.embedding.is_not(None),
            )
        ):
            if said_no is not None:
                refused.add((said_no, round_key(embedding)))
        for said_no, embedding in await db.execute(
            select(Face.suggested_person_id, Face.embedding).where(
                Face.suggestion_state == "rejected",
                Face.suggested_person_id.is_not(None),
                Face.embedding.is_not(None),
            )
        ):
            if said_no is not None:
                refused.add((said_no, round_key(embedding)))
        refusing = {person_id for person_id, _ in refused}

        lowest = float(floors.min()) if count else 0.0
        best = scores.max(axis=1)
        # Best match first, so the strongest face in a frame is the one a
        # person gets from it.
        order = [
            int(i)
            for i in np.argsort(-best)
            if usable[i] and held_by[i] is None and best[i] >= lowest
        ]
        for done, i in enumerate(order):
            if done % (CHUNK * 4) == 0:
                await progress("Comparing to named people", done, len(order))
            row = scores[i]
            s_person, s_state = slots[i]
            key: str | None = None
            offer: tuple[int, float] | None = None
            for p in (int(p) for p in np.argsort(-row)):
                score = float(row[p])
                if score < float(floors[i, p]):
                    if score < lowest:
                        break
                    continue
                person = named_ids[p]
                if frames[i] in taken[person]:
                    continue
                if came_from.get(i) == person and i not in ask_again:
                    continue
                if s_person == person and s_state == "rejected":
                    continue
                if person in refusing:
                    if key is None:
                        key = round_key(matrix[i])
                    if (person, key) in refused:
                        continue
                unsure = p in offer_only and bool(offer_only[p][i])
                if join_unreviewed and not unsure and score >= float(bars[i, p]):
                    out.joins.append((ids[i], person, round(score, 4)))
                    taken[person].add(frames[i])
                    joined.add(i)
                    if group_of[i] is not None:
                        out.touched_groups.add(group_of[i])  # type: ignore[arg-type]
                    offer = None
                    break
                if offer is None:
                    offer = (p, score)
            if offer is not None:
                p, score = offer
                person = named_ids[p]
                # One suggestion slot per face. A slot that holds somebody
                # else's unanswered suggestion, or anybody's refusal, is left.
                if s_person is None or (s_person == person and s_state == "pending"):
                    out.suggestions.append((ids[i], person, round(score, 4)))
                    taken[person].add(frames[i])
        await progress("Comparing to named people", len(order), len(order))

    # 2. Unnamed groups as they would stand after the joins above.
    members: dict[uuid.UUID, list[int]] = defaultdict(list)
    for i in range(count):
        in_group = group_of[i]
        if in_group is not None and usable[i] and i not in joined:
            members[in_group].append(i)
    groups = [group for group, rows_in in members.items() if rows_in]
    loose = [
        i
        for i in range(count)
        if group_of[i] is None and held_by[i] is None and usable[i] and i not in joined
    ]
    await progress("Grouping", 0, len(loose))

    left: list[int] = loose
    if groups and loose:
        centroids = np.zeros((len(groups), matrix.shape[1]), dtype="float32")
        for g, group in enumerate(groups):
            mean = matrix[members[group]].mean(axis=0)
            norm = float(np.linalg.norm(mean))
            centroids[g] = mean / norm if norm > 0 else mean
        left = []
        near = matrix[loose] @ centroids.T
        for row_index in (int(r) for r in np.argsort(-near.max(axis=1))):
            i = loose[row_index]
            placed = False
            for g in (int(g) for g in np.argsort(-near[row_index])):
                if float(near[row_index][g]) < people_lib.DEFAULT_THRESHOLD:
                    break
                group = groups[g]
                if frames[i] in taken[group] or came_from.get(i) == group:
                    continue
                # "Not the same person" was said of this face and this group.
                if slots[i] == (group, "rejected"):
                    continue
                out.grows.append((ids[i], group))
                out.touched_groups.add(group)
                taken[group].add(frames[i])
                placed = True
                break
            if not placed:
                left.append(i)
        left.sort()

    # 3. What is left, among itself: the same greedy grouping as
    # `people_lib.cluster_faces`, on arrays so it is not held to 2,000 faces.
    if len(left) >= people_lib.MIN_CLUSTER_SIZE:
        sums = np.zeros((len(left), matrix.shape[1]), dtype="float32")
        sizes_of: list[int] = []
        clusters: list[list[int]] = []
        seen_frames: list[set[uuid.UUID]] = []
        for i in left:
            placed = False
            if clusters:
                k = len(clusters)
                near_new = (sums[:k] @ matrix[i]) / np.asarray(sizes_of, dtype="float32")
                for c in (int(c) for c in np.argsort(-near_new)):
                    if float(near_new[c]) < people_lib.DEFAULT_THRESHOLD:
                        break
                    if frames[i] in seen_frames[c]:
                        continue
                    sums[c] += matrix[i]
                    sizes_of[c] += 1
                    clusters[c].append(i)
                    seen_frames[c].add(frames[i])
                    placed = True
                    break
            if not placed:
                sums[len(clusters)] = matrix[i]
                sizes_of.append(1)
                clusters.append([i])
                seen_frames.append({frames[i]})
        # Grouping by a running mean is how two people end up in one group.
        # Each new group is looked at once more before it is made.
        whole: list[list[int]] = []
        for cluster in clusters:
            if len(cluster) < people_lib.MIN_CLUSTER_SIZE:
                continue
            parts, _alone = face_groups.split(matrix[cluster])
            whole.extend([cluster[k] for k in part] for part in parts)
        whole.sort(key=lambda c: -len(c))
        out.new_groups = [[ids[i] for i in cluster] for cluster in whole]
    await progress("Grouping", len(loose), len(loose))
    return out


async def apply(
    db: AsyncSession,
    found: Plan,
    run_id: uuid.UUID | None,
    *,
    set_small_aside: bool,
    untwin_confirmed: bool = False,
    progress: Progress = _nothing,
) -> None:
    """Write a plan. Guesses and suggestions carry `run_id`.

    `untwin_confirmed`: also take back the weaker of two *confirmed* faces
    of one person in one frame. It becomes a suggestion for them, so "yes"
    on their page keeps it (and marks it, so it is not taken back again).

    Each write names the state the plan saw (`detected`, and still nobody
    or still in the group it was in), so a face the operator judged while
    the pass was being worked out is left as they left it.
    """
    import numpy as np

    total = found.changes
    done = 0

    async def step(amount: int) -> None:
        nonlocal done
        done += amount
        await progress("Saving", done, total)

    # Let go first: everything after this places faces that are nobody.
    for start in range(0, len(found.releases), CHUNK):
        releases = found.releases[start : start + CHUNK]
        by_holder: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for face_id, holder in releases:
            by_holder[holder].append(face_id)
        for holder, face_ids in by_holder.items():
            await db.execute(
                update(Face)
                .where(Face.id.in_(face_ids), Face.person_id == holder, Face.source == "detected")
                .values(person_id=None, similarity=None)
            )
        await db.commit()
        await step(len(releases))

    if found.stranded:
        unnamed = select(Person.id).where(Person.name == "").scalar_subquery()
        stuck = (Face.source == "rejected", Face.person_id.in_(unnamed))
        # Where the one suggestion slot is free, it keeps the refusal.
        await db.execute(
            update(Face)
            .where(*stuck, Face.suggested_person_id.is_(None))
            .values(
                suggested_person_id=Face.person_id,
                suggested_similarity=None,
                suggestion_state="rejected",
            )
            .execution_options(synchronize_session=False)
        )
        await db.execute(
            update(Face)
            .where(*stuck)
            .values(person_id=None, source="detected", similarity=None)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        await step(found.stranded)

    relearn: set[uuid.UUID] = set()
    if untwin_confirmed:
        for face_id, person_id, score in found.untwins:
            await db.execute(
                update(Face)
                .where(
                    Face.id == face_id,
                    Face.person_id == person_id,
                    Face.source == "confirmed",
                    Face.twin_ok.is_(False),
                    # The one suggestion slot must be free, or theirs already.
                    or_(
                        Face.suggested_person_id.is_(None),
                        Face.suggested_person_id == person_id,
                    ),
                )
                .values(
                    person_id=None,
                    source="detected",
                    similarity=None,
                    suggested_person_id=person_id,
                    suggested_similarity=score,
                    suggestion_state="pending",
                    recheck_run_id=run_id,
                    recheck_person_id=person_id,
                )
            )
            relearn.add(person_id)
        await db.commit()
        await step(len(found.untwins))

    if set_small_aside:
        for start in range(0, len(found.small), CHUNK):
            small = found.small[start : start + CHUNK]
            await db.execute(
                update(Face)
                .where(Face.id.in_(small), Face.source == "detected")
                .values(source=SMALL, person_id=None, similarity=None)
            )
            # An unanswered suggestion goes with it; a refusal is kept.
            await db.execute(
                update(Face)
                .where(Face.id.in_(small), Face.source == SMALL, Face.suggestion_state == "pending")
                .values(suggested_person_id=None, suggested_similarity=None, suggestion_state=None)
            )
            await db.commit()
            await step(len(small))

    for start in range(0, len(found.joins), CHUNK):
        joins = found.joins[start : start + CHUNK]
        for face_id, person_id, score in joins:
            await db.execute(
                update(Face)
                .where(
                    Face.id == face_id,
                    Face.source == "detected",
                    # Refused as a suggestion for this person since the plan.
                    or_(
                        Face.suggested_person_id.is_distinct_from(person_id),
                        func.coalesce(Face.suggestion_state, "") != "rejected",
                    ),
                )
                .values(
                    person_id=person_id,
                    similarity=score,
                    recheck_run_id=run_id,
                    recheck_person_id=person_id,
                )
            )
        # A suggestion for the same person has been answered by the join.
        await db.execute(
            update(Face)
            .where(
                Face.id.in_([joined for joined, _, _ in joins]),
                Face.suggested_person_id == Face.person_id,
                Face.suggestion_state == "pending",
            )
            .values(suggested_person_id=None, suggested_similarity=None, suggestion_state=None)
        )
        await db.commit()
        await step(len(joins))

    for start in range(0, len(found.suggestions), CHUNK):
        offers = found.suggestions[start : start + CHUNK]
        for face_id, person_id, score in offers:
            await db.execute(
                update(Face)
                .where(
                    Face.id == face_id,
                    Face.source == "detected",
                    or_(
                        Face.suggested_person_id.is_(None),
                        Face.suggested_person_id == person_id,
                    ),
                    func.coalesce(Face.suggestion_state, "") != "rejected",
                )
                .values(
                    suggested_person_id=person_id,
                    suggested_similarity=score,
                    suggestion_state="pending",
                    recheck_run_id=run_id,
                    recheck_person_id=person_id,
                )
            )
        await db.commit()
        await step(len(offers))

    for start in range(0, len(found.grows), CHUNK):
        grows = found.grows[start : start + CHUNK]
        for face_id, group in grows:
            await db.execute(
                update(Face)
                .where(Face.id == face_id, Face.person_id.is_(None), Face.source == "detected")
                .values(person_id=group)
            )
        await db.commit()
        await step(len(grows))

    for group_faces in found.new_groups:
        person = Person(name="", slug="", threshold=people_lib.DEFAULT_THRESHOLD, face_count=0)
        db.add(person)
        await db.flush()
        await db.execute(
            update(Face)
            .where(Face.id.in_(group_faces), Face.person_id.is_(None), Face.source == "detected")
            .values(person_id=person.id)
        )
        found.touched_groups.add(person.id)
        await db.commit()
        await step(len(group_faces))

    # Unnamed groups that changed: an empty one goes, the others get the
    # reference and cover of the faces they now hold.
    for group in sorted(found.touched_groups, key=str):
        kept = await db.get(Person, group)
        if kept is None or kept.name:
            continue
        rows = (
            await db.execute(
                select(Face.id, Face.embedding, Face.source).where(Face.person_id == group)
            )
        ).all()
        if not rows:
            await db.execute(delete(Person).where(Person.id == group, Person.name == ""))
            continue
        held = [
            (face_id, e) for face_id, e, source in rows if source == "detected" and e is not None
        ]
        if held:
            vectors = np.asarray([e for _, e in held], dtype="float32")
            mean = vectors.mean(axis=0)
            norm = float(np.linalg.norm(mean))
            kept.prototype = [float(v) for v in (mean / norm if norm > 0 else mean)]
            if kept.cover_face_id not in {face_id for face_id, _ in held}:
                # The face most like the rest: what the group's page
                # compares the others to.
                kept.cover_face_id = held[face_groups.base_index(vectors)][0]
            # Scores are against the cover and the group has changed: the
            # page works them out again when it is opened.
            await db.execute(
                update(Face)
                .where(Face.person_id == group, Face.source == "detected")
                .values(similarity=None)
            )
        else:
            kept.cover_face_id = None
    await db.commit()

    # A named person who lost a confirmed face is learned again without it.
    if relearn:
        from framefound.api.v1.people import _relearn

        for person_id in sorted(relearn, key=str):
            learner = await db.get(Person, person_id)
            if learner is not None:
                await _relearn(db, learner)


AgeReader = Callable[[Path, list[tuple[float, float, float, float]]], list[float | None]]


def _age_reader() -> AgeReader | None:
    """The age model's reading of faces in one frame, or None when this
    worker does not have the model."""
    from framefound.ai.faces import FaceModelUnavailable, get_face_provider

    try:
        provider = get_face_provider()
        if provider.ager() is None:
            return None
    except FaceModelUnavailable:
        return None
    return provider.ages


async def fill_ages(
    factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
    *,
    reader: AgeReader | None = None,
    progress: Progress = _nothing,
) -> int:
    """Read how old each face looks, for the faces found before ages were
    read (2026-12-19). Once per face: one whose frame cannot be read is
    marked -1 and not tried again. Returns how many were read."""
    async with factory() as db:
        total = int(
            (
                await db.execute(select(func.count()).select_from(Face).where(Face.age.is_(None)))
            ).scalar_one()
        )
    if total == 0:
        return 0
    reader = reader or await asyncio.to_thread(_age_reader)
    if reader is None:
        log.info("faces.ages_not_read", waiting=total)
        return 0

    def read(
        batch: Sequence[tuple[uuid.UUID, str | None, tuple[float, float, float, float]]],
    ) -> list[float]:
        by_frame: dict[str, list[int]] = defaultdict(list)
        ages: list[float] = [-1.0] * len(batch)
        for n, (_face_id, path, _box) in enumerate(batch):
            if path:
                by_frame[path].append(n)
        for path, rows_in in by_frame.items():
            try:
                found = reader(data_dir / path, [batch[n][2] for n in rows_in])
            except Exception as err:
                # The frame is gone or unreadable: marked, not retried.
                log.debug("faces.age_frame_unreadable", path=path, error=str(err)[:120])
                continue
            for n, age in zip(rows_in, found, strict=True):
                if age is not None:
                    ages[n] = float(age)
        return ages

    done = 0
    while True:
        async with factory() as db:
            page = (
                await db.execute(
                    select(
                        Face.id,
                        Frame.relative_path,
                        Face.box_x,
                        Face.box_y,
                        Face.box_w,
                        Face.box_h,
                    )
                    .outerjoin(Frame, Frame.id == Face.frame_id)
                    .where(Face.age.is_(None))
                    .order_by(Face.frame_id, Face.id)
                    .limit(CHUNK)
                )
            ).all()
            if not page:
                break
            batch = [(row[0], row[1], (row[2], row[3], row[4], row[5])) for row in page]
            ages = await asyncio.to_thread(read, batch)
            await db.execute(
                update(Face),
                [
                    {"id": face_id, "age": age}
                    for (face_id, _, _), age in zip(batch, ages, strict=True)
                ],
            )
            await db.commit()
        done += len(page)
        await progress("Reading ages", min(done, total), total)
    return done


async def measures(db: AsyncSession) -> dict[str, Any]:
    """Where the People page stands: the figures a pass is judged by."""
    countable = (_reviewable(), Face.source.not_in(("rejected", SMALL)))
    faces = int(
        (await db.execute(select(func.count()).select_from(Face).where(*countable))).scalar_one()
    )
    named_ids = select(Person.id).where(Person.name != "").scalar_subquery()
    with_name = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Face)
                .where(*countable, Face.person_id.in_(named_ids))
            )
        ).scalar_one()
    )
    loose = int(
        (
            await db.execute(
                select(func.count()).select_from(Face).where(*countable, Face.person_id.is_(None))
            )
        ).scalar_one()
    )
    unnamed = int(
        (
            await db.execute(select(func.count()).select_from(Person).where(Person.name == ""))
        ).scalar_one()
    )
    waiting = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Face)
                .where(Face.suggestion_state == "pending", _reviewable())
            )
        ).scalar_one()
    )
    set_aside = int(
        (
            await db.execute(select(func.count()).select_from(Face).where(Face.source == SMALL))
        ).scalar_one()
    )
    from framefound.db.models import PersonMergeSuggestion

    merges = int(
        (await db.execute(select(func.count()).select_from(PersonMergeSuggestion))).scalar_one()
    )
    return {
        "merge_suggestions": merges,
        "faces": faces,
        "faces_with_a_name": with_name,
        "named_share": round(with_name / faces, 4) if faces else 0.0,
        "loose_faces": loose,
        "unnamed_groups": unnamed,
        "suggestions_waiting": waiting,
        "small_set_aside": set_aside,
    }


async def answers(db: AsyncSession, run_id: uuid.UUID) -> dict[str, int]:
    """What the operator made of one pass's guesses and suggestions.

    Accepted: confirmed as the person the pass said. Refused: rejected for
    that person, as a guess or as a suggestion. A face confirmed as somebody
    else is neither: the pass was not asked about them.
    """
    made = Face.recheck_run_id == run_id
    accepted_it = (Face.source == "confirmed") & (Face.person_id == Face.recheck_person_id)
    refused_it = or_(
        (Face.source == "rejected") & (Face.person_id == Face.recheck_person_id),
        (Face.suggestion_state == "rejected")
        & (Face.suggested_person_id == Face.recheck_person_id),
    )

    async def count(*where: Any) -> int:
        return int(
            (await db.execute(select(func.count()).select_from(Face).where(*where))).scalar_one()
        )

    total = await count(made)
    accepted = await count(made, accepted_it)
    refused = await count(made, refused_it)
    return {
        "made": total,
        "accepted": accepted,
        "refused": refused,
        "waiting": max(0, total - accepted - refused),
    }


async def last_pass(db: AsyncSession, looks: bool | None = None) -> dict[str, Any] | None:
    """The newest pass that made a guess or a suggestion, and its answers.

    `looks` asks for the newest that compared people by their looks (True)
    or by the one mean (False): the two figures side by side are how "more
    than one look per person" is judged."""
    runs = (
        (
            await db.execute(
                select(FaceRecheckRun)
                .where(FaceRecheckRun.state == "done", FaceRecheckRun.applied.is_(True))
                .order_by(FaceRecheckRun.finished_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    for run in runs:
        report = run.report or {}
        if looks is not None and bool(report.get("looks", False)) != looks:
            continue
        if int(report.get("joins", 0)) + int(report.get("suggestions", 0)) > 0:
            return {
                "looks": bool(report.get("looks", False)),
                "run_id": str(run.id),
                "finished_at": run.finished_at,
                "trigger": run.trigger,
                **(await answers(db, run.id)),
            }
    return None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def active_run(db: AsyncSession, now: datetime) -> FaceRecheckRun | None:
    """A pass that is waiting its turn or under way. One that went quiet is
    closed here, so it cannot hold the button for ever."""
    runs = (
        (await db.execute(select(FaceRecheckRun).where(FaceRecheckRun.state.in_(ACTIVE))))
        .scalars()
        .all()
    )
    live: FaceRecheckRun | None = None
    for run in runs:
        if _aware(run.updated_at) < now - STALE_AFTER:
            run.state = "failed"
            run.message = (
                "It stopped without finishing: the worker running it was restarted. "
                "Nothing is half done that the next pass will not finish."
            )
            run.finished_at = now
        else:
            live = run
    await db.commit()
    return live


async def ask_after_review(db: AsyncSession, now: datetime | None = None) -> bool:
    """Note that something was learned (a name, a merge, confirmations), and
    ask for a pass once the session has been quiet for `HOLD`. Every call
    pushes the moment back, so a session asks for one pass. Returns whether
    a wake-up should be sent."""
    from framefound.media.maps_store import load_face_config

    if not (await load_face_config(db)).active:
        return False
    now = now or datetime.now(UTC)
    held = (
        await db.execute(select(FaceRecheckRun).where(FaceRecheckRun.state == "held").limit(1))
    ).scalar_one_or_none()
    if held is None:
        db.add(FaceRecheckRun(trigger="review", state="held", not_before=now + HOLD))
    else:
        held.not_before = now + HOLD
    await db.commit()
    return True


def _send(run_id: uuid.UUID | None, trigger: str, after: timedelta | None) -> None:
    try:
        from framefound.processing.tasks import recheck_faces

        recheck_faces.apply_async(
            kwargs={"run_id": str(run_id) if run_id else None, "trigger": trigger},
            countdown=after.total_seconds() if after else None,
        )
    except Exception as err:
        log.warning("faces.recheck_unavailable", trigger=trigger, error=str(err))


def wake(run_id: uuid.UUID | None = None, *, trigger: str, after: timedelta | None = None) -> None:
    """Send the worker a wake-up, from a thread of its own: publishing to a
    broker that is down blocks while it retries, and a request must not wait
    on that (api/v1/tags.py learned the same). A wake-up that is lost costs
    little: a run nobody takes is closed as stopped, and the night's pass
    takes whatever a review session asked for."""
    threading.Thread(
        target=_send, args=(run_id, trigger, after), name="face-recheck-wake", daemon=True
    ).start()


async def learned(db: AsyncSession) -> None:
    """What the People API calls after a name, a merge or confirmations."""
    if await ask_after_review(db):
        wake(trigger="review", after=HOLD + timedelta(seconds=10))


async def _busy_by_day() -> bool:
    """Is the vision queue still working through new footage?"""
    from framefound.scanner.__main__ import _queue_busy

    return await _queue_busy("vision")


async def run(
    factory: async_sessionmaker[AsyncSession],
    data_dir: Path,
    *,
    run_id: uuid.UUID | None = None,
    trigger: str = "button",
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    busy: Callable[[], Awaitable[bool]] = _busy_by_day,
    age_reader: AgeReader | None = None,
) -> uuid.UUID | None:
    """One turn of the worker. Returns the run it worked on, if any.

    - With a `run_id` (the button, or the ops command): a run in `queued`
      is reported, or applied when `apply_requested` is set.
    - `trigger="review"`: the held run, once its hold has passed and the
      vision queue is idle. A busy queue leaves it for the night.
    - `trigger="overnight"`: a pass whatever the day asked for.
    """
    from framefound.media.maps_store import load_face_config

    async with factory() as db:
        config = await load_face_config(db)
        if not config.active:
            return None
        moment = now()
        if run_id is not None:
            current = await db.get(FaceRecheckRun, run_id)
            if current is None or current.state != "queued":
                return None
        else:
            if await active_run(db, moment) is not None:
                return None
            held = (
                await db.execute(
                    select(FaceRecheckRun).where(FaceRecheckRun.state == "held").limit(1)
                )
            ).scalar_one_or_none()
            if trigger == "review":
                if held is None or _aware(held.not_before or moment) > moment:
                    return None  # nothing asked, or a later wake-up will come
                if await busy():
                    return None
                current = held
            else:
                current = held or FaceRecheckRun(trigger=trigger)
                current.trigger = trigger
                db.add(current)
            current.apply_requested = True
        automatic = current.trigger in ("review", "overnight")
        applying = current.apply_requested
        current.state = "applying" if applying else "reporting"
        current.started_at = moment
        current.updated_at = moment
        current.message = ""
        if current.before is None:
            current.before = await measures(db)
        await db.commit()
        the_id = current.id
        join_unreviewed = config.recheck_joins_unreviewed

    async def progress(phase: str, done: int, total: int) -> None:
        async with factory() as side:
            await side.execute(
                update(FaceRecheckRun)
                .where(FaceRecheckRun.id == the_id)
                .values(phase=phase, done=done, total=total, updated_at=now())
            )
            await side.commit()

    try:
        # Faces found before ages were read get one now, and each named
        # person's birth year is worked out again from them.
        if await fill_ages(factory, data_dir, reader=age_reader, progress=progress):
            from framefound.api.v1.people import _relearn

            async with factory() as db:
                for someone in (
                    (await db.execute(select(Person).where(Person.name != ""))).scalars().all()
                ):
                    await _relearn(db, someone)
        async with factory() as db:
            found = await plan(
                db,
                data_dir,
                join_unreviewed=join_unreviewed,
                use_looks=config.looks_per_person,
                progress=progress,
            )
            # Only a pass somebody asked for by hand sets small faces aside:
            # that cannot be undone from the review queue.
            sets_small = not automatic
            if applying:
                await apply(
                    db,
                    found,
                    the_id,
                    set_small_aside=sets_small,
                    untwin_confirmed=not automatic,
                    progress=progress,
                )
            if applying:
                # Groups have moved: say again which pairs may be one person.
                from framefound.ai import merge_suggestions

                await merge_suggestions.refresh(db)
            after = await measures(db) if applying else None
            await db.execute(
                update(FaceRecheckRun)
                .where(FaceRecheckRun.id == the_id)
                .values(
                    state="done" if applying else "reported",
                    applied=applying,
                    report=found.summary(sets_small_aside=sets_small),
                    after=after,
                    finished_at=now(),
                    updated_at=now(),
                    phase="",
                )
            )
            await db.commit()
        log.info(
            "faces.rechecked",
            run_id=str(the_id),
            trigger=trigger,
            applied=applying,
            considered=found.considered,
            joins=len(found.joins),
            suggestions=len(found.suggestions),
            grown=len(found.grows),
            new_groups=len(found.new_groups),
            small=len(found.small),
        )
    except Exception as err:
        async with factory() as db:
            await db.execute(
                update(FaceRecheckRun)
                .where(FaceRecheckRun.id == the_id)
                .values(
                    state="failed",
                    message=f"It stopped: {type(err).__name__}: {err}"[:500],
                    finished_at=now(),
                    updated_at=now(),
                )
            )
            await db.commit()
        log.exception("faces.recheck_failed", run_id=str(the_id))
        raise
    return the_id


async def regroup(db: AsyncSession, data_dir: Path) -> Plan:
    """Grouping alone, applied: loose faces into the unnamed groups that
    exist, then among themselves. What the scanner asks for."""
    found = await plan(db, data_dir, match_named=False, measure_small=False, tidy=False)
    await apply(db, found, None, set_small_aside=False)
    return found
