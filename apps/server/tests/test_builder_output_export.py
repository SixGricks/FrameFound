"""Who may have a timeline written into a library, and which folder names
are never made there (framefound/mcp/video.py, framefound/nle/output.py).

When the builders began writing their file, any token could make it: one
with only the `read` scope created folders and .xml files anywhere inside
any library, as often as it was called. Writing into a library now needs
the `export` scope ("Allow export" on the Security page). Three rules:

- `return_xml` and no `output_path`: the XML in the answer and no file,
  for any token (tests/test_builder_output.py).
- `output_path`: a file in the library, which needs Export; without it the
  call is refused before anything is built.
- Neither: with Export the library's output folder; without it
  FrameFound's own data folder, never a library.

And one rule for every token: a folder named like one of FrameFound's
storage markers, or starting with a dot, is never made. The scanner skips
the folder that holds such an entry and flags every file under it missing.
"""

import os
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_builder_output import _exporter, _said, _share, _tree
from test_mcp import connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_video import _video

from framefound.config import get_settings
from framefound.db.models import Asset, AuditLog, Cut, Library, Scan
from framefound.scanner.scan import run_scan
from framefound.storage.stores import STORE_MARKERS

NO_EXPORT = (
    "output_path writes the timeline into a library, and this token does not have Export. "
    'Nothing was built. Next: use a token made with "Allow export" ticked on the Security '
    "page; or call again without output_path to have the file kept in FrameFound's data "
    "folder; or pass return_xml=true to get the XML itself."
)


def _cut(video: str, **more: Any) -> dict[str, Any]:
    return {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}], **more}


def _selects(video: str, **more: Any) -> dict[str, Any]:
    return {"title": "Ledgerock", "moments": [{"id": video, "at_s": 30.5}], **more}


# --- who may write -------------------------------------------------------------


@pytest.mark.parametrize(
    "output_path", ["made by a read token", "2026/note.xml", "{root}/x", "/Volumes/Intel/y.xml"]
)
async def test_output_path_without_export_is_refused_before_anything_is_built(
    env: dict,  # noqa: F811
    output_path: str,
) -> None:
    """A token with only `read` could create folders and files anywhere in
    a library by naming them. It is refused, with the reason and the next
    step, before the cut is built: nothing on the share, nothing in the
    data folder, and no cut in history for a file that was never made."""
    root = await _share(env)
    video = str(await _video(env))
    before = _tree(root)
    asked = output_path.replace("{root}", str(root))
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        cut = await session.call_tool("build_rough_cut", _cut(video, output_path=asked))
        selects = await session.call_tool(
            "build_selects", _selects(video, output_path=asked, return_xml=True)
        )
    assert cut.is_error and selects.is_error
    assert cut.content[0].text == f"Error executing tool build_rough_cut: {NO_EXPORT}"
    assert selects.content[0].text == f"Error executing tool build_selects: {NO_EXPORT}"
    assert _tree(root) == before
    assert not (get_settings().data_dir / "outputs").exists()
    async with env["factory"]() as db:
        assert (await db.execute(select(Cut))).first() is None
        assert (
            await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written"))
        ).first() is None


