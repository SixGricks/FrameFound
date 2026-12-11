"""Find a catalogued file that is no longer at its path.

FOUNDATION STUB (migration 0037): the task shell calls `find_moved` when an
asset's file is not where the catalogue says. It finds nothing yet.
"""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from framefound.db.models import Asset, Library


async def find_moved(db: AsyncSession, asset: Asset, library: Library, root: Path) -> Path | None:
    """Where `asset`'s file is now, when it has moved inside the library:
    the row is re-bound to the new path (as the scanner's move detection
    does) and the new absolute path returned. None when it cannot be found.
    `root` is the library's root as this machine sees it."""
    return None
