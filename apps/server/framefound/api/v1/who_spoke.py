"""Who is talking, on a clip's page (media/who_spoke.py).

Reading works out the offers and stores nothing. A name goes on a line
only when somebody signed in says so, the same people who may correct the
words of a transcript.
"""

import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from framefound.auth.deps import CurrentUser, DbDep
from framefound.db.models import Asset
from framefound.media import who_spoke

router = APIRouter(prefix="/assets", tags=["transcripts"])


class LineOut(BaseModel):
    segment_id: uuid.UUID
    start_ms: int
    # confirmed: somebody said so. offered: one named person was alone on
    # screen; nobody has answered. refused: the person on screen is not the
    # one talking. none: no answer and nothing to offer.
    state: str
    person_id: uuid.UUID | None = None
    name: str | None = None


class OnScreenOut(BaseModel):
    person_id: uuid.UUID
    name: str
    frames: int


class SpeakersOut(BaseModel):
    lines: list[LineOut]
    people: list[OnScreenOut]
    confirmed: int
    offered: int


class SayIn(BaseModel):
    # The person talking. Left out with `refused` false: take the answer off.
    person_id: uuid.UUID | None = None
    # The person on screen is not the one talking; do not offer again.
    refused: bool = False


class AcceptIn(BaseModel):
    person_id: uuid.UUID


class AcceptOut(SpeakersOut):
    accepted: int


async def _asset(db: DbDep, asset_id: uuid.UUID) -> Asset:
    asset = await db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "Item not found")
    return asset


async def _out(db: DbDep, asset: Asset) -> SpeakersOut:
    reading = await who_spoke.read(db, asset)
    return SpeakersOut(
        lines=[LineOut(**vars(line)) for line in reading.lines],
        people=[OnScreenOut(**vars(person)) for person in reading.people],
        confirmed=sum(1 for line in reading.lines if line.state == who_spoke.CONFIRMED),
        offered=sum(1 for line in reading.lines if line.state == who_spoke.OFFERED),
    )


@router.get("/{asset_id}/transcript/speakers", response_model=SpeakersOut)
async def speakers(asset_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> SpeakersOut:
    """Who said each line: the names somebody confirmed, and the names
    offered because one named person was alone on screen."""
    return await _out(db, await _asset(db, asset_id))


@router.put("/{asset_id}/transcript/segments/{segment_id}/speaker", response_model=SpeakersOut)
async def say(
    asset_id: uuid.UUID, segment_id: uuid.UUID, body: SayIn, _user: CurrentUser, db: DbDep
) -> SpeakersOut:
    """Name who said one line, say the person on screen did not, or take
    the answer off again."""
    asset = await _asset(db, asset_id)
    try:
        if body.person_id is not None:
            await who_spoke.say(db, asset, segment_id, body.person_id)
        elif body.refused:
            await who_spoke.refuse(db, asset, segment_id)
        else:
            await who_spoke.clear(db, asset, segment_id)
    except who_spoke.CannotSay as err:
        raise HTTPException(422, str(err)) from err
    return await _out(db, asset)


@router.post("/{asset_id}/transcript/speakers/accept", response_model=AcceptOut)
async def accept(asset_id: uuid.UUID, body: AcceptIn, _user: CurrentUser, db: DbDep) -> AcceptOut:
    """Yes to every line of this clip offered to one person."""
    asset = await _asset(db, asset_id)
    try:
        accepted = await who_spoke.accept_offers(db, asset, body.person_id)
    except who_spoke.CannotSay as err:
        raise HTTPException(422, str(err)) from err
    return AcceptOut(accepted=accepted, **(await _out(db, asset)).model_dump())
