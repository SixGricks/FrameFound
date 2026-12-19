"""`render_cut` over MCP: the first call starts a render, the next says
how far it is, and a cut that cannot be rendered is refused by name."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_cut_render import _pattern
from test_mcp import _text, connect, env, serving  # noqa: F401  (env is a fixture)

from framefound.config import get_settings
from framefound.db.models import Asset, Cut, CutPiece, Library
from framefound.media import cut_render
from framefound.processing import shots as shot_paths

pytest.importorskip("mcp.server.mcpserver")
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


async def _cut(env: dict, proxy: bool) -> dict:  # noqa: F811
    data_dir = Path(get_settings().data_dir)
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path=str(data_dir))
        db.add(library)
        await db.flush()
        clip = Asset(
            library_id=library.id,
            relative_path="MVI_5249.MP4",
            filename="MVI_5249.MP4",
            extension="mp4",
            media_type="video",
            size_bytes=10,
            mtime=datetime(2026, 12, 10, tzinfo=UTC),
            duration_s=4.0,
        )
        cut = Cut(title="GELCO 30", piece_count=1, duration_s=3.0)
        db.add_all([clip, cut])
        await db.flush()
        db.add(
            CutPiece(
                cut_id=cut.id,
                position=0,
                asset_id=clip.id,
                filename="MVI_5249.MP4",
                in_ms=0,
                out_ms=3_000,
            )
        )
        await db.commit()
        made = {"cut": cut.id, "clip": clip.id}
    if proxy:
        _pattern(shot_paths.proxy_path(data_dir, made["clip"]), 4)
    return made


@needs_ffmpeg
async def test_the_first_call_starts_a_render_and_the_next_reports_it(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = await _cut(env, proxy=True)
    woken: list = []
    monkeypatch.setattr(cut_render, "wake", woken.append)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        first = await session.call_tool("render_cut", {"cut": str(made["cut"]), "captions": True})
        second = await session.call_tool("render_cut", {"cut": str(made["cut"])})

        assert not first.is_error, _text(first)
        assert "waiting for the worker to render it with captions burned in" in _text(first)
        assert "1 piece(s), 3s" in _text(first)
        assert woken == [made["cut"]], "asked once; the second call only reads"
        assert "waiting for the worker" in _text(second)

        async with env["factory"]() as db:
            await cut_render.run(db, Path(get_settings().data_dir), made["cut"])
        done = await session.call_tool("render_cut", {"cut": str(made["cut"])})
        assert "is rendered: 3s, 1 piece(s) with captions burned in" in _text(done)
        assert "plays on the Cuts page" in _text(done)
        assert woken == [made["cut"]]

        await session.call_tool("render_cut", {"cut": str(made["cut"]), "again": True})
        assert len(woken) == 2, "`again` renders a finished preview afresh"


async def test_a_cut_with_no_search_copy_is_refused_by_name(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = await _cut(env, proxy=False)
    woken: list = []
    monkeypatch.setattr(cut_render, "wake", woken.append)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        result = await session.call_tool("render_cut", {"cut": str(made["cut"])})
        missing = await session.call_tool("render_cut", {"cut": "ffffffff"})

    assert result.is_error
    assert "Nothing was rendered." in _text(result) and "MVI_5249.MP4" in _text(result)
    assert woken == []
    assert missing.is_error and "No cut 'ffffffff'" in _text(missing)
