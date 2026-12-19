"""A tag list for each library.

Tags are one list for the whole catalogue. A library can now keep its own
selection of them (`library_tags`), so golf-course footage is not offered
real-estate tags and the other way round. The rules:

- **A library with no list uses every tag.** Nothing changes for a library
  until somebody chooses.
- **The list limits suggestions, never the operator.** The learner, Claude's
  review and the Looker suggest only tags on the list. Tagging by hand, or
  saying yes to a suggestion, puts that tag on the library's list: it was
  just used there.
- **A new word a reviewer proposes for a picture joins that picture's
  library's list**, as a suggestion like any other.
- **Nothing is deleted or split.** One tag can be on several lists, and
  taking a tag off a list leaves every tag already on a picture alone,
  pending suggestions included.
"""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, LibraryTag


async def listed(db: AsyncSession, library_id: uuid.UUID) -> set[uuid.UUID] | None:
    """The library's tags, or None when it has no list and uses every tag."""
    rows = set(
        (await db.execute(select(LibraryTag.tag_id).where(LibraryTag.library_id == library_id)))
        .scalars()
        .all()
    )
    return rows or None


async def listed_for_asset(db: AsyncSession, asset_id: uuid.UUID) -> set[uuid.UUID] | None:
    library_id = (
        await db.execute(select(Asset.library_id).where(Asset.id == asset_id))
    ).scalar_one_or_none()
    return await listed(db, library_id) if library_id is not None else None


async def libraries_without(db: AsyncSession, tag_id: uuid.UUID) -> set[uuid.UUID]:
    """Libraries that have a list and left this tag off it: the tag is not
    suggested on anything in them."""
    with_list = set((await db.execute(select(LibraryTag.library_id).distinct())).scalars().all())
    having = set(
        (await db.execute(select(LibraryTag.library_id).where(LibraryTag.tag_id == tag_id)))
        .scalars()
        .all()
    )
    return with_list - having


async def used(db: AsyncSession, asset_id: uuid.UUID, tag_id: uuid.UUID) -> None:
    """A tag was just put on something by hand, said yes to, or proposed as
    a new word: where the asset's library keeps a list, the tag joins it.
    Added to the session; the caller commits."""
    library_id = (
        await db.execute(select(Asset.library_id).where(Asset.id == asset_id))
    ).scalar_one_or_none()
    if library_id is None:
        return
    have = await listed(db, library_id)
    if have is None or tag_id in have:
        return
    db.add(LibraryTag(library_id=library_id, tag_id=tag_id))
    await db.flush()


async def choose(db: AsyncSession, library_id: uuid.UUID, tag_ids: set[uuid.UUID] | None) -> None:
    """Set the library's list. None, or an empty set, goes back to every
    tag. Added to the session; the caller commits."""
    await db.execute(delete(LibraryTag).where(LibraryTag.library_id == library_id))
    for tag_id in sorted(tag_ids or (), key=str):
        db.add(LibraryTag(library_id=library_id, tag_id=tag_id))
    await db.flush()
