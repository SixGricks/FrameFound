"""Tags: what the operator says a thing is, and what the system learned from it.

Every write here is training data. Adding a tag teaches the prototype;
accepting a suggestion confirms it; rejecting one is negative evidence that
stops it being offered again. So each of those actions re-runs the learner —
the point of the feature is that correcting it makes it better, immediately
and visibly.
"""

import queue
import re
import threading
import uuid
from datetime import datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.ai.tagging import slugify
from framefound.auth.deps import CurrentUser, DbDep, require_admin
from framefound.db.models import Asset, AssetTag, Library, Look, Tag, catalogued
from framefound.media import tag_vocabulary

log = structlog.get_logger()

router = APIRouter(prefix="/tags", tags=["tags"])


class TagOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    example_count: int
    asset_count: int
    pending_count: int
    threshold: float | None
    threshold_reason: str
    learned_at: datetime | None
    suggest_enabled: bool


class AssetTagOut(BaseModel):
    tag_id: uuid.UUID
    name: str
    slug: str
    source: str
    confidence: float | None


class AddTagRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class TagDecision(BaseModel):
    accept: bool


# The most assets one bulk answer may name. A tag's queue holds at most a
# few hundred (MAX_PENDING_PER_TAG plus arrivals), so this is never the
# thing that stops a real review — only a runaway client.
MAX_BULK_DECISIONS = 500


class BulkDecision(BaseModel):
    """Many answers about one tag at once: the assets that are it, and the
    assets that are not. Either list may be empty, not both."""

    accept: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_BULK_DECISIONS)
    reject: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_BULK_DECISIONS)


class BulkDecisionResult(BaseModel):
    accepted: int
    rejected: int
    # Named but not waiting for an answer: answered elsewhere in the
    # meantime (another tab, the asset page, Claude in chat), or never a
    # suggestion of this tag. Left exactly as they were.
    skipped: int
    # Which ones changed: the assets, for answers about one tag; the tags,
    # for answers about one picture. An Undo built from these puts back
    # only what this request did, never an answer someone else gave.
    accepted_ids: list[uuid.UUID] = Field(default_factory=list)
    rejected_ids: list[uuid.UUID] = Field(default_factory=list)


# The most assets one bulk tagging may name: a page of Browse is far under
# this, and "everything shown" on a long search is still within it.
MAX_BULK_TAGGED = 500


class BulkTagRequest(BaseModel):
    """One tag put on, or taken off, many assets at once."""

    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BULK_TAGGED)
    name: str = Field(min_length=1, max_length=120)
    # False puts the tag on; true takes it off.
    remove: bool = False


class BulkTagResult(BaseModel):
    tag_id: uuid.UUID
    name: str
    slug: str
    # Assets whose tag changed: now tagged, or no longer.
    changed: int
    # Assets that were already as asked: tagged before, or never tagged.
    already: int
    # Ids that are no asset any more (deleted since the page was drawn).
    missing: int


class PendingSuggestion(BaseModel):
    asset_id: uuid.UUID
    filename: str
    media_type: str
    confidence: float | None
    # Who suggested it: clip (the learner), claude (the API reviewer), mcp
    # (Claude through the connector) or local (a model on this Mac). The
    # operator judges them alike, but deserves to know which second opinion
    # they are weighing.
    origin: str = "clip"
    # A local model's suggestion on a clip: the moment it is about, so the
    # page opens the clip there. Null for a photograph and for every other
    # origin.
    at_ms: int | None = None
    # The local model that suggested it, by its repository's last part
    # ("gemma-4-e4b-it-4bit"); null for every other origin.
    model: str | None = None
    # Made up by the demonstration; the page says so.
    demo: bool = False


class AnsweredRow(BaseModel):
    """A picture somebody has answered for a tag: yes, or no."""

    asset_id: uuid.UUID
    filename: str
    media_type: str
    # "yes" for a tag put on by hand or a suggestion confirmed; "no" for a
    # suggestion refused or a tag taken off.
    answer: str
    # False for a tag put on by hand that was never a suggestion.
    suggested: bool
    origin: str | None = None


class ChangeAnswers(BaseModel):
    """A new answer for pictures already answered: Undo, and "change my
    answer". `to` is "waiting" (ask again), "yes" or "no"."""

    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BULK_DECISIONS)
    to: str = Field(pattern="^(waiting|yes|no)$")


class ChangeAnswersResult(BaseModel):
    changed: int
    # Named but not changed: still waiting, already as asked, or not there.
    skipped: int


class RenameTag(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class MergeTag(BaseModel):
    # The tag that is kept; the one in the address is folded into it.
    into: uuid.UUID


class MergeResult(BaseModel):
    into: uuid.UUID
    name: str
    # Pictures whose answer or suggestion moved to the kept tag.
    moved: int
    # Pictures both tags were on, where the kept tag's own row stayed.
    already: int


async def _counts(db: DbDep) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, int]]:
    """Confirmed and pending counts per tag, in two queries rather than 2N."""
    confirmed = {
        tag_id: count
        for tag_id, count in (
            await db.execute(
                select(AssetTag.tag_id, func.count())
                .where(AssetTag.source.in_(("manual", "confirmed")))
                .group_by(AssetTag.tag_id)
            )
        ).all()
    }
    pending = {
        tag_id: count
        for tag_id, count in (
            await db.execute(
                select(AssetTag.tag_id, func.count())
                .where(AssetTag.source == "suggested")
                .group_by(AssetTag.tag_id)
            )
        ).all()
    }
    return confirmed, pending


