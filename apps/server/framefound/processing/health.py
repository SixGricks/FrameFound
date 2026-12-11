"""Stage health: is a processing stage failing on everything it is given?

FOUNDATION STUB (migration 0037): `stage_alerts` reports nothing yet.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class StageAlert:
    """One stage that is failing, with the error grouped and what to do."""

    stage: str  # the task name jobs carry: "transcribe_asset", "extract_metadata", ...
    failed: int  # failed jobs in the window looked at
    of: int  # jobs in that window that finished either way
    in_a_row: int  # consecutive failures up to the most recent job
    error: str  # the commonest error message, numbers and paths taken out
    fix: str | None  # what to do about it, where that is known
    since: datetime | None  # the first failure of the current run


async def stage_alerts(db: AsyncSession, *, now: datetime | None = None) -> list[StageAlert]:
    """Stages whose recent jobs failed several in a row, or mostly."""
    return []


def alert_lines(alerts: list[StageAlert]) -> list[str]:
    """One short line per alert, for the MCP tools."""
    return []
