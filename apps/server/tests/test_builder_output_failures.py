"""What the builders do when the write goes wrong, or the place asked for
is not a plain folder (framefound/nle/output.py, framefound/mcp/video.py).

Each test here is a way a timeline was lost, left half-written under its
real name, or answered with words that did not help:

- a disk that fills while the file is written, or says so only when the
  file is closed, left a cut-off `Rough Cut v5.xml` on the share;
- a link that points at itself gave a bare tool error on Python 3.12;
- folder names were made as typed, so a PC could not open the path the
  answer gave, and a line break in a name split the answer;
- a profile with no folder for the library was still told to import the
  file.
"""

import errno
import os
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_builder_output import _exporter, _road_trip, _said, _share, _tree
from test_mcp import connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_video import _video

from framefound.config import get_settings
from framefound.db.models import Cut, Library, PathMapping
from framefound.nle import output
from framefound.scanner.paths import PathLoopError, PathValidationError, safe_join


def _cut(video: str, **more: Any) -> dict[str, Any]:
    return {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}], **more}


def _selects(video: str, **more: Any) -> dict[str, Any]:
    return {"title": "Ledgerock", "moments": [{"id": video, "at_s": 30.5}], **more}


def _line(text: str, start: str) -> str:
    [found] = [line for line in text.splitlines() if line.startswith(start)]
    return found


# --- a write that fails part-way ---------------------------------------------------


