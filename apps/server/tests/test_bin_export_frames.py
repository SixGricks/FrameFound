"""The two bin exports (the web's and the Premiere panel's) hand the FCP7
writer what the catalogue knows about a clip's frames.

Both build their clips by hand from the asset row. Until 2026-12 neither
passed the container's frame count, so a bin said DJI_0027 held the 5745
frames its duration comes to when the file holds 5746; and the clip
declared the file's own 59.94, which Premiere reads at double length. The
writer's side of this is test_fcp7_high_frame_rate.py; this is the hand-off.
"""

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession
from test_scan import db  # noqa: F401 - fixture

from framefound.api.v1 import panel, tags
from framefound.db.models import Asset, Library

NOBODY = cast(Any, None)  # neither export reads its user; the route checks it


async def _dji_0027(db: AsyncSession) -> Asset:  # noqa: F811
    library = Library(name="GELCO", root_path="/media/gelco")
    db.add(library)
    await db.flush()
    asset = Asset(
        library_id=library.id,
        relative_path="Coatesville CC/2026/Drone/DJI_0027.MP4",
        filename="DJI_0027.MP4",
        extension="mp4",
        media_type="video",
        fps=59.94,
        duration_s=95.862433,
        frame_count=5746,
        width=3840,
        height=2160,
        size_bytes=10_000,
        mtime=datetime(2026, 12, 10, 14, 0, tzinfo=UTC),
        availability="online",
    )
    db.add(asset)
    await db.commit()
    return asset


def _clip(xml: str) -> ET.Element:
    clip = ET.fromstring(xml).find("bin/children/clip")  # noqa: S314 - our own output
    assert clip is not None
    return clip


def _says(clip: ET.Element) -> dict[str, str | None]:
    return {
        "clip rate": clip.findtext("rate/timebase"),
        "clip frames": clip.findtext("duration"),
        "file rate": clip.findtext("file/rate/timebase"),
        "file frames": clip.findtext("file/duration"),
    }


EXPECTED = {"clip rate": "30", "clip frames": "2873", "file rate": "60", "file frames": "5746"}


async def test_the_web_bin_export_carries_the_counted_frames(db: AsyncSession) -> None:  # noqa: F811
    asset = await _dji_0027(db)
    answer = await tags.export_fcp7(tags.ExportRequest(asset_ids=[asset.id]), NOBODY, db)
    assert _says(_clip(bytes(answer.body).decode("utf-8"))) == EXPECTED


async def test_the_panel_bin_export_carries_the_counted_frames(db: AsyncSession) -> None:  # noqa: F811
    asset = await _dji_0027(db)
    answer = await panel.export_fcp7(panel.ExportRequest(asset_ids=[asset.id]), NOBODY, db)
    assert answer["clips"] == 1
    assert _says(_clip(answer["xml"])) == EXPECTED
