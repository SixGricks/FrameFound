"""When a file was shot, in UTC: which of a file's times to believe, and in
which zone (ADR-0025).

FOUNDATION STUB (migration 0037): the metadata stage calls `apply` after it
has copied the probed fields onto the asset. It does nothing yet, so capture
times are stored exactly as before.
"""

from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from framefound.db.models import Asset, Library


def check_zone(name: str) -> str:
    """`name` as an IANA zone name this machine knows, or "" for none.
    Raises ValueError naming the zone when it is not one."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, OSError) as err:
        raise ValueError(
            f"{cleaned!r} is not a time zone name; use one like America/New_York"
        ) from err
    return cleaned


def check_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """A library's `capture_time_rules`, checked and tidied. Raises
    ValueError saying what is wrong. FOUNDATION STUB: accepts any dict."""
    return dict(rules)


def apply(asset: Asset, library: Library, fields: dict[str, Any]) -> None:
    """Set `captured_at`, `captured_wall` and `captured_rule` on `asset`
    from what the probe read (`fields`) and the library's capture-time
    settings (`time_zone`, `capture_time_rules`)."""
    return None