class _Failing:
    """A file that takes half of what it is given and then fails: at the
    write (a disk that is full) or only at the close (how a network share
    reports a full disk or a quota)."""

    def __init__(self, handle: Any, at: str, code: int) -> None:
        self.handle, self.at, self.code = handle, at, code

    def __enter__(self) -> "_Failing":
        return self

    def write(self, text: str) -> int:
        self.handle.write(text[: len(text) // 2])
        self.handle.flush()
        if self.at == "write":
            raise OSError(self.code, os.strerror(self.code))
        return len(text)

    def flush(self) -> None:
        self.handle.flush()

    def fileno(self) -> int:
        return int(self.handle.fileno())

    def __exit__(self, *exc: object) -> None:
        self.handle.close()
        if self.at == "close" and exc[0] is None:
            raise OSError(self.code, os.strerror(self.code))


def _fail_under(monkeypatch: pytest.MonkeyPatch, root: Path, at: str, code: int) -> None:
    """Every file opened for writing under `root` fails as `_Failing`
    does; files anywhere else (the data folder) are written as usual."""

    def opened(path: Any, *args: Any, **kwargs: Any) -> Any:
        handle = open(path, *args, **kwargs)  # noqa: SIM115 - handed to the caller
        return _Failing(handle, at, code) if root in Path(path).parents else handle

    monkeypatch.setattr(output, "open", opened, raising=False)


@pytest.mark.parametrize(
    ("at", "code"),
    [("write", errno.ENOSPC), ("close", errno.EDQUOT), ("close", errno.ENOSPC)],
)
async def test_a_write_that_fails_part_way_leaves_no_xml_on_the_share(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    at: str,
    code: int,
) -> None:
    """A disk that filled during the write left a cut-off file under the
    real name, and each retry added an empty ` (2)`, ` (3)`. A share that
    reports the full disk only at the close left the half file and did not
    even say so. Now the name holds a whole file or no file: nothing ending
    .xml is left in the folder (nor the temporary file), the whole timeline
    is in the data folder, and the next step is the one for a full disk."""
    root = await _share(env)
    video = str(await _video(env))
    _fail_under(monkeypatch, root, at, code)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        first = _said(await session.call_tool("build_rough_cut", _cut(video)))
        second = _said(await session.call_tool("build_rough_cut", _cut(video, record=False)))
        selects = _said(await session.call_tool("build_selects", _selects(video)))
    assert list((root / "_framefound").iterdir()) == []
    kept = get_settings().data_dir / "outputs" / "Intel"
    assert sorted(p.name for p in kept.iterdir()) == [
        "Ledgerock 60 (2).xml",
        "Ledgerock 60.xml",
        "Ledgerock selects.xml",
    ]
    for name in ("Ledgerock 60.xml", "Ledgerock 60 (2).xml", "Ledgerock selects.xml"):
        assert (kept / name).read_text(encoding="utf-8").rstrip().endswith("</xmeml>")
    assert _line(first, "Could not write") == (
        f"Could not write to {root}/_framefound: the disk is full (the unfinished file was "
        "removed). The timeline is kept on the FrameFound server instead, at "
        f"{kept / 'Ledgerock 60.xml'}. Next: free some space on that share, or pass an "
        "output_path in another library, then build it again; or call again with "
        "return_xml=true to get the XML itself."
    )
    assert "the disk is full (the unfinished file was removed)" in second
    assert "Next: free some space on that share" in selects


async def test_a_half_file_that_cannot_be_removed_is_named_in_the_answer(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the share will not let the unfinished file be taken away again
    (it has just dropped, or went read-only), the answer names what is
    still there, so nobody takes it for the timeline."""
    root = await _share(env)
    video = str(await _video(env))
    _fail_under(monkeypatch, root, "write", errno.EIO)
    removing = os.unlink

    def refuse(path: Any, *args: Any, **kwargs: Any) -> None:
        if root in Path(path).parents:
            raise OSError(errno.EIO, "Input/output error")
        removing(path, *args, **kwargs)

    monkeypatch.setattr(output.os, "unlink", refuse)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(await session.call_tool("build_rough_cut", _cut(video)))
    monkeypatch.undo()
    left = sorted(root.joinpath("_framefound").iterdir())
    assert [p.name for p in left][1] == "Ledgerock 60.xml" and left[1].stat().st_size == 0
    assert left[0].name.startswith(".Ledgerock 60.") and left[0].name.endswith(".part")
    assert (
        f"Input/output error, and an unfinished file could not be removed: {left[0]}, {left[1]}."
        in _line(text, "Could not write")
    )
    assert (get_settings().data_dir / "outputs" / "Intel" / "Ledgerock 60.xml").is_file()


def test_only_the_files_this_call_made_are_ever_removed(tmp_path: Path) -> None:
    """Taking back a failed write removes the temporary file and the empty
    reservation, both made by the call itself. A name that holds anything
    is not the reservation any more and is left alone and reported."""
    part, reserved = tmp_path / ".cut.ab12.part", tmp_path / "cut.xml"
    part.write_text("half", encoding="utf-8")
    reserved.write_text("", encoding="utf-8")
    assert output._take_back(part, reserved) == ()
    assert list(tmp_path.iterdir()) == []

    reserved.write_text("somebody's timeline", encoding="utf-8")
    assert output._take_back(part, reserved) == (str(reserved),)
    assert reserved.read_text(encoding="utf-8") == "somebody's timeline"


def test_a_temporary_name_that_is_somebody_elses_is_not_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The temporary file has a random name, made with an exclusive create.
    If a file of that very name is there already it is not this call's, so
    the failed write leaves it alone, takes its own reservation away again,
    and the next free name is not tried on a folder that is misbehaving."""
    monkeypatch.setattr(output.secrets, "token_hex", lambda _n: "ab12cd34")
    theirs = tmp_path / ".cut.ab12cd34.part"
    theirs.write_text("not ours", encoding="utf-8")
    with pytest.raises(OSError, match="File exists") as failed:
        output._create(tmp_path, "cut.xml", "<xmeml/>")
    assert failed.value.left == ()  # type: ignore[attr-defined]
    assert [p.name for p in tmp_path.iterdir()] == [".cut.ab12cd34.part"]
    assert theirs.read_text(encoding="utf-8") == "not ours"


async def test_the_next_step_fits_what_went_wrong(
    env: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One next step ("make that folder writable") was given for a full
    disk, for a name with no free copy left and for a name too long, where
    it helps with none of them."""
    root = await _share(env)
    video = str(await _video(env))
    monkeypatch.setattr(output, "MAX_COPIES", 2)
    (root / "_framefound").mkdir()
    for taken in ("Ledgerock 60.xml", "Ledgerock 60 (2).xml"):
        (root / "_framefound" / taken).write_text("the editor's own", encoding="utf-8")
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(await session.call_tool("build_rough_cut", _cut(video)))
    assert (
        f"Could not write to {root}/_framefound: there are already 2 files named like "
        "Ledgerock 60.xml. The timeline is kept on the FrameFound server instead"
    ) in text
    assert "Next: pass output_path with another file name, then build it again" in text
    assert (root / "_framefound" / "Ledgerock 60.xml").read_text() == "the editor's own"

    long = OSError(errno.ENAMETOOLONG, "File name too long")
    assert output._why(long) == "a name in that path is too long for the disk"
    assert output._next(long) == "pass output_path with a shorter folder name"
    assert output._next(OSError(errno.EROFS, "Read-only file system")) == (
        "make that folder writable by FrameFound, or pass another output_path"
    )
    assert output._next(PermissionError(errno.EACCES, "Permission denied")) == (
        "make that folder writable by FrameFound, or pass another output_path"
    )


# --- a link that points at itself ------------------------------------------------------


def test_a_link_that_points_at_itself_is_a_refused_path_not_a_crash(tmp_path: Path) -> None:
    """Python 3.12 raises RuntimeError when it resolves such a link, which
    no caller of `safe_join` expects. It is a path that cannot be used, so
    it is refused the way a path that leaves the library is; on 3.13, which
    resolves it without complaint, the output writer's own check finds it."""
    root = tmp_path / "lib"
    root.mkdir()
    os.symlink("loop", root / "loop")
    try:
        safe_join(root, "loop/x")
    except PathValidationError as exc:  # Python 3.12 and older
        assert isinstance(exc, PathLoopError)
        assert str(exc) == "Path holds a link that points at itself"
    with pytest.raises(PathLoopError, match="points at itself"):
        output._inside(root, "loop/x")
    assert safe_join(root, "plain/x") == root.resolve() / "plain" / "x"
    with pytest.raises(PathValidationError, match="escapes"):
        safe_join(root, "../elsewhere")


async def test_an_output_folder_that_is_a_link_to_itself_keeps_the_cut_and_says_why(
    env: dict,  # noqa: F811
) -> None:
    """`_framefound -> _framefound`, a broken alias on the NAS. The call
    answered "Error executing tool" with no reason, after the cut was in
    history. It now keeps the timeline in the data folder and says what is
    wrong with the folder and what to do, for both builders."""
    root = await _share(env)
    video = str(await _video(env))
    os.symlink("_framefound", root / "_framefound")
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = _said(await session.call_tool("build_rough_cut", _cut(video)))
        selects = _said(await session.call_tool("build_selects", _selects(video)))
    kept = get_settings().data_dir / "outputs" / "Intel"
    assert _line(cut, "Could not write") == (
        f"Could not write to {root}/_framefound: a link in that path points at itself. The "
        f"timeline is kept on the FrameFound server instead, at {kept / 'Ledgerock 60.xml'}. "
        "Next: remove or repair that link on the share, or pass another output_path, then "
        "build it again; or call again with return_xml=true to get the XML itself."
    )
    assert "a link in that path points at itself" in _line(selects, "Could not write")
    assert (kept / "Ledgerock 60.xml").is_file() and (kept / "Ledgerock selects.xml").is_file()
    assert _tree(root) == before


async def test_an_output_path_through_such_a_link_is_refused_before_the_cut_is_built(
    env: dict,  # noqa: F811
) -> None:
    root = await _share(env)
    video = str(await _video(env))
    os.symlink("loop", root / "loop")
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = await session.call_tool("build_rough_cut", _cut(video, output_path="loop/x.xml"))
        selects = await session.call_tool("build_selects", _selects(video, output_path="loop"))
    for refused, asked in ((cut, "loop/x.xml"), (selects, "loop")):
        assert refused.is_error
        assert (
            f"'{asked}' holds a link that points at itself, so nothing was written. Pass a "
            f"folder that is really inside {root}, or leave output_path out."
        ) in refused.content[0].text
    assert _tree(root) == before
    assert not (get_settings().data_dir / "outputs").exists()
    async with env["factory"]() as db:
        assert (await db.execute(select(Cut))).first() is None


# --- folder names -------------------------------------------------------------------


async def test_a_new_folder_is_named_so_that_a_pc_can_open_it(env: dict) -> None:  # noqa: F811
    """Only the file's name was made safe; the folders were made as typed.
    `Dec 10: "selects"?` cannot be opened on Windows, yet the answer gave
    a Y:\\ path through it. A folder that has to be made is now cleaned the
    way the file name is, and the answer says what it was named."""
    root = await _share(env)
    video = str(await _video(env))
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_selects",
                _selects(video, profile="DJ's PC", output_path='Dec 10: "selects"?/Cut: v6?.xml'),
            )
        )
        dotted = _said(
            await session.call_tool(
                "build_rough_cut", _cut(video, output_path="trailing dot. /v6: final/cut.xml")
            )
        )
    lines = text.splitlines()
    assert f"Written to {root}/Dec 10- -selects--/Cut- v6-.xml" in lines
    assert "On DJ's PC: Y:\\Dec 10- -selects--\\Cut- v6-.xml" in lines
    assert (
        "The folder 'Dec 10: \"selects\"?' is named 'Dec 10- -selects--': a share cannot hold "
        "it as typed."
    ) in lines
    assert f"Written to {root}/trailing dot/v6- final/cut.xml" in dotted.splitlines()
    assert (
        "The folder 'trailing dot. ' is named 'trailing dot': a share cannot hold it as typed. "
        "The folder 'v6: final' is named 'v6- final': a share cannot hold it as typed."
    ) in dotted.splitlines()
    assert sorted(p.name for p in root.iterdir() if p.name != "2026") == [
        "Dec 10- -selects--",
        "trailing dot",
    ]
    assert (root / "trailing dot" / "v6- final" / "cut.xml").is_file()


async def test_a_folder_that_is_already_there_is_used_as_it_is_spelled(env: dict) -> None:  # noqa: F811
    """A folder on the share is the editor's, whatever its name: it is
    written into as it is, not into a tidied twin beside it."""
    root = await _share(env)
    video = str(await _video(env))
    (root / "Cuts: finals").mkdir()
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_rough_cut", _cut(video, output_path="Cuts: finals/Day 1?")
            )
        )
    assert f"Written to {root}/Cuts: finals/Day 1-/Ledgerock 60.xml" in text.splitlines()
    assert "The folder 'Day 1?' is named 'Day 1-': a share cannot hold it as typed." in text
    assert sorted(p.name for p in root.iterdir()) == ["2026", "Cuts: finals"]


