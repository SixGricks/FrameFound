"""`sort_plan` over MCP: a short report of where waiting files belong, for
a token that can only read, and nothing moved."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from test_mcp import _text, connect, env, serving  # noqa: F401  (env is a fixture)

from framefound.db.models import Asset, Library

pytest.importorskip("mcp.server.mcpserver")


async def _add(env: dict, paths: list[str]) -> None:  # noqa: F811
    async with env["factory"]() as db:
        library = (await db.execute(select(Library).where(Library.name == "Intel"))).scalar_one()
        for path in paths:
            db.add(
                Asset(
                    library_id=library.id,
                    relative_path=path,
                    filename=path.rpartition("/")[2],
                    extension="mp4",
                    media_type="video",
                    size_bytes=10,
                    mtime=datetime(2026, 12, 10, tzinfo=UTC),
                    camera_model="FC8482",
                    gps_lat=40.05,
                    gps_lon=-76.30,
                    captured_at=datetime(2026, 12, 10, 15, tzinfo=UTC),
                )
            )
        await db.commit()


async def test_a_reader_gets_the_plan_and_nothing_is_moved(env: dict) -> None:  # noqa: F811
    await _add(
        env,
        [
            "Jacobs Creek/2026/Drone/DJI_0001.MP4",
            "Jacobs Creek/2026/Drone/DJI_0002.MP4",
            "To Sort/DJI_0049.MP4",
            "To Sort/DJI_0050.MP4",
        ],
    )
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("sort_plan", {"library": "Intel"})

    assert not result.is_error, _text(result)
    said = _text(result)
    assert "2 waiting, a folder suggested for 2. Nothing was moved." in said
    assert "Jacobs Creek/2026/Drone: 2 file(s): DJI_0049.MP4, DJI_0050.MP4." in said
    async with env["factory"]() as db:
        paths = (await db.execute(select(Asset.relative_path))).scalars().all()
    assert "To Sort/DJI_0049.MP4" in paths


async def test_an_empty_hot_folder_says_so(env: dict) -> None:  # noqa: F811
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("sort_plan", {"library": "Intel"})

    assert "Nothing is waiting in To Sort of Intel." in _text(result)


async def test_no_library_named_lists_them(env: dict) -> None:  # noqa: F811
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("sort_plan", {"library": " "})

    assert result.is_error
    assert "Intel" in _text(result)