def _tag_out(tag: Tag, confirmed: int, pending: int) -> TagOut:
    return TagOut(
        id=tag.id,
        name=tag.name,
        slug=tag.slug,
        example_count=tag.example_count,
        asset_count=confirmed,
        pending_count=pending,
        threshold=tag.threshold,
        threshold_reason=tag.threshold_reason,
        learned_at=tag.learned_at,
        suggest_enabled=tag.suggest_enabled,
    )


@router.get("", response_model=list[TagOut])
async def list_tags(_user: CurrentUser, db: DbDep) -> list[TagOut]:
    tags = (await db.execute(select(Tag).order_by(Tag.name))).scalars().all()
    confirmed, pending = await _counts(db)
    return [_tag_out(tag, confirmed.get(tag.id, 0), pending.get(tag.id, 0)) for tag in tags]


class TagSuggestion(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    asset_count: int
    exact: bool


# Declared before `/{tag_id}/...` so "suggest" is never parsed as a tag id.
@router.get("/suggest", response_model=list[TagSuggestion])
async def suggest_tags(
    _user: CurrentUser,
    db: DbDep,
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=8, ge=1, le=25),
) -> list[TagSuggestion]:
    """Existing tags matching what is being typed.

    Tags are matched by slug, so "Power Broom", "power broom" and "power-broom"
    are one tag rather than three. Without this the operator cannot see that
    until after they have created the duplicate — and by then the learned
    prototype is split across both, so each one matches worse than the single
    tag would have.

    Prefix matches rank above contains-matches, and the most-used tags first
    within each tier: the tag you want is usually the one you already use.
    """
    term = q.strip().lower()
    if not term:
        return []

    # Every match, then ranked here. A LIMIT without an ORDER BY kept an
    # arbitrary subset, so an exact match could be cut before ranking saw
    # it; the tag table is small enough to rank whole.
    tags = (
        (
            await db.execute(
                select(Tag).where(
                    func.lower(Tag.name).contains(term) | Tag.slug.contains(slugify(term))
                )
            )
        )
        .scalars()
        .all()
    )
    if not tags:
        return []

    confirmed, _pending = await _counts(db)

    def rank(tag: Tag) -> tuple[int, int, str]:
        lowered = tag.name.lower()
        tier = 0 if lowered == term else (1 if lowered.startswith(term) else 2)
        return (tier, -confirmed.get(tag.id, 0), lowered)

    return [
        TagSuggestion(
            id=tag.id,
            name=tag.name,
            slug=tag.slug,
            asset_count=confirmed.get(tag.id, 0),
            exact=tag.name.lower() == term,
        )
        for tag in sorted(tags, key=rank)[:limit]
    ]


# The learner is handed to the queue from a thread of its own. Celery's
# publish blocks: with the broker unreachable it retries the connection for
# about 5.5 s before giving up, and called inside these async handlers that
# held the operator's "Saving…" on every Y press — and the whole event loop
# with it, so every other request on the server waited too. Every edit is
# committed before `_relearn` is called, so nothing the operator sees depends
# on the enqueue finishing.
_relearn_lock = threading.Lock()
_relearn_waiting: set[str] = set()
_relearn_jobs: queue.SimpleQueue[str] = queue.SimpleQueue()
_relearn_thread: threading.Thread | None = None


def _enqueue_learner(tag_id: str) -> None:
    """Publish one learner pass. Runs on the enqueue thread, never a request."""
    try:
        from framefound.processing.tag_tasks import learn_tag

        learn_tag.delay(tag_id)
    except Exception as err:
        log.warning("tagging.enqueue_failed", tag_id=tag_id, error=str(err))


def _enqueue_forever() -> None:
    while True:
        tag_id = _relearn_jobs.get()
        with _relearn_lock:
            # Off the waiting list before publishing, not after: once the pass
            # is sent a worker may read the tag at any moment, so an edit made
            # during the publish needs a pass of its own.
            _relearn_waiting.discard(tag_id)
        _enqueue_learner(tag_id)


def _relearn(tag_id: uuid.UUID) -> None:
    """Queue the learner and return at once. A queue that is down must not
    fail the operator's edit, nor make them wait for it — the tag is saved
    either way, and the next edit will pick it up.

    Ten quick answers about one tag while the queue is slow send one pass,
    not ten: a pass still waiting to be sent reads the tag when it runs, so
    it already covers every answer committed before it."""
    global _relearn_thread
    key = str(tag_id)
    with _relearn_lock:
        if key in _relearn_waiting:
            return
        _relearn_waiting.add(key)
        _relearn_jobs.put(key)
        if _relearn_thread is None or not _relearn_thread.is_alive():
            # A daemon: a pass still unsent at shutdown is dropped rather than
            # holding the server open; the next edit queues the tag again.
            _relearn_thread = threading.Thread(
                target=_enqueue_forever, name="tag-relearn-enqueue", daemon=True
            )
            _relearn_thread.start()