@pytest.mark.parametrize(
    ("output_path", "reason"),
    [
        (
            "line\nbreak/cut.xml",
            "The folder name 'line\\nbreak' holds a line break, a tab or another character no "
            "folder name can, so nothing was written. Pass output_path without it.",
        ),
        ("2026/tab\there", "The folder name 'tab\\there' holds a line break, a tab"),
        (
            "COM1/cut.xml",
            "'COM1' is a name Windows keeps for a device, so a PC could not open the folder; "
            "nothing was written. Pass another folder name.",
        ),
        (
            "Projects/COM1.xml",
            "'COM1.xml' is a name Windows keeps for a device, so a PC could not open the file; "
            "nothing was written. Pass another name, such as 'Rough Cut v5.xml'.",
        ),
        ("Projects/nul.XML", "'nul.xml' is a name Windows keeps for a device"),
        (
            "Projects/ . /x.xml",
            "The folder name ' . ' has nothing in it a share can keep, so nothing was written. "
            "Pass a plain folder name.",
        ),
    ],
)
async def test_a_folder_name_no_share_can_hold_is_refused_on_one_line(
    env: dict,  # noqa: F811
    output_path: str,
    reason: str,
) -> None:
    """A line break in a folder name was made into the folder and split
    the answer's path over two lines; COM1 was made although no PC can
    open it. These are refused, before anything is built, in one line that
    gives the reason and what to pass."""
    root = await _share(env)
    video = str(await _video(env))
    before = _tree(root)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = await session.call_tool("build_rough_cut", _cut(video, output_path=output_path))
        selects = await session.call_tool("build_selects", _selects(video, output_path=output_path))
    for refused in (cut, selects):
        assert refused.is_error
        assert reason in refused.content[0].text
        assert "\n" not in refused.content[0].text and "\t" not in refused.content[0].text
    assert _tree(root) == before
    async with env["factory"]() as db:
        assert (await db.execute(select(Cut))).first() is None


