"""Re-check faces: carry what was learned back to the whole catalogue.

Naming, confirming and merging already teach a person's reference face and
match bar (`_relearn` in api/v1/people.py). Until this pass nothing took
that back to the faces already found: only a newly detected face was
compared to named people, and grouping never looked at the groups it had
already made, so each scan could open another unnamed group for somebody
who already had five (roadmap, 2026-12-14).

One pass does four things, in this order:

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
    progress: Progress = _nothing,
) -> Plan:
    """Work out what a pass would change. Reads only.

    `match_named=False, measure_small=False` is grouping alone: what the
    scanner asks for when new faces have arrived.
    """
    import numpy as np

    out = Plan()
    out.looks = use_looks

    named = (
        await db.execute(
            select(Person.id, Person.name, Person.prototype, Person.threshold, Person.looks).where(
                Person.name != "", Person.prototype.is_not(None)
            )
        )
    ).all()
    out.names = {pid: name for pid, name, _, _, _ in named}
    unnamed_ids = select(Person.id).where(Person.name == "").scalar_subquery()

    # Faces that are nobody yet: loose, or in a group nobody has named.
    # `detected` only: a confirmed face is the operator's word, a refused
    # one is kept where it is so the refusal is remembered, and a small one
    # has been set aside already.
    nobody = (
        Face.embedding.is_not(None),
        Face.source == "detected",
        _reviewable(),
        or_(Face.person_id.is_(None), Face.person_id.in_(unnamed_ids)),
    )
    total = int(
        (await db.execute(select(func.count()).select_from(Face).where(*nobody))).scalar_one()
    )
    out.considered = total
    if total == 0:
        return out

    ids: list[uuid.UUID] = []
    group_of: list[uuid.UUID | None] = []
    frames: list[uuid.UUID] = []
    boxes: list[tuple[float, float]] = []
    paths: list[str | None] = []
    slots: list[tuple[uuid.UUID | None, str | None]] = []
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
        )
        .outerjoin(Frame, Frame.id == Face.frame_id)
        .where(*nobody)
        .order_by(Face.id)
        .limit(CHUNK * 4)
    )
    last: uuid.UUID | None = None
    while len(ids) < total:
        page = (await db.execute(columns if last is None else columns.where(Face.id > last))).all()
        if not page:
            break
        last = page[-1][0]
        for face_id, person_id, frame_id, embedding, box_w, box_h, s_person, s_state, path in page:
            vector = np.asarray(embedding, dtype="float32")
            if matrix.shape[1] == 0:
                matrix = np.zeros((total, vector.shape[0]), dtype="float32")
            if len(ids) >= total or vector.shape[0] != matrix.shape[1]:
                continue  # arrived since the count, or not a face vector
            matrix[len(ids)] = vector
            ids.append(face_id)
            group_of.append(person_id)
            frames.append(frame_id)
            boxes.append((float(box_w), float(box_h)))
            paths.append(path)
            slots.append((s_person, s_state))
        await progress("Reading faces", len(ids), total)
    count = len(ids)
    matrix = matrix[:count]
    out.considered = count
    await progress("Reading faces", count, count)

    # 1. Small faces. Measured against the frame as it is on disk.
    usable = np.ones(count, dtype=bool)
    if measure_small:
        wanted = sorted({p for p in paths if p})
        sizes: dict[str, tuple[int, int] | None] = {}
        for start in range(0, len(wanted), CHUNK * 4):
            part = wanted[start : start + CHUNK * 4]
            sizes.update(await asyncio.to_thread(_sizes, data_dir, part))
            await progress("Measuring faces", min(start + len(part), len(wanted)), len(wanted))
        for i in range(count):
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
    for holder, frame_id in await db.execute(
        select(Face.person_id, Face.frame_id).where(
            Face.person_id.is_not(None), Face.source.not_in(("rejected", SMALL))
        )
    ):
        if holder is not None:
            taken[holder].add(frame_id)

    joined: set[int] = set()
    if match_named and named:
        named_ids = [pid for pid, _, _, _, _ in named]
        # What each person is compared by: their looks, each with its own
        # bar, when that is on and they have them; else the one mean.
        person_refs = [
            people_lib.references(prototype, threshold, looks, use_looks)
            for _, _, prototype, threshold, looks in named
        ]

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

        # A face's score for a person is its likeness to their nearest look,
        # and the bar it must reach is that look's.
        scores = np.zeros((count, len(named_ids)), dtype="float32")
        bars = np.zeros((count, len(named_ids)), dtype="float32")
        for p, refs in enumerate(person_refs):
            if not refs:
                bars[:, p] = 2.0  # nothing to compare: nobody reaches it
                continue
            to_looks = matrix @ np.asarray([ref for ref, _ in refs], dtype="float32").T
            nearest = to_looks.argmax(axis=1)
            scores[:, p] = to_looks[np.arange(count), nearest]
            bars[:, p] = np.asarray([bar for _, bar in refs], dtype="float32")[nearest]
        floors = np.maximum(people_lib.DISCOVERY_FLOOR, bars - people_lib.DISCOVERY_MARGIN)
        lowest = float(floors.min())
        best = scores.max(axis=1)
        # Best match first, so the strongest face in a frame is the one a
        # person gets from it.
        order = [int(i) for i in np.argsort(-best) if usable[i] and best[i] >= lowest]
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
                if s_person == person and s_state == "rejected":
                    continue
                if person in refusing:
                    if key is None:
                        key = round_key(matrix[i])
                    if (person, key) in refused:
                        continue
                if join_unreviewed and score >= float(bars[i, p]):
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
        group = group_of[i]
        if group is not None and usable[i] and i not in joined:
            members[group].append(i)
    groups = [group for group, rows_in in members.items() if rows_in]
    loose = [i for i in range(count) if group_of[i] is None and usable[i] and i not in joined]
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
                if frames[i] in taken[group]:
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
        clusters.sort(key=lambda c: -len(c))
        out.new_groups = [
            [ids[i] for i in cluster]
            for cluster in clusters
            if len(cluster) >= people_lib.MIN_CLUSTER_SIZE
        ]
    await progress("Grouping", len(loose), len(loose))
    return out


async def apply(
    db: AsyncSession,
    found: Plan,
    run_id: uuid.UUID | None,
    *,
    set_small_aside: bool,
    progress: Progress = _nothing,
) -> None:
    """Write a plan. Guesses and suggestions carry `run_id`.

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
            mean = np.asarray([e for _, e in held], dtype="float32").mean(axis=0)
            norm = float(np.linalg.norm(mean))
            kept.prototype = [float(v) for v in (mean / norm if norm > 0 else mean)]
            if kept.cover_face_id not in {face_id for face_id, _ in held}:
                kept.cover_face_id = held[0][0]
        else:
            kept.cover_face_id = None
    await db.commit()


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
                await apply(db, found, the_id, set_small_aside=sets_small, progress=progress)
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
    found = await plan(db, data_dir, match_named=False, measure_small=False)
    await apply(db, found, None, set_small_aside=False)
    return found