@router.get("/assets/{asset_id}", response_model=list[AssetTagOut])
async def tags_for_asset(asset_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> list[AssetTagOut]:
    rows = (
        await db.execute(
            select(AssetTag, Tag)
            .join(Tag, Tag.id == AssetTag.tag_id)
            .where(AssetTag.asset_id == asset_id, AssetTag.source != "rejected")
            # Confirmed first, then the strongest suggestions.
            .order_by(AssetTag.source == "suggested", AssetTag.confidence.desc().nullslast())
        )
    ).all()
    return [
        AssetTagOut(
            tag_id=tag.id,
            name=tag.name,
            slug=tag.slug,
            source=link.source,
            confidence=link.confidence,
        )
        for link, tag in rows
    ]


@router.post("/assets/{asset_id}", response_model=list[AssetTagOut], status_code=201)
async def add_tag_to_asset(
    asset_id: uuid.UUID, body: AddTagRequest, user: CurrentUser, db: DbDep
) -> list[AssetTagOut]:
    """Tag an asset by name, creating the tag if it is new.

    This is the action the whole feature turns on: the operator says what a
    thing is, and the system goes and finds more of it.
    """
    asset = await db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="No such asset")

    slug = slugify(body.name)
    if not slug:
        raise HTTPException(status_code=400, detail="That tag name has no usable characters")

    tag = (await db.execute(select(Tag).where(Tag.slug == slug))).scalar_one_or_none()
    if tag is None:
        tag = Tag(name=body.name.strip(), slug=slug)
        db.add(tag)
        await db.flush()

    link = (
        await db.execute(
            select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag.id)
        )
    ).scalar_one_or_none()
    if link is None:
        db.add(AssetTag(asset_id=asset_id, tag_id=tag.id, source="manual", created_by=user.id))
    else:
        # Applying a tag by hand overrides a suggestion or a past rejection —
        # the operator is the authority, and this is now a positive example.
        link.source = "manual"
        link.confidence = None
        link.created_by = user.id
    # Used here by hand, so it is one of this library's tags.
    await tag_vocabulary.used(db, asset_id, tag.id)
    await db.commit()
    _relearn(tag.id)
    return await tags_for_asset(asset_id, user, db)


@router.delete("/assets/{asset_id}/{tag_id}", status_code=204)
async def remove_tag_from_asset(
    asset_id: uuid.UUID, tag_id: uuid.UUID, _user: CurrentUser, db: DbDep
) -> None:
    """Remove a tag. Recorded as a rejection, not a deletion.

    Deleting the row would let the same suggestion come back on the next run.
    Keeping it as `rejected` is both a memory and a negative example, which is
    what makes the threshold tighten instead of drifting.
    """
    link = (
        await db.execute(
            select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag_id)
        )
    ).scalar_one_or_none()
    if link is None:
        return
    link.source = "rejected"
    link.confidence = None
    await db.commit()
    _relearn(tag_id)


async def tag_many(
    db: AsyncSession,
    asset_ids: list[uuid.UUID],
    name: str,
    remove: bool,
    user_id: uuid.UUID | None,
) -> BulkTagResult:
    """Put one tag on many assets, or take it off them, in one transaction,
    then re-learn the tag once.

    The same rules as tagging one asset at a time. Putting a tag on by hand
    overrides a suggestion or a past rejection, because the operator is the
    authority. Taking one off is recorded as a rejection, not a deletion, so
    the same suggestion does not come back. What differs is the cost: forty
    assets tagged one by one queued forty passes over the library.
    """
    slug = slugify(name)
    if not slug:
        raise ValueError("That tag name has no usable characters")
    wanted = set(asset_ids)
    found = set((await db.execute(select(Asset.id).where(Asset.id.in_(wanted)))).scalars().all())
    missing = len(wanted) - len(found)

    tag = (await db.execute(select(Tag).where(Tag.slug == slug))).scalar_one_or_none()
    if tag is None:
        if remove:
            # Nothing can carry a tag that does not exist; and taking a tag
            # off must never be what creates it.
            raise LookupError(f"There is no tag called {name.strip()}")
        if not found:
            raise LookupError("None of those assets exist any more")
        tag = Tag(name=name.strip(), slug=slug)
        db.add(tag)
        await db.flush()

    links = {
        link.asset_id: link
        for link in (
            await db.execute(
                select(AssetTag).where(AssetTag.tag_id == tag.id, AssetTag.asset_id.in_(found))
            )
        )
        .scalars()
        .all()
    }
    changed = 0
    for asset_id in found:
        link = links.get(asset_id)
        if remove:
            # Never tagged and never suggested: nothing to take off, and no
            # rejection is invented for it.
            if link is None or link.source == "rejected":
                continue
            link.source = "rejected"
            link.confidence = None
            link.created_by = user_id
        elif link is None:
            db.add(AssetTag(asset_id=asset_id, tag_id=tag.id, source="manual", created_by=user_id))
        elif link.source in ("manual", "confirmed"):
            continue
        else:
            link.source = "manual"
            link.confidence = None
            link.created_by = user_id
        changed += 1
    result = BulkTagResult(
        tag_id=tag.id,
        name=tag.name,
        slug=tag.slug,
        changed=changed,
        already=len(found) - changed,
        missing=missing,
    )
    await db.commit()
    if changed:
        _relearn(result.tag_id)
    log.info(
        "tagging.bulk_tagged",
        tag_id=str(result.tag_id),
        remove=remove,
        changed=changed,
        already=result.already,
        missing=missing,
    )
    return result


@router.post("/bulk", response_model=BulkTagResult)
async def tag_assets_in_bulk(body: BulkTagRequest, user: CurrentUser, db: DbDep) -> BulkTagResult:
    """Put one tag on many assets at once, or take it off them (a selection
    on Browse or Search). The tag is re-learned once."""
    try:
        return await tag_many(db, body.asset_ids, body.name, body.remove, user.id)
    except LookupError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@router.post("/assets/{asset_id}/{tag_id}/decide", response_model=list[AssetTagOut])
async def decide_suggestion(
    asset_id: uuid.UUID, tag_id: uuid.UUID, body: TagDecision, user: CurrentUser, db: DbDep
) -> list[AssetTagOut]:
    """Accept or reject a suggested tag. Both answers teach."""
    link = (
        await db.execute(
            select(AssetTag).where(AssetTag.asset_id == asset_id, AssetTag.tag_id == tag_id)
        )
    ).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=404, detail="No such suggestion")
    link.source = "confirmed" if body.accept else "rejected"
    link.created_by = user.id
    if not body.accept:
        link.confidence = None
    else:
        await tag_vocabulary.used(db, asset_id, tag_id)
    await db.commit()
    _relearn(tag_id)
    return await tags_for_asset(asset_id, user, db)