async def test_without_export_the_file_is_kept_in_the_data_folder_and_the_answer_says_so(
    env: dict,  # noqa: F811
) -> None:
    """With no place named and no Export, the timeline is still written to
    a file and the answer is still short: the file is under FrameFound's
    own data folder, the library is not touched, and one sentence says how
    to have timelines put in the library instead."""
    root = await _share(env)
    video = str(await _video(env))
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        cut = await session.call_tool("build_rough_cut", _cut(video, profile="Mac Mini"))
        again = await session.call_tool("build_rough_cut", _cut(video, record=False))
        selects = await session.call_tool("build_selects", _selects(video))
    kept = get_settings().data_dir / "outputs" / "Intel"
    explained = (
        "That is FrameFound's data folder on the server, not the library, because this token "
        'does not have Export. With a token made with "Allow export" ticked on the Security '
        "page, timelines go to the library's output folder instead. return_xml=true gives "
        "the XML itself."
    )
    text = _said(cut)
    assert cut.structured_content is None and "<xmeml" not in text
    assert text.splitlines()[:4] == [
        "Rough cut 'Ledgerock 60': 1 cuts, 3.5s. Recorded in cut history.",
        "Sequence: 104 frames at 29.97 fps.",
        f"Written to {kept / 'Ledgerock 60.xml'}. {explained}",
        text.splitlines()[3],
    ]
    assert text.splitlines()[3].startswith("Cut id ")
    # Nothing here to import from the editing computer, so no line says to.
    assert "Import it" not in text and "\nOn " not in text
    assert (
        f"Written to {kept / 'Ledgerock 60 (2).xml'}. Ledgerock 60.xml was already there and "
        f"was left as it is; this one is Ledgerock 60 (2).xml. {explained}"
    ) in _said(again).splitlines()
    assert f"Written to {kept / 'Ledgerock selects.xml'}. {explained}" in _said(selects)
    assert "1 DJI_0042.MP4 30-33.25 at 30.5 | Ledgerock – Starting bid is ten." in _said(selects)
    assert (kept / "Ledgerock 60.xml").read_text(encoding="utf-8").startswith("<?xml")
    assert sorted(p.name for p in kept.iterdir()) == [
        "Ledgerock 60 (2).xml",
        "Ledgerock 60.xml",
        "Ledgerock selects.xml",
    ]
    assert _tree(root) == before
    async with env["factory"]() as db:
        rows = (
            (await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written")))
            .scalars()
            .all()
        )
    # Each file is written down with who made it, as one in a library is.
    assert [row.detail["fallback"] for row in rows] == [True, True, True]
    assert rows[0].detail["path"] == str(kept / "Ledgerock 60.xml")


async def test_with_export_the_same_calls_put_the_file_in_the_library(env: dict) -> None:  # noqa: F811
    """What Export buys: the same two calls write into the library, in its
    output folder and in the place that was named, and nothing goes to the
    data folder."""
    root = await _share(env)
    video = str(await _video(env))
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = _said(await session.call_tool("build_rough_cut", _cut(video)))
        selects = _said(
            await session.call_tool("build_selects", _selects(video, output_path="Thank-You 2026"))
        )
    assert f"Written to {root / '_framefound' / 'Ledgerock 60.xml'}" in cut.splitlines()
    assert f"Written to {root / 'Thank-You 2026' / 'Ledgerock selects.xml'}" in selects.splitlines()
    assert (root / "_framefound" / "Ledgerock 60.xml").is_file()
    assert (root / "Thank-You 2026" / "Ledgerock selects.xml").is_file()
    assert not (get_settings().data_dir / "outputs").exists()


# --- folder names FrameFound keeps for itself -----------------------------------------


async def _catalogued(env: dict, tmp_path: Path) -> tuple[Path, Library, str]:  # noqa: F811
    """A library whose files are really on disk and in the catalogue by a
    scan: nine clips in three folders, as the finding was reproduced."""
    root = tmp_path / "GELCO"
    for folder in ("Coatesville CC", "Whitford CC", "To Sort"):
        for number in range(3):
            clip = root / folder / f"MVI_{number}.MP4"
            clip.parent.mkdir(parents=True, exist_ok=True)
            clip.write_bytes(f"{folder} {number}".encode() * 64)
            os.utime(clip, (1_700_000_000, 1_700_000_000))
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path=str(root))
        db.add(library)
        await db.commit()
        assert await _scan(env, library) == (9, 0)
    async with env["factory"]() as db:
        clips = (
            (
                await db.execute(
                    select(Asset)
                    .where(Asset.library_id == library.id)
                    .order_by(Asset.relative_path)
                )
            )
            .scalars()
            .all()
        )
        for clip in clips:
            # What the probe would have filled in: enough to cut from.
            clip.duration_s, clip.fps, clip.width, clip.height = 60.0, 29.97, 3840, 2160
        await db.commit()
    return root, library, str(clips[0].id)