def test_a_colon_in_a_folder_name_is_not_taken_for_a_drive() -> None:
    """`v6: final` was read as a Windows drive path, because a colon is
    among its first three characters, and refused as "not inside a
    library". A drive is a letter, a colon and a slash."""
    assert not output._absolute("v6: final")
    assert not output._absolute("C: final/x")
    assert output._absolute("C:\\Users\\DJ") and output._absolute("y:/Thank-You 2026")
    assert output._absolute("Y:") and output._absolute("\\\\nas\\gelco")
    assert output.below("y:/gelco/To Sort/", "Y:\\GELCO") == "To Sort"


# --- a profile that does not reach the file ------------------------------------------


async def test_a_profile_with_no_folder_for_the_library_gets_the_next_step_not_import_it(
    env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A cut whose first clip is in a library the profile has no folder
    for is written to that library, where that computer cannot open it.
    The answer said so and then said to import it. It now gives the next
    step in place of the import line; where the file lands is unchanged."""
    await _share(env)
    video = str(await _video(env))
    gelco, ids = await _road_trip(env, tmp_path, clips=1)
    async with env["factory"]() as db:
        # "DJ's PC" has a folder for Intel only; GELCO is on the Mac alone.
        names = (
            await db.execute(
                select(Library.name)
                .join(PathMapping, PathMapping.library_id == Library.id)
                .where(PathMapping.profile_name == "DJ's PC")
            )
        ).scalars()
        assert list(names) == ["Intel"]
    cuts = [
        {"id": ids[0], "in_s": 5.0, "out_s": 9.2},
        {"id": video, "in_s": 12.0, "out_s": 15.5},
    ]
    moments = [{"id": ids[0], "at_s": 6.5}, {"id": video, "at_s": 30.5}]
    step = (
        'Profile "DJ\'s PC" has no folder for GELCO, so there is no path to this file on that '
        'computer. Next: add a folder for GELCO to profile "DJ\'s PC" on the Libraries page, '
        "or pass output_path inside a library that profile has."
    )
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = _said(
            await session.call_tool(
                "build_rough_cut", {"title": "Two shares", "cuts": cuts, "profile": "DJ's PC"}
            )
        )
        selects = _said(
            await session.call_tool(
                "build_selects",
                {"title": "Two shares", "moments": moments, "profile": "DJ's PC", "order": "rank"},
            )
        )
        reached = _said(
            await session.call_tool(
                "build_rough_cut", {"title": "Two shares", "cuts": cuts, "profile": "Mac Mini"}
            )
        )
    for text, name in ((cut, "Two shares.xml"), (selects, "Two shares selects.xml")):
        lines = text.splitlines()
        assert f"Written to {gelco}/_framefound/{name}" in lines
        assert step in lines
        assert not any(line.startswith("Import it") for line in lines)
        assert not any(line.startswith("On ") for line in lines)
    # A profile that does reach it is told to import it, as before.
    assert "On Mac Mini: /Volumes/GELCO/_framefound/Two shares (2).xml" in reached.splitlines()
    assert (
        "Import it in Premiere Pro (File > Import) or Resolve (Import > Timeline)."
        in reached.splitlines()
    )