async def decide_many(
    db: AsyncSession,
    tag_id: uuid.UUID,
    accept: list[uuid.UUID],
    reject: list[uuid.UUID],
    user_id: uuid.UUID | None,
) -> BulkDecisionResult:
    """Answer many suggestions of one tag in one transaction, then re-learn
    the tag once.

    Shared by the Tags page and the MCP connector. Answering one at a time
    queued a full re-learn per answer — and a re-learn now scores the whole
    library — so sixty answers were sixty library passes for one decision's
    worth of change.

    Only rows still waiting (`source == "suggested"`) change. Anything the
    operator already settled — a manual tag, a yes, a no — is left alone even
    if a stale page names it, because a bulk click must never overturn a
    decision someone made one at a time.
    """
    both = set(accept) & set(reject)
    if both:
        raise ValueError(f"{len(both)} item(s) are in both lists; answer each once")
    if not accept and not reject:
        raise ValueError("Nothing to decide: give assets to accept or reject")
    if await db.get(Tag, tag_id) is None:
        raise LookupError("No such tag")

    named = len(set(accept) | set(reject))

    async def settle(ids: list[uuid.UUID], **values: object) -> list[uuid.UUID]:
        """One conditional UPDATE: the "still waiting" check and the write are
        the same statement. Reading the rows first and writing them by id
        let an answer committed in between (the asset page, another tab,
        Claude) be overwritten; under READ COMMITTED Postgres re-checks this
        WHERE after any row lock it waits on, so a row settled meanwhile is
        simply not matched — and counted as skipped."""
        if not ids:
            return []
        result = await db.execute(
            update(AssetTag)
            .where(
                AssetTag.tag_id == tag_id,
                AssetTag.asset_id.in_(ids),
                AssetTag.source == "suggested",
            )
            .values(created_by=user_id, **values)
            .returning(AssetTag.asset_id)
            .execution_options(synchronize_session=False)
        )
        return [row[0] for row in result.all()]

    accepted_ids = await settle(list(set(accept)), source="confirmed")
    if accepted_ids:
        # Said yes to here, so it is one of these libraries' tags.
        for asset_id in set(accept):
            await tag_vocabulary.used(db, asset_id, tag_id)
    rejected_ids = await settle(list(set(reject)), source="rejected", confidence=None)
    accepted, rejected = len(accepted_ids), len(rejected_ids)
    await db.commit()
    if accepted or rejected:
        _relearn(tag_id)
    skipped = named - accepted - rejected
    log.info(
        "tagging.bulk_decided",
        tag_id=str(tag_id),
        accepted=accepted,
        rejected=rejected,
        skipped=skipped,
    )
    return BulkDecisionResult(
        accepted=accepted,
        rejected=rejected,
        skipped=skipped,
        accepted_ids=accepted_ids,
        rejected_ids=rejected_ids,
    )


@router.post("/{tag_id}/decide", response_model=BulkDecisionResult)
async def decide_suggestions_in_bulk(
    tag_id: uuid.UUID, body: BulkDecision, user: CurrentUser, db: DbDep
) -> BulkDecisionResult:
    """Answer many of one tag's suggestions at once (the Tags page's bulk
    review). Both answers teach; the tag is re-learned once."""
    try:
        return await decide_many(db, tag_id, body.accept, body.reject, user.id)
    except LookupError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    except ValueError as err:
        raise HTTPException(status_code=422, detail=str(err)) from err


@router.get("/{tag_id}/pending", response_model=list[PendingSuggestion])
async def pending_for_tag(
    tag_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    limit: int = Query(default=60, ge=1, le=200),
) -> list[PendingSuggestion]:
    """Suggestions awaiting judgement, strongest first — a review queue.

    A local model's suggestion carries the look that made it (one outer
    join): which model said it, whether the demonstration made it up, and
    the moment of the clip it is about."""
    rows = (
        await db.execute(
            select(AssetTag, Asset, Look.model, Look.demo)
            .join(Asset, Asset.id == AssetTag.asset_id)
            .outerjoin(Look, Look.id == AssetTag.look_id)
            .where(AssetTag.tag_id == tag_id, AssetTag.source == "suggested", catalogued())
            .order_by(AssetTag.confidence.desc().nullslast())
            .limit(limit)
        )
    ).all()
    return [
        PendingSuggestion(
            asset_id=asset.id,
            filename=asset.filename,
            media_type=asset.media_type,
            confidence=link.confidence,
            origin=link.origin or "clip",
            at_ms=link.at_ms,
            model=(repo.rpartition("/")[2] or repo) if repo else None,
            demo=bool(demo),
        )
        for link, asset, repo, demo in rows
    ]


# What an answered row's `source` reads as, and what each new answer writes.
_ANSWERED = ("manual", "confirmed", "rejected")
_WRITES = {"waiting": "suggested", "yes": "confirmed", "no": "rejected"}