async def _scan(env: dict, library: Library) -> tuple[int, int]:  # noqa: F811
    """A whole-library scan: (files seen, files flagged missing)."""
    async with env["factory"]() as db:
        scan = Scan(library_id=library.id, status="pending")
        db.add(scan)
        await db.commit()
        await run_scan(db, scan, library, lambda _id: None)
        assert scan.status == "completed", scan.error
        return scan.files_seen, scan.files_missing


@pytest.mark.parametrize("name", [*sorted(STORE_MARKERS), ".hidden"])
@pytest.mark.parametrize("above", ["", "Coatesville CC/"])
async def test_a_folder_named_like_framefounds_storage_is_never_made(
    env: dict,  # noqa: F811
    tmp_path: Path,
    name: str,
    above: str,
) -> None:
    """One builder call naming `.framefound-incoming` made a folder the
    scanner takes for FrameFound's own storage: the next scan skipped
    everything beside it and flagged a whole library missing. Both builders
    refuse such a name, and any name starting with a dot, at the root and
    below it, even for a token with Export; nothing is made, no cut is
    recorded, and a scan afterwards still sees every file."""
    root, library, clip = await _catalogued(env, tmp_path)
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        answers = [
            await session.call_tool(
                "build_rough_cut",
                {
                    "title": "note",
                    "cuts": [{"id": clip, "in_s": 0.0, "out_s": 2.0}],
                    "output_path": f"{above}{name}{tail}",
                },
            )
            for tail in ("/note.xml", "", "/deeper")
        ]
        answers.append(
            await session.call_tool(
                "build_selects",
                {
                    "title": "note",
                    "moments": [{"id": clip, "in_s": 0.0, "out_s": 2.0}],
                    "output_path": f"{root}/{above}{name}/note.xml",
                },
            )
        )
    for refused in answers:
        assert refused.is_error, refused.content
        text = refused.content[0].text
        assert (
            f"'{name}' is a name FrameFound keeps for its own storage (the scanner skips a "
            "folder that holds one, and names starting with a dot are hidden), so nothing was "
            "written. Pass a folder whose name does not start with a dot, or leave output_path "
            "out for the library's output folder."
        ) in text
    assert _tree(root) == before
    assert not (get_settings().data_dir / "outputs").exists()
    async with env["factory"]() as db:
        assert (await db.execute(select(Cut))).first() is None
    assert await _scan(env, library) == (9, 0)


async def test_a_stored_output_folder_of_such_a_name_is_not_made_either(
    env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The default folder comes from the library's stored setting, which
    may have been saved before the name was refused there. It is checked
    again at the moment of writing: the folder is not made, the timeline is
    kept in the data folder, and the answer says why and what to change."""
    root, library, clip = await _catalogued(env, tmp_path)
    async with env["factory"]() as db:
        stored = await db.get(Library, library.id)
        assert stored is not None
        stored.output_folder = "Projects/.framefound-incoming"
        await db.commit()
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_rough_cut",
                {"title": "note", "cuts": [{"id": clip, "in_s": 0.0, "out_s": 2.0}]},
            )
        )
    kept = get_settings().data_dir / "outputs" / "GELCO" / "note.xml"
    assert kept.read_text(encoding="utf-8").startswith("<?xml")
    assert (
        f"Could not write to {root}/Projects/.framefound-incoming: .framefound-incoming is a "
        "name FrameFound keeps for its own storage, and the scanner would skip every file "
        f"beside it. The timeline is kept on the FrameFound server instead, at {kept}. Next: "
        "change the library's output folder on the Libraries page to a name that does not "
        "start with a dot, or pass output_path, then build it again; or call again with "
        "return_xml=true to get the XML itself."
    ) in text.splitlines()
    assert _tree(root) == before
    assert await _scan(env, library) == (9, 0)