@router.get("/{tag_id}/answered", response_model=list[AnsweredRow])
async def answered_for_tag(
    tag_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    answer: str | None = Query(default=None, pattern="^(yes|no)$"),
    limit: int = Query(default=120, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[AnsweredRow]:
    """What has been answered for a tag: where a wrong No is found again.

    Latest tagged or suggested first. The row does not record when it was
    answered, so that is the nearest order there is. `offset` reads further
    back, a page at a time: without it a tag with more answers than one page
    kept its older ones out of reach."""
    wanted = (
        ("rejected",)
        if answer == "no"
        else ("manual", "confirmed")
        if answer == "yes"
        else _ANSWERED
    )
    rows = (
        await db.execute(
            select(AssetTag, Asset)
            .join(Asset, Asset.id == AssetTag.asset_id)
            .where(AssetTag.tag_id == tag_id, AssetTag.source.in_(wanted), catalogued())
            .order_by(AssetTag.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [
        AnsweredRow(
            asset_id=asset.id,
            filename=asset.filename,
            media_type=asset.media_type,
            answer="no" if link.source == "rejected" else "yes",
            suggested=link.origin is not None or link.source == "confirmed",
            origin=link.origin,
        )
        for link, asset in rows
    ]


async def change_answers(
    db: AsyncSession,
    tag_id: uuid.UUID,
    asset_ids: list[uuid.UUID],
    to: str,
    user_id: uuid.UUID | None,
) -> ChangeAnswersResult:
    """Give pictures already answered for a tag a new answer, in one
    transaction, and re-learn the tag once.

    Undo is `to="waiting"`: the pictures go back into the review queue. The
    Answered list changes a Yes to a No and back. Only rows somebody has
    answered change: one still waiting is the review's to answer, and a
    picture the tag was never on is not given one. A row sent back to waiting
    keeps whatever confidence it still has; a refusal forgot its own, so it
    sorts last in the queue.
    """
    if await db.get(Tag, tag_id) is None:
        raise LookupError("No such tag")
    writes = _WRITES[to]
    named = set(asset_ids)
    values: dict[str, object] = {"source": writes, "created_by": user_id}
    if to == "no":
        values["confidence"] = None
    result = await db.execute(
        update(AssetTag)
        .where(
            AssetTag.tag_id == tag_id,
            AssetTag.asset_id.in_(named),
            AssetTag.source.in_(_ANSWERED),
            AssetTag.source != writes,
            # A tag put on by hand already reads as yes.
            *([AssetTag.source != "manual"] if to == "yes" else []),
        )
        .values(**values)
        .returning(AssetTag.asset_id)
        .execution_options(synchronize_session=False)
    )
    changed = len(result.all())
    await db.commit()
    if changed:
        _relearn(tag_id)
    log.info("tagging.answers_changed", tag_id=str(tag_id), to=to, changed=changed)
    return ChangeAnswersResult(changed=changed, skipped=len(named) - changed)


@router.post("/{tag_id}/answers", response_model=ChangeAnswersResult)
async def change_answers_for_tag(
    tag_id: uuid.UUID, body: ChangeAnswers, user: CurrentUser, db: DbDep
) -> ChangeAnswersResult:
    """Undo answers, or change them (the review's Undo, a tag's Answered
    list, and the asset page's Undo after taking a tag off)."""
    try:
        return await change_answers(db, tag_id, body.asset_ids, body.to, user.id)
    except LookupError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err


# --- housekeeping: rename, merge, delete ------------------------------------

# What a row says, weakest first: a merge never lets a guess replace an answer.
_WEIGHT = {"suggested": 0, "rejected": 1, "confirmed": 2, "manual": 2}


@router.patch("/{tag_id}", response_model=TagOut)
async def rename_tag(tag_id: uuid.UUID, body: RenameTag, _user: CurrentUser, db: DbDep) -> TagOut:
    """Give a tag another name. Its pictures, answers and what it has learned
    stay; it is re-learned, because a tag's own words are part of how it is
    matched. A name another tag already has is refused: that is a merge."""
    tag = await db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="No such tag")
    name = body.name.strip()
    slug = slugify(name)
    if not slug:
        raise HTTPException(status_code=400, detail="That tag name has no usable characters")
    other = (
        await db.execute(
            select(Tag).where(
                Tag.id != tag_id, (Tag.slug == slug) | (func.lower(Tag.name) == name.lower())
            )
        )
    ).scalar_one_or_none()
    if other is not None:
        raise HTTPException(
            status_code=409,
            detail=f"There is already a tag called {other.name}. Merge into it instead.",
        )
    changed = tag.name != name
    tag.name = name
    tag.slug = slug
    await db.commit()
    if changed:
        _relearn(tag_id)
    confirmed, pending = await _counts(db)
    return _tag_out(tag, confirmed.get(tag.id, 0), pending.get(tag.id, 0))


@router.post("/{tag_id}/merge", response_model=MergeResult)
async def merge_tag(
    tag_id: uuid.UUID, body: MergeTag, _user: CurrentUser, db: DbDep
) -> MergeResult:
    """Fold one tag into another: its examples, refusals and waiting
    suggestions move to the kept tag, the folded tag is deleted, and the kept
    tag is re-learned once.

    Where a picture has a row under both, the kept tag's own answer stays; a
    folded answer replaces only a guess (a suggestion still waiting)."""
    if body.into == tag_id:
        raise HTTPException(status_code=400, detail="A tag cannot be merged into itself")
    gone = await db.get(Tag, tag_id)
    kept = await db.get(Tag, body.into)
    if gone is None or kept is None:
        raise HTTPException(status_code=404, detail="No such tag")

    theirs = (await db.execute(select(AssetTag).where(AssetTag.tag_id == tag_id))).scalars().all()
    ours = {
        link.asset_id: link
        for link in (await db.execute(select(AssetTag).where(AssetTag.tag_id == kept.id)))
        .scalars()
        .all()
    }
    moved = already = 0
    for link in theirs:
        mine = ours.get(link.asset_id)
        if mine is None:
            link.tag_id = kept.id
            moved += 1
        elif (
            _WEIGHT.get(link.source, 0) > _WEIGHT.get(mine.source, 0) and mine.source == "suggested"
        ):
            mine.source = link.source
            mine.confidence = link.confidence
            mine.created_by = link.created_by
            await db.delete(link)
            moved += 1
        else:
            await db.delete(link)
            already += 1
    await db.flush()
    result = MergeResult(into=kept.id, name=kept.name, moved=moved, already=already)
    # The rows are moved or gone; only the tag itself is left to delete.
    await db.execute(sa_delete(Tag).where(Tag.id == tag_id))
    await db.commit()
    _relearn(result.into)
    log.info("tagging.merged", gone=str(tag_id), into=str(result.into), moved=moved)
    return result


@router.delete("/{tag_id}", status_code=204)
async def delete_tag(tag_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> None:
    """Delete a tag and everything said about it: the pictures lose it, and
    its refusals and waiting suggestions go too. The pictures themselves are
    not touched."""
    tag = await db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="No such tag")
    await db.execute(sa_delete(AssetTag).where(AssetTag.tag_id == tag_id))
    await db.execute(sa_delete(Tag).where(Tag.id == tag_id))
    await db.commit()
    log.info("tagging.deleted", tag_id=str(tag_id))


# --- a second opinion from Claude, under the budget -----------------------
#
# Declared before `/{tag_id}/relearn` so "review" is never parsed as a tag id.


# --- review by picture: every tag suggested for one picture, together -------
#
# The queue above is one tag at a time. A reviewer's proposals read the other
# way round (this picture: fairway, bunker, mower), and so does "what did the
# model say about Tuesday's shoot", so the same waiting rows are also served
# grouped by picture, in folder order, with filters for who suggested them
# and where the pictures are.

_ORIGINS = ("clip", "claude", "mcp", "local")
# Pictures looked at to list the folders and count the queue. Past this the
# counts are "at least", and the page says so.
_PICTURE_SCAN = 5000


class PictureSuggestion(BaseModel):
    tag_id: uuid.UUID
    name: str
    slug: str
    confidence: float | None
    origin: str = "clip"
    at_ms: int | None = None
    model: str | None = None
    demo: bool = False


class PictureToReview(BaseModel):
    asset_id: uuid.UUID
    filename: str
    media_type: str
    library_id: uuid.UUID
    # The folder inside its library; "" at the library's top.
    folder: str
    suggestions: list[PictureSuggestion]


class PictureQueue(BaseModel):
    pictures: list[PictureToReview]
    # Pictures with something waiting under these filters, shown or not.
    total: int
    # True when there are more than were looked at: `total` is a floor.
    more: bool = False
    # Waiting suggestions by who made them, for this library and folder
    # whatever `origin` asks, so the filter can say what each choice holds.
    origins: dict[str, int]
    # Folders (of this library, or all) that hold a picture with something
    # waiting, for the folder filter.
    folders: list[str]


class PictureDecision(BaseModel):
    accept: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    reject: list[uuid.UUID] = Field(default_factory=list, max_length=200)


def _origin_is(origin: str) -> Any:
    """Rows older than migration 0025 have no origin: they were the learner's."""
    if origin == "clip":
        return or_(AssetTag.origin == "clip", AssetTag.origin.is_(None))
    return AssetTag.origin == origin


def _folder_of(relative_path: str) -> str:
    return relative_path.replace("\\", "/").rpartition("/")[0]


def _like_prefix(text: str) -> str:
    """`text` as a LIKE pattern that matches only itself."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/review/pictures", response_model=PictureQueue)
async def pictures_to_review(
    _user: CurrentUser,
    db: DbDep,
    origin: str | None = Query(default=None),
    library_id: uuid.UUID | None = None,
    folder: str | None = Query(default=None, max_length=2048),
    limit: int = Query(default=100, ge=1, le=300),
) -> PictureQueue:
    """Pictures with suggestions waiting, in folder order, each with every
    tag suggested for it. A folder takes in the folders under it."""
    if origin is not None and origin not in _ORIGINS:
        raise HTTPException(status_code=422, detail=f"origin is one of {', '.join(_ORIGINS)}")
    wanted = (folder or "").replace("\\", "/").strip("/")

    where = [AssetTag.source == "suggested", catalogued()]
    if library_id is not None:
        where.append(Asset.library_id == library_id)
    by_origin = [_origin_is(origin)] if origin else []
    # A folder is a prefix of the path, so the database can do the narrowing.
    in_folder = (
        [Asset.relative_path.like(_like_prefix(wanted) + "/%", escape="\\")] if wanted else []
    )

    # The pictures that have anything waiting, in folder order: the page to
    # show, and one more to know whether the list stops there.
    def waiting(*extra: Any) -> Any:
        return (
            select(Asset.id, Asset.library_id, Asset.relative_path)
            .where(
                catalogued(),
                *([Asset.library_id == library_id] if library_id is not None else []),
                *extra,
                select(AssetTag.id)
                .where(AssetTag.asset_id == Asset.id, AssetTag.source == "suggested", *by_origin)
                .exists(),
            )
            .order_by(Asset.library_id, Asset.relative_path)
        )

    page = (await db.execute(waiting(*in_folder).limit(limit))).all()

    # How many there are. The count stops at `_PICTURE_SCAN` pictures: past
    # that it is "or more".
    counted = (
        await db.execute(
            select(func.count()).select_from(
                select(AssetTag.asset_id)
                .join(Asset, Asset.id == AssetTag.asset_id)
                .where(*where, *by_origin, *in_folder)
                .distinct()
                .limit(_PICTURE_SCAN + 1)
                .subquery()
            )
        )
    ).scalar_one()
    more = counted > _PICTURE_SCAN
    total = min(counted, _PICTURE_SCAN)

    # Which folders hold them, whatever folder is being looked at, so another
    # can be picked. Read from the same number of pictures at most.
    paths = (
        await db.execute(
            select(Asset.relative_path)
            .join(AssetTag, AssetTag.asset_id == Asset.id)
            .where(*where, *by_origin)
            .distinct()
            .limit(_PICTURE_SCAN)
        )
    ).scalars()
    folders = sorted({_folder_of(path) for path in paths} - {""})

    # Who suggested what, here, whatever source is being looked at.
    origins: dict[str, int] = {}
    for who, count in (
        await db.execute(
            select(AssetTag.origin, func.count())
            .join(Asset, Asset.id == AssetTag.asset_id)
            .where(*where, *in_folder)
            .group_by(AssetTag.origin)
        )
    ).all():
        origins[who or "clip"] = origins.get(who or "clip", 0) + count

    by_asset: dict[uuid.UUID, list[PictureSuggestion]] = {}
    assets: dict[uuid.UUID, Asset] = {}
    if page:
        ids = [row[0] for row in page]
        rows = (
            await db.execute(
                select(AssetTag, Tag, Asset, Look.model, Look.demo)
                .join(Tag, Tag.id == AssetTag.tag_id)
                .join(Asset, Asset.id == AssetTag.asset_id)
                .outerjoin(Look, Look.id == AssetTag.look_id)
                .where(
                    AssetTag.asset_id.in_(ids),
                    AssetTag.source == "suggested",
                    *([_origin_is(origin)] if origin else []),
                )
                .order_by(AssetTag.confidence.desc().nullslast(), Tag.name)
            )
        ).all()
        for link, tag, asset, repo, demo in rows:
            assets[asset.id] = asset
            by_asset.setdefault(asset.id, []).append(
                PictureSuggestion(
                    tag_id=tag.id,
                    name=tag.name,
                    slug=tag.slug,
                    confidence=link.confidence,
                    origin=link.origin or "clip",
                    at_ms=link.at_ms,
                    model=(repo.rpartition("/")[2] or repo) if repo else None,
                    demo=bool(demo),
                )
            )
    return PictureQueue(
        pictures=[
            PictureToReview(
                asset_id=asset_id,
                filename=assets[asset_id].filename,
                media_type=assets[asset_id].media_type,
                library_id=lib,
                folder=_folder_of(path),
                suggestions=by_asset[asset_id],
            )
            for asset_id, lib, path in page
            if asset_id in by_asset
        ],
        total=total,
        more=more,
        origins=origins,
        folders=folders,
    )


@router.post("/review/pictures/{asset_id}", response_model=BulkDecisionResult)
async def decide_for_picture(
    asset_id: uuid.UUID, body: PictureDecision, user: CurrentUser, db: DbDep
) -> BulkDecisionResult:
    """Answer several tags suggested for one picture in one transaction.
    Each tag that changed re-learns once. As with the bulk review of one
    tag, only rows still waiting change: an answer given meanwhile stands."""
    both = set(body.accept) & set(body.reject)
    if both:
        raise HTTPException(
            status_code=422, detail=f"{len(both)} tag(s) are in both lists; answer each once"
        )
    if not body.accept and not body.reject:
        raise HTTPException(
            status_code=422, detail="Nothing to decide: give tags to accept or reject"
        )
    if await db.get(Asset, asset_id) is None:
        raise HTTPException(status_code=404, detail="No such asset")

    async def settle(ids: set[uuid.UUID], **values: object) -> list[uuid.UUID]:
        if not ids:
            return []
        result = await db.execute(
            update(AssetTag)
            .where(
                AssetTag.asset_id == asset_id,
                AssetTag.tag_id.in_(ids),
                AssetTag.source == "suggested",
            )
            .values(created_by=user.id, **values)
            .returning(AssetTag.tag_id)
            .execution_options(synchronize_session=False)
        )
        return [row[0] for row in result.all()]

    accepted = await settle(set(body.accept), source="confirmed")
    rejected = await settle(set(body.reject), source="rejected", confidence=None)
    await db.commit()
    for tag_id in [*accepted, *rejected]:
        _relearn(tag_id)
    named = len(set(body.accept) | set(body.reject))
    return BulkDecisionResult(
        accepted=len(accepted),
        rejected=len(rejected),
        skipped=named - len(accepted) - len(rejected),
        accepted_ids=accepted,
        rejected_ids=rejected,
    )


class ClaudeReviewState(BaseModel):
    state: str
    started_at: str
    finished_at: str
    requested: int
    reviewed: int
    suggested: int
    new_tags: int
    skipped: int
    failed: int
    spent_usd: float
    message: str


class ClaudeReviewStatus(BaseModel):
    configured: bool
    model: str
    budget_usd: float
    spent_this_month_usd: float
    spent_on_review_usd: float
    remaining_usd: float
    auto: bool
    batch: int
    untagged: int
    pending_from_claude: int
    last: ClaudeReviewState


class ClaudeReviewRequest(BaseModel):
    asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    # 0 = the configured batch size.
    limit: int = Field(default=0, ge=0, le=500)
    library_id: uuid.UUID | None = None


async def queue_claude_review(
    db: AsyncSession, asset_ids: list[uuid.UUID], limit: int, library_id: uuid.UUID | None = None
) -> tuple[int, str]:
    """Hand pictures to the reviewer. Refuses, with a reason, when there is
    no key, no budget left, a run already going, or nothing to review —
    each of which the caller (the page or Claude) should relay as it is.
    Shared by the endpoint below and the MCP connector."""
    from framefound.ai import spend, tag_review
    from framefound.media.maps_store import load_ai_edit_config, load_review_state

    config = await load_ai_edit_config(db)
    if not config.ready:
        raise ValueError("Reviewing with Claude needs an Anthropic key on the Security page")
    spent = await spend.spent_this_month(db)
    if spent >= config.monthly_budget_usd:
        raise ValueError(
            f"This month's AI budget is used up (${spent:.2f} of "
            f"${config.monthly_budget_usd:.2f}); raise it on the Security page to continue"
        )
    state = await load_review_state(db)
    if state.state == "running":
        raise ValueError("A review is already running — it will finish on its own")

    if asset_ids:
        chosen = asset_ids[:500]
    else:
        chosen = await tag_review.pick_untagged(db, limit or config.review_batch, library_id)
    if not chosen:
        return (
            0,
            "Nothing to review: every picture with a thumbnail has been tagged, answered, "
            "or already reviewed by Claude",
        )
    try:
        from framefound.processing.tag_review_tasks import review_tags_with_claude

        review_tags_with_claude.delay([str(asset_id) for asset_id in chosen])
    except Exception as err:  # queue down
        raise ValueError("The processing queue is not available right now") from err
    model = config.review_model or config.model
    return len(chosen), (
        f"{len(chosen)} picture{'' if len(chosen) == 1 else 's'} queued for {model}; "
        f"${config.monthly_budget_usd - spent:.2f} of this month's budget remains"
    )


@router.get("/review/claude", response_model=ClaudeReviewStatus)
async def claude_review_status(_user: CurrentUser, db: DbDep) -> ClaudeReviewStatus:
    """Where the reviewer stands: key, budget and what is left of it, how
    many pictures nobody has tagged, and what the last run did."""
    from framefound.ai import spend, tag_review
    from framefound.media.maps_store import load_ai_edit_config, load_review_state

    config = await load_ai_edit_config(db)
    spent = await spend.spent_this_month(db)
    on_review = await spend.spent_this_month(db, spend.TAG_REVIEW)
    pending = int(
        (
            await db.execute(
                select(func.count())
                .select_from(AssetTag)
                .where(AssetTag.source == "suggested", AssetTag.origin == "claude")
            )
        ).scalar_one()
    )
    state = await load_review_state(db)
    return ClaudeReviewStatus(
        configured=config.ready,
        model=config.review_model or config.model,
        budget_usd=config.monthly_budget_usd,
        spent_this_month_usd=round(spent, 4),
        spent_on_review_usd=round(on_review, 4),
        remaining_usd=round(max(0.0, config.monthly_budget_usd - spent), 4),
        auto=config.review_auto,
        batch=config.review_batch,
        untagged=await tag_review.count_untagged(db),
        pending_from_claude=pending,
        last=ClaudeReviewState(**state.__dict__),
    )


@router.post("/review/claude", status_code=202, dependencies=[require_admin])
async def start_claude_review(
    body: ClaudeReviewRequest, user: CurrentUser, db: DbDep
) -> dict[str, int | str]:
    """Send pictures to the Claude API for tag proposals, under the budget:
    the given assets, or the newest untagged ones. Suggestions land in the
    review queue marked "claude"; nothing is applied."""
    try:
        queued, message = await queue_claude_review(db, body.asset_ids, body.limit, body.library_id)
    except ValueError as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    log.info("tag_review.queued", queued=queued, by=str(user.id))
    return {"queued": queued, "message": message}


@router.post("/{tag_id}/relearn", status_code=202)
async def relearn_tag(tag_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> dict[str, str]:
    """Re-run learning by hand. Useful after new assets are embedded."""
    tag = await db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="No such tag")
    _relearn(tag_id)
    return {"status": "queued"}


class ExportRequest(BaseModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    name: str = Field(default="FrameFound results", max_length=120)
    # The workstation's path profile (Libraries page). Without one the bin
    # carries the server's /media/... paths and imports offline everywhere.
    profile: str = Field(default="", max_length=100)


@router.post("/export/fcp7")
async def export_fcp7(body: ExportRequest, _user: CurrentUser, db: DbDep) -> Response:
    """A search result set as FCP7 XML, importable by Premiere, Resolve or FCP.

    Deliberately not Premiere-specific: `.prproj` is undocumented, while FCP7
    XML is understood by every NLE the target users actually run. See ADR-0019.
    """
    from framefound.api.v1.panel import _profiles, _translate_for
    from framefound.nle.fcp7 import Clip, build_bin

    rows = (
        (
            await db.execute(
                select(Asset)
                .join(Library, Library.id == Asset.library_id)
                .where(Asset.id.in_(body.asset_ids), Asset.availability == "online", catalogued())
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise HTTPException(status_code=404, detail="None of those assets are available")

    libraries = {
        library.id: library for library in (await db.execute(select(Library))).scalars().all()
    }
    profiles = await _profiles(db, body.profile)
    clips = [
        Clip(
            name=asset.filename,
            # The workstation's path when the profile covers the library, as
            # the panel's export does; the server's otherwise, honestly.
            path=_translate_for(asset, profiles)
            or f"{libraries[asset.library_id].root_path}/{asset.relative_path}",
            duration_s=asset.duration_s,
            fps=asset.fps,
            width=asset.width,
            height=asset.height,
            has_audio=asset.audio_codec is not None or asset.media_type == "audio",
            frame_count=asset.frame_count,
        )
        for asset in rows
    ]
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", body.name).strip("-") or "framefound"
    return Response(
        content=build_bin(body.name, clips),
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{safe}.xml"'},
    )
