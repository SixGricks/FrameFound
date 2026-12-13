"""build_selects and build_rough_cut write the timeline to a file and answer
with its path (framefound/mcp/video.py, framefound/nle/output.py).

On the Dec 10 job each of these calls answered with the whole FCP7 XML, 30
to 115 KB of it, which Claude read and then saved to the share by hand. The
file is now written by the server, into the library's output folder or the
place the caller names, and the answer is a few lines: where it is, what
is in it, and what will import offline.

What is pinned here: where the file goes for each way of naming a place;
that nothing already there is written over; that a place outside every
library is refused before anything is built; that a share which is away or
not writable does not cost the cut; and how big the answer is.

Writing into a library needs a token with the `export` scope ("Allow
export" on the Security page), so most tests here use one (`_exporter`).
What a token without it gets is in the section "who may write".
"""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_mcp import connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_video import _video

from framefound.auth import panel_tokens, service
from framefound.config import get_settings
from framefound.db.models import (
    Asset,
    AuditLog,
    Cut,
    Library,
    PathMapping,
    Transcript,
    TranscriptSegment,
)
from framefound.nle import output, roughcut
from framefound.nle.roughcut import CutIn

SHOT = datetime(2026, 12, 10, 14, 20, tzinfo=UTC)
# What a crew interview sounds like: one sentence to a transcript line.
SAID = [
    "Thank you to every one of you who was out here in the rain in April.",
    "The mainline went in first and the laterals followed inside two weeks.",
    "I have never seen a crew seam sod on a new tee as cleanly as this one.",
    "Corey and Antonio kept the trencher running when the ground was frozen.",
    "What George E. Ley Company does better than anybody is show up on time.",
    "We had members playing the back nine the whole time you were working.",
    "Junior, Rafa, you made the superintendent look good this year, thank you.",
    "The heads on fourteen were set by hand and you cannot tell where the cut was.",
    "Nobody complained once about the six o'clock starts, and I noticed that.",
    "Come back in the spring and see what you built, because it is beautiful.",
]


# --- what the tests stand on --------------------------------------------------


async def _exporter(env: dict) -> str:  # noqa: F811
    """A connector token made with "Allow export" ticked: the one kind
    whose timelines are written into a library."""
    made = await env["client"].post(
        "/api/v1/auth/panel-tokens",
        json={"name": "Claude with Export", "host": "mcp", "scopes": ["read", "export"]},
    )
    assert made.status_code == 201, made.text
    token: str = made.json()["token"]
    return token


def _tree(root: Path) -> list[str]:
    """Every file and folder under `root`, for a before-and-after check."""
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")) if root.exists() else []


async def _share(env: dict) -> Path:  # noqa: F811
    """The Intel library's folder as a mounted share looks: there, with a
    file in it. Without this the fixture's library is a share that is away."""
    async with env["factory"]() as db:
        library = (await db.execute(select(Library).where(Library.name == "Intel"))).scalar_one()
    root = Path(library.root_path)
    (root / "2026").mkdir(parents=True, exist_ok=True)
    (root / "2026" / "barn-wide.jpg").write_bytes(b"\xff\xd8jpeg")
    return root


async def _road_trip(env: dict, tmp_path: Path, clips: int = 12) -> tuple[Path, list[str]]:  # noqa: F811
    """A GELCO library the Mac sees at /Volumes/GELCO, holding interviews
    of two minutes each with ten sentences ten seconds apart."""
    root = tmp_path / "GELCO"
    (root / "To Sort").mkdir(parents=True)
    (root / "To Sort" / "MVI_5243.MP4").write_bytes(b"")
    ids: list[str] = []
    async with env["factory"]() as db:
        library = Library(name="GELCO", root_path=str(root))
        db.add(library)
        await db.flush()
        db.add(
            PathMapping(
                library_id=library.id,
                profile_name="Mac Mini",
                platform="macos",
                mapped_prefix="/Volumes/GELCO",
            )
        )
        for number in range(clips):
            name = f"MVI_{4950 + number}.MP4"
            asset = Asset(
                library_id=library.id,
                relative_path=f"Coatesville CC/2026/Interview/{name}",
                filename=name,
                extension="mp4",
                media_type="video",
                audio_codec="aac",
                duration_s=120.0,
                fps=29.97,
                width=3840,
                height=2160,
                size_bytes=10_000,
                mtime=SHOT,
                captured_at=SHOT,
                availability="online",
            )
            db.add(asset)
            await db.flush()
            transcript = Transcript(
                asset_id=asset.id, language="en", model_name="fake/test", segment_count=len(SAID)
            )
            db.add(transcript)
            await db.flush()
            db.add_all(
                TranscriptSegment(
                    transcript_id=transcript.id,
                    start_ms=5_000 + 10_000 * line,
                    end_ms=9_200 + 10_000 * line,
                    text=text,
                )
                for line, text in enumerate(SAID)
            )
            ids.append(str(asset.id))
        await db.commit()
    return root, ids


def _moments(ids: list[str], count: int) -> list[dict[str, Any]]:
    """`count` soundbites spread over the clips, each asked for a second and
    a half into its sentence, none close enough to another to share a select."""
    return [{"id": ids[n % len(ids)], "at_s": 6.5 + 10 * (n // len(ids))} for n in range(count)]


def _pieces(ids: list[str], count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": ids[n % len(ids)],
            "in_s": 5.0 + 10 * (n // len(ids)),
            "out_s": 9.2 + 10 * (n // len(ids)),
            "note": SAID[n // len(ids)],
        }
        for n in range(count)
    ]


def _said(result: Any) -> str:
    assert not result.is_error, result.content
    return "\n".join(block.text for block in result.content if block.type == "text")


def _bytes(result: Any) -> int:
    """The answer as it crosses the wire: its text, and its structure when
    it has one (the SDK sends a structured answer both ways)."""
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode())


def _line(text: str, start: str) -> str:
    [found] = [line for line in text.splitlines() if line.startswith(start)]
    return found


# --- where it goes, and what the answer says -----------------------------------


async def test_a_rough_cut_is_written_to_the_librarys_output_folder(env: dict) -> None:  # noqa: F811
    """The answer was the whole XML. It is now the path of a file holding
    that XML, on the server and on the Mac, with the cut's length in frames
    and its place in cut history, and no XML in it at all."""
    root = await _share(env)
    video = await _video(env)
    cuts = [
        {"id": str(video), "in_s": 12.0, "out_s": 15.5, "note": "Look at that barn."},
        {"id": str(env["ids"]["barn-wide.jpg"]), "out_s": 3},
        {"id": str(video)[:8], "in_s": 40.0},
    ]
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        result = await session.call_tool(
            "build_rough_cut", {"title": "Ledgerock 60", "cuts": cuts, "profile": "Mac Mini"}
        )
    text = _said(result)
    written = root / "_framefound" / "Ledgerock 60.xml"
    async with env["factory"]() as db:
        made = await roughcut.build_rough_cut(
            db, "Ledgerock 60", [CutIn(**c) for c in cuts], profile="Mac Mini", record=False
        )
        [cut] = (await db.execute(select(Cut))).scalars().all()
        [row] = (
            await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written"))
        ).scalars()

    assert written.read_text(encoding="utf-8") == made.xml
    assert result.structured_content is None
    assert "<xmeml" not in text and "<?xml" not in text
    assert text.splitlines()[:5] == [
        "Rough cut 'Ledgerock 60': 3 cuts, 26.5s. Recorded in cut history.",
        "Sequence: 794 frames at 29.97 fps.",
        f"Written to {written}",
        "On Mac Mini: /Volumes/Intel/_framefound/Ledgerock 60.xml",
        "Import it in Premiere Pro (File > Import) or Resolve (Import > Timeline).",
    ]
    assert _line(text, "Cut id") == f"Cut id {cut.id}, version 1."
    # Who made which file is written down, as other actions on the server are.
    assert row.detail["path"] == str(written) and row.detail["tool"] == "build_rough_cut"
    assert row.detail["cut_id"] == str(cut.id) and row.actor_user_id is not None


async def test_selects_are_written_to_a_file_and_each_select_has_a_line(env: dict) -> None:  # noqa: F811
    """A selects answer carried the XML and every marker as JSON. It is now
    the file's path and one line a select: the clip, the in and out that
    were taken, the time that was asked for, and the select's name."""
    root = await _share(env)
    video = await _video(env)
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        result = await session.call_tool(
            "build_selects",
            {
                "title": "Ledgerock",
                "moments": [{"id": str(video), "at_s": 30.5}, {"id": str(video), "at_s": 13.0}],
                "profile": "DJ's PC",
            },
        )
        again = await session.call_tool(
            "build_selects",
            {"title": "x", "moments": [{"id": str(video), "at_s": 30.5}], "return_xml": True},
        )
    text = _said(result)
    written = root / "_framefound" / "Ledgerock selects.xml"
    assert written.read_text(encoding="utf-8").startswith('<?xml version="1.0"')
    assert "<xmeml" not in text and result.structured_content is None
    lines = text.splitlines()
    assert lines[0] == (
        "Selects 'Ledgerock': 2 selects from 1 clips, 6.8s before handles (1s each side)."
    )
    assert lines[1] == "Sequence: 322 frames at 29.97 fps (10.7s with handles)."
    assert lines[2:4] == [
        f"Written to {written}",
        "On DJ's PC: Y:\\_framefound\\Ledgerock selects.xml",
    ]
    assert lines[-3:] == [
        "# clip in-out at (seconds; at is the time asked for) | name",
        "1 DJI_0042.MP4 30-33.25 at 30.5 | Ledgerock – Starting bid is ten.",
        "2 DJI_0042.MP4 12-15.5 at 13 | Ledgerock – Look at that barn.",
    ]
    # The same numbers the full structure gives.
    [select_] = again.structured_content["selects"]
    assert (select_["in_s"], select_["out_s"], select_["at_s"]) == (30.0, 33.25, 30.5)


async def test_an_answer_for_29_selects_or_40_cuts_is_under_4_kb(
    env: dict,  # noqa: F811
    tmp_path: Path,
    record_property: Any,
) -> None:
    """The Dec 10 calls answered with 30 to 115 KB each, nearly all of it
    XML that Claude had no use for. The same calls now answer in under
    4 KB with no XML in them, for a token with Export (the file is in the
    library) and for one without (the file is in the data folder), and
    what they used to answer is there for the asking."""
    root, ids = await _road_trip(env, tmp_path)
    selects = {"title": "New Selects Dec 10", "moments": _moments(ids, 29), "profile": "Mac Mini"}
    cut = {"title": "Rough Cut v5", "cuts": _pieces(ids, 40), "profile": "Mac Mini"}
    async with serving(env["app"]):
        async with connect(env["app"], await _exporter(env)) as session:
            short_selects = await session.call_tool("build_selects", selects)
            whole_selects = await session.call_tool(
                "build_selects", {**selects, "return_xml": True}
            )
            short_cut = await session.call_tool("build_rough_cut", cut)
            whole_cut = await session.call_tool("build_rough_cut", {**cut, "return_xml": True})
        async with connect(env["app"], env["reader"]) as session:
            plain_selects = await session.call_tool("build_selects", selects)
            plain_cut = await session.call_tool("build_rough_cut", cut)

    listed = _said(short_selects)
    assert listed.splitlines()[0].startswith("Selects 'New Selects Dec 10': 29 selects from 12")
    assert sum(" | Coatesville CC 2026-12-10 – " in line for line in listed.splitlines()) == 29
    assert "Rough cut 'Rough Cut v5': 40 cuts, 168.0s." in _said(short_cut)
    assert len(_said(plain_selects).splitlines()) == len(listed.splitlines()) - 2
    sizes = {
        "build_selects, 29 selects": (whole_selects, short_selects, plain_selects),
        "build_rough_cut, 40 cuts": (whole_cut, short_cut, plain_cut),
    }
    for call, (whole, with_export, without) in sizes.items():
        said = (
            f"{_bytes(whole)} bytes with the XML, {_bytes(with_export)} bytes with Export, "
            f"{_bytes(without)} bytes without Export"
        )
        record_property(call, said)
        print(f"{call}: {said}")
        for short in (with_export, without):
            assert _bytes(short) < 4096, call
            assert _bytes(whole) > 10 * _bytes(short), call
            assert "<xmeml" not in _said(short) and short.structured_content is None
    assert len((root / "_framefound" / "New Selects Dec 10 selects.xml").read_bytes()) > 30_000
    kept = get_settings().data_dir / "outputs" / "GELCO"
    assert sorted(p.name for p in kept.iterdir()) == [
        "New Selects Dec 10 selects.xml",
        "Rough Cut v5.xml",
    ]


async def test_sixty_selects_still_answer_in_under_4_kb(env: dict, tmp_path: Path) -> None:  # noqa: F811
    """A line a select has no ceiling of its own: sixty would have been
    7 KB. The names give way first (each keeps the start of its reason),
    and every select still has its clip, in, out and time."""
    _, ids = await _road_trip(env, tmp_path)
    asked = {"title": "Everything", "moments": _moments(ids, 60)}
    async with serving(env["app"]):
        async with connect(env["app"], await _exporter(env)) as session:
            result = await session.call_tool("build_selects", asked)
        async with connect(env["app"], env["reader"]) as session:
            # Without Export the answer also says where the file is and
            # why; the list gives way for that too.
            plain = await session.call_tool("build_selects", asked)
    assert _bytes(result) < 4096 and _bytes(plain) < 4096
    assert sum(line[:1].isdigit() for line in _said(plain).splitlines()) == 60
    text = _said(result)
    assert len(text.encode()) < 4096
    lines = text.splitlines()
    numbered = lines[
        lines.index("# clip in-out at (seconds; at is the time asked for) | name") + 1 :
    ]
    assert len(numbered) == 60
    assert numbered[0].startswith("1 MVI_4950.MP4 5-9.2 at 6.5 | Thank you to")
    assert numbered[59].startswith("60 MVI_4961.MP4 45-49.2 at 46.5 | What George")


async def test_a_second_build_of_the_same_title_does_not_replace_the_first(env: dict) -> None:  # noqa: F811
    """Two builds of one title are two files. The second takes the next free
    name and says so; the first is as it was written."""
    root = await _share(env)
    video = str(await _video(env))
    first = {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}]}
    second = {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 40.0, "out_s": 46.0}]}
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        await session.call_tool("build_rough_cut", first)
        before = (root / "_framefound" / "Ledgerock 60.xml").read_bytes()
        again = _said(await session.call_tool("build_rough_cut", second))
        third = _said(await session.call_tool("build_rough_cut", second))

    folder = root / "_framefound"
    assert sorted(p.name for p in folder.iterdir()) == [
        "Ledgerock 60 (2).xml",
        "Ledgerock 60 (3).xml",
        "Ledgerock 60.xml",
    ]
    assert (folder / "Ledgerock 60.xml").read_bytes() == before
    assert (folder / "Ledgerock 60 (2).xml").read_bytes() != before
    assert f"Written to {folder / 'Ledgerock 60 (2).xml'}" in again
    assert (
        "Ledgerock 60.xml was already there and was left as it is; "
        "this one is Ledgerock 60 (2).xml." in again
    )
    assert f"Written to {folder / 'Ledgerock 60 (3).xml'}" in third


async def test_a_file_the_editor_already_has_is_never_written_over(env: dict) -> None:  # noqa: F811
    """Asking for a name that is taken, in a project folder, leaves the file
    that is there alone, for selects as for a cut."""
    root = await _share(env)
    video = str(await _video(env))
    project = root / "Thank-You 2026"
    project.mkdir()
    (project / "Rough Cut v5.xml").write_text("the editor's own", encoding="utf-8")
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_selects",
                {
                    "title": "x",
                    "moments": [{"id": video, "at_s": 30.5}],
                    "output_path": "Thank-You 2026/Rough Cut v5.xml",
                },
            )
        )
    assert (project / "Rough Cut v5.xml").read_text(encoding="utf-8") == "the editor's own"
    assert (project / "Rough Cut v5 (2).xml").read_text(encoding="utf-8").startswith("<?xml")
    assert f"Written to {project / 'Rough Cut v5 (2).xml'}" in text


# --- the ways to say where -------------------------------------------------------


@pytest.mark.parametrize(
    ("output_path", "profile", "relative", "on_the_computer"),
    [
        # On the caller's Mac, under the folder its profile maps: a folder.
        (
            "/Volumes/Intel/Thank-You 2026/Selects",
            "Mac Mini",
            "Thank-You 2026/Selects/Ledgerock 60.xml",
            "/Volumes/Intel/Thank-You 2026/Selects/Ledgerock 60.xml",
        ),
        # On the caller's PC, with a name: Windows spelling, either case.
        (
            "y:\\Thank-You 2026\\Rough Cut v6.xml",
            "DJ's PC",
            "Thank-You 2026/Rough Cut v6.xml",
            "Y:\\Thank-You 2026\\Rough Cut v6.xml",
        ),
        # The same PC path with no profile named: only one computer has a Y:.
        ("Y:/Thank-You 2026", None, "Thank-You 2026/Ledgerock 60.xml", None),
        # On the server, inside the library's root.
        (
            "{root}/Thank-You 2026/",
            "Mac Mini",
            "Thank-You 2026/Ledgerock 60.xml",
            "/Volumes/Intel/Thank-You 2026/Ledgerock 60.xml",
        ),
        ("{root}", None, "Ledgerock 60.xml", None),
        # Relative to the root of the library the first clip is in.
        ("Thank-You 2026/Dec 10", None, "Thank-You 2026/Dec 10/Ledgerock 60.xml", None),
        ("Thank-You 2026\\Dec 10\\v6.XML", None, "Thank-You 2026/Dec 10/v6.xml", None),
        # A bare name: that name, in the library's output folder.
        (
            "Rough Cut v6.xml",
            "Mac Mini",
            "_framefound/Rough Cut v6.xml",
            "/Volumes/Intel/_framefound/Rough Cut v6.xml",
        ),
    ],
)
async def test_each_way_of_naming_a_place_puts_the_file_there(
    env: dict,  # noqa: F811
    output_path: str,
    profile: str | None,
    relative: str,
    on_the_computer: str | None,
) -> None:
    """`output_path` is a folder or a name ending .xml, as the caller's
    computer sees it, as the server does, or relative to the library; the
    folders that are missing are made."""
    root = await _share(env)
    video = str(await _video(env))
    asked = {
        "title": "Ledgerock 60",
        "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}],
        "output_path": output_path.replace("{root}", str(root)),
    }
    if profile:
        asked["profile"] = profile
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(await session.call_tool("build_rough_cut", asked))
    assert (root / relative).read_text(encoding="utf-8").startswith("<?xml")
    assert f"Written to {root / relative}" in text.splitlines()
    if on_the_computer:
        assert f"On {profile}: {on_the_computer}" in text.splitlines()
    else:
        assert "\nOn " not in text


async def test_a_library_can_name_its_own_output_folder(env: dict) -> None:  # noqa: F811
    """`_framefound` is only where timelines go when the library says
    nothing: its `output_folder` setting is used when it has one."""
    root = await _share(env)
    video = str(await _video(env))
    async with env["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        library.output_folder = "Projects/From FrameFound"
        await db.commit()
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_selects", {"title": "Barn", "moments": [{"id": video, "at_s": 30.5}]}
            )
        )
    written = root / "Projects" / "From FrameFound" / "Barn selects.xml"
    assert written.is_file() and f"Written to {written}" in text


async def test_selects_go_to_the_library_their_first_clip_is_in(
    env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A camera's file names repeat from one library to the next, and the
    selects answer names a clip by file name only. Two libraries each with
    a DJI_0042.MP4 must not send one's selects to the other's folder."""
    intel = await _share(env)
    await _video(env)
    gelco, _ = await _road_trip(env, tmp_path, clips=1)
    async with env["factory"]() as db:
        library = (await db.execute(select(Library).where(Library.name == "GELCO"))).scalar_one()
        twin = Asset(
            library_id=library.id,
            relative_path="Coatesville CC/2026/Drone/DJI_0042.MP4",
            filename="DJI_0042.MP4",
            extension="mp4",
            media_type="video",
            duration_s=30.0,
            fps=59.94,
            size_bytes=10,
            mtime=SHOT,
            availability="online",
        )
        db.add(twin)
        await db.commit()
        moment = {"id": str(twin.id), "in_s": 4.0, "out_s": 14.0}
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        for profile in ("Mac Mini", None):
            asked = {"title": "Drone add-ons", "moments": [moment]}
            await session.call_tool("build_selects", {**asked, "profile": profile})
    assert sorted(p.name for p in (gelco / "_framefound").iterdir()) == [
        "Drone add-ons selects (2).xml",
        "Drone add-ons selects.xml",
    ]
    assert not (intel / "_framefound").exists()


# --- what is refused, and when -----------------------------------------------------


@pytest.mark.parametrize(
    ("output_path", "reason"),
    [
        ("/etc/cron.d", "'/etc/cron.d' is not inside a library, so nothing was written."),
        ("C:\\Users\\DJ\\Desktop\\cut.xml", "is not inside a library, so nothing was written."),
        ("../elsewhere", "output_path must be a plain path inside the library, without '..'"),
        ("/Volumes/Intel/../Other/cut.xml", "must be a plain path inside the library"),
        ("way out", "leads outside the library Intel (a link in that path points elsewhere)"),
        ("Thank-You/.xml", "The file needs a name before .xml"),
    ],
)
async def test_a_place_outside_every_library_is_refused_before_anything_is_made(
    env: dict,  # noqa: F811
    tmp_path: Path,
    output_path: str,
    reason: str,
) -> None:
    """The refusal gives the reason and what to pass instead, and comes
    before the cut is built: no file anywhere, and no cut in history for a
    timeline that was never written."""
    root = await _share(env)
    video = str(await _video(env))
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, root / "way out")
    asked = {
        "title": "Ledgerock 60",
        "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}],
        "profile": "Mac Mini",
        "output_path": output_path,
    }
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = await session.call_tool("build_rough_cut", asked)
        selects = await session.call_tool(
            "build_selects",
            {
                "title": "Ledgerock",
                "moments": [{"id": video, "at_s": 30.5}],
                "profile": "Mac Mini",
                "output_path": output_path,
            },
        )
    for refused in (cut, selects):
        assert refused.is_error
        assert reason in refused.content[0].text
    async with env["factory"]() as db:
        assert (await db.execute(select(Cut))).first() is None
        assert (
            await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written"))
        ).first() is None
    assert list(outside.iterdir()) == []
    assert not (root / "_framefound").exists()
    assert not (get_settings().data_dir / "outputs").exists()


async def test_the_refusal_names_the_folders_that_would_have_worked(env: dict) -> None:  # noqa: F811
    """A refusal that only says no leaves Claude guessing at paths. This
    one names each library's folder, on the server and on the computer the
    profile is for, and the two other things that can be passed."""
    root = await _share(env)
    video = str(await _video(env))
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        refused = await session.call_tool(
            "build_rough_cut",
            {
                "title": "x",
                "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}],
                "profile": "Mac Mini",
                "output_path": "/Users/dj/Desktop",
            },
        )
    assert refused.is_error
    assert refused.content[0].text == (
        "Error executing tool build_rough_cut: '/Users/dj/Desktop' is not inside a library, "
        "so nothing was written. Pass output_path as a folder, or a name ending .xml, inside "
        f"one: Intel is {root} (/Volumes/Intel on Mac Mini). A path relative to the library's "
        "root works too ('Projects/Dec 10'). Leave output_path out to use the library's "
        "output folder."
    )


# --- when the folder cannot be written ------------------------------------------------


@pytest.mark.parametrize("mountpoint", ["gone", "empty"])
async def test_a_share_that_is_away_keeps_the_cut_on_the_server_and_says_so(
    env: dict,  # noqa: F811
    mountpoint: str,
) -> None:
    """A share that is not mounted leaves its folder missing, or there and
    empty. The folder must not be made, nor written into: that would put
    the file on the server's own disk where the share then hides it. The
    cut is kept under FrameFound's data folder, and the answer says why
    and what to do."""
    video = str(await _video(env))
    async with env["factory"]() as db:
        root = Path((await db.execute(select(Library.root_path))).scalar_one())
    if mountpoint == "empty":
        root.mkdir()
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        result = await session.call_tool(
            "build_rough_cut",
            {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}]},
        )
    text = _said(result)
    kept = get_settings().data_dir / "outputs" / "Intel" / "Ledgerock 60.xml"
    assert kept.read_text(encoding="utf-8").startswith("<?xml")
    assert root.exists() is (mountpoint == "empty")
    assert mountpoint == "gone" or list(root.iterdir()) == []
    why = (
        "library folder is not reachable"
        if mountpoint == "gone"
        else "library folder is empty, but the catalogue holds 4 files from it: the network "
        "share is almost certainly not mounted"
    )
    assert _line(text, "Could not write") == (
        f"Could not write to {root}/_framefound: {why}. The timeline is kept on the "
        f"FrameFound server instead, at {kept}. Next: mount the share, then build it again; "
        "or call again with return_xml=true to get the XML itself."
    )
    assert "<xmeml" not in text and "Written to" not in text


async def test_a_folder_that_cannot_be_written_keeps_the_cut_on_the_server(env: dict) -> None:  # noqa: F811
    """A folder FrameFound cannot write to (here its name is taken by a
    file; a read-only mount answers the same way) is not a reason to lose
    the cut or to fail the call."""
    root = await _share(env)
    video = str(await _video(env))
    (root / "_framefound").write_text("not a folder", encoding="utf-8")
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_selects", {"title": "Barn", "moments": [{"id": video, "at_s": 30.5}]}
            )
        )
    kept = get_settings().data_dir / "outputs" / "Intel" / "Barn selects.xml"
    assert kept.read_text(encoding="utf-8").startswith("<?xml")
    assert (root / "_framefound").read_text(encoding="utf-8") == "not a folder"
    assert _line(text, "Could not write") == (
        f"Could not write to {root}/_framefound: part of that path is a file, not a folder. "
        f"The timeline is kept on the FrameFound server instead, at {kept}. Next: make that "
        "folder writable by FrameFound, or pass another output_path, then build it again; or "
        "call again with return_xml=true to get the XML itself."
    )
    # The selects are still listed: the cut was made, only its place changed.
    assert "1 DJI_0042.MP4 30-33.25 at 30.5 | Ledgerock – Starting bid is ten." in text


async def test_with_nowhere_to_write_the_xml_comes_back_in_the_answer(env: dict) -> None:  # noqa: F811
    """With the share away and the data folder refusing too, the one place
    left for the timeline is the answer, as it was before."""
    video = str(await _video(env))
    get_settings().data_dir.mkdir(parents=True, exist_ok=True)
    (get_settings().data_dir / "outputs").write_text("in the way", encoding="utf-8")
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        result = await session.call_tool(
            "build_rough_cut",
            {"title": "Ledgerock 60", "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}]},
        )
    assert not result.is_error, result.content
    body = result.structured_content
    assert body["xml"].startswith("<?xml") and body["cuts"] == 1
    assert body["file"]["path"] is None
    assert body["file"]["note"].endswith(
        "so no file was written. The XML is in this answer instead."
    )


# --- the old answer, for a caller that needs it -----------------------------------------


@pytest.mark.parametrize("token", ["reader", "exporter"])
async def test_return_xml_alone_answers_as_the_tools_did_and_writes_no_file(
    env: dict,  # noqa: F811
    token: str,
) -> None:
    """`return_xml` keeps the old behaviour, and the old behaviour wrote no
    file: a caller that reads the XML out of the answer gets every field it
    got before, the XML among them, and nothing appears on the share or in
    the data folder, whatever the token may do."""
    root = await _share(env)
    video = str(await _video(env))
    before = _tree(root)
    bearer = env["reader"] if token == "reader" else await _exporter(env)
    async with serving(env["app"]), connect(env["app"], bearer) as session:
        cut = await session.call_tool(
            "build_rough_cut",
            {
                "title": "Ledgerock 60",
                "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}],
                "profile": "Mac Mini",
                "return_xml": True,
            },
        )
        selects = await session.call_tool(
            "build_selects",
            {"title": "Ledgerock", "moments": [{"id": video, "at_s": 30.5}], "return_xml": True},
        )
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
    for result, was in ((cut, roughcut.RoughCut), (selects, _selects_result())):
        assert not result.is_error, result.content
        body = result.structured_content
        assert set(body) == set(was.model_fields) | {"file"}
        assert body["xml"].startswith('<?xml version="1.0"')
        assert body["file"] == {
            "path": None,
            "local_path": None,
            "fallback": False,
            "note": "Not written to a file: return_xml gives the XML in this answer and "
            "writes no file.",
            "library": "",
        }
    assert cut.structured_content["note"] == "1 cuts, 3.5s. Recorded in cut history."
    assert _tree(root) == before
    assert not (get_settings().data_dir / "outputs").exists()
    async with env["factory"]() as db:
        # The cut is in history as it always was; no file was written, so
        # there is no row saying one was.
        assert len((await db.execute(select(Cut))).scalars().all()) == 1
        assert (
            await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written"))
        ).first() is None
    # Two more parameters, both optional: every call made before still works.
    for name, required in (("build_rough_cut", ["cuts", "title"]), ("build_selects", ["title"])):
        schema = tools[name].input_schema
        assert {"output_path", "return_xml"} <= set(schema["properties"])
        assert sorted(schema["required"]) == required


async def test_return_xml_with_output_path_writes_the_file_and_returns_the_xml(
    env: dict,  # noqa: F811
) -> None:
    """Naming a place asks for a file there. With Export it is written, and
    `return_xml` adds the XML and the full structure to the answer."""
    root = await _share(env)
    video = str(await _video(env))
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        cut = await session.call_tool(
            "build_rough_cut",
            {
                "title": "Ledgerock 60",
                "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}],
                "profile": "Mac Mini",
                "output_path": "Ledgerock 60.xml",
                "return_xml": True,
            },
        )
        selects = await session.call_tool(
            "build_selects",
            {
                "title": "Ledgerock",
                "moments": [{"id": video, "at_s": 30.5}],
                "output_path": "Thank-You 2026",
                "return_xml": True,
            },
        )
    for result, written in (
        (cut, root / "_framefound" / "Ledgerock 60.xml"),
        (selects, root / "Thank-You 2026" / "Ledgerock selects.xml"),
    ):
        assert not result.is_error, result.content
        body = result.structured_content
        assert body["xml"] == written.read_text(encoding="utf-8")
        assert body["file"]["path"] == str(written) and body["file"]["fallback"] is False
        assert body["file"]["library"] == "Intel" and body["file"]["note"] == ""
    assert cut.structured_content["file"]["local_path"] == (
        "/Volumes/Intel/_framefound/Ledgerock 60.xml"
    )


def _selects_result() -> Any:
    from framefound.api.v1.selects import SelectsResult

    return SelectsResult


async def test_the_answer_names_every_clip_that_will_import_offline(env: dict) -> None:  # noqa: F811
    """A clip with no path on the editing computer, or one that is not on
    the share right now, is still written into the cut and imports offline.
    The XML used to be the only place that showed which."""
    await _share(env)
    video = await _video(env)
    photo = env["ids"]["barn-wide.jpg"]
    async with env["factory"]() as db:
        row = await db.get(Asset, photo)
        assert row is not None
        row.availability = "missing"
        await db.commit()
    cuts = [{"id": str(video), "in_s": 12.0, "out_s": 15.5}, {"id": str(photo), "out_s": 3}]
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_rough_cut", {"title": "Ledgerock 60", "cuts": cuts, "record": False}
            )
        )
    lines = text.splitlines()
    assert "No path, so offline until relinked: DJI_0042.MP4, barn-wide.jpg" in lines
    assert "Not on the share now, so offline until it is back: barn-wide.jpg" in lines
    assert "Not in cut history: recent_cuts will not list it." in lines
    assert "\nOn " not in text


async def test_a_read_only_accounts_token_writes_nothing_and_gets_the_xml(env: dict) -> None:  # noqa: F811
    """A token is never stronger than its account, and a read-only account
    can write nothing to the share in a browser, whatever its token's
    scopes. Its timeline comes back in the answer, as every caller's did,
    and no file is made; naming a place is refused with what to do."""
    root = await _share(env)
    video = str(await _video(env))
    before = _tree(root)
    async with env["factory"]() as db:
        guest = await service.create_user(db, "guest@example.com", "a-strong-password", "readonly")
        minted = await panel_tokens.mint(
            db, user=guest, name="Guest", host="mcp", scopes=["read", "export"]
        )
        await db.commit()
    asked = {"title": "Barn", "moments": [{"id": video, "at_s": 30.5}]}
    async with serving(env["app"]), connect(env["app"], minted.plaintext) as session:
        result = await session.call_tool("build_selects", asked)
        refused = await session.call_tool(
            "build_selects", {**asked, "output_path": "Thank-You 2026"}
        )
    assert not result.is_error, result.content
    body = result.structured_content
    assert body["xml"].startswith("<?xml")
    assert body["file"] == {
        "path": None,
        "local_path": None,
        "fallback": False,
        "note": "Not written to a file: this token belongs to a read-only account, which may "
        "not write to the share. The XML is in this answer instead.",
        "library": "",
    }
    assert refused.is_error
    assert refused.content[0].text == (
        "Error executing tool build_selects: output_path writes the timeline into a library, "
        "and this token belongs to a read-only account, which may not. Nothing was built. "
        "Call again without output_path: the XML comes back in the answer."
    )
    assert _tree(root) == before
    assert not (get_settings().data_dir / "outputs").exists()


# --- the pieces, on their own ------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "prefix", "rest"),
    [
        ("/Volumes/GELCO/To Sort", "/Volumes/GELCO", "To Sort"),
        ("/Volumes/GELCO", "/Volumes/GELCO/", ""),
        ("/Volumes/GELCO 2/To Sort", "/Volumes/GELCO", None),
        ("/volumes/gelco/To Sort", "/Volumes/GELCO", None),
        ("y:/gelco/To Sort/", "Y:\\GELCO", "To Sort"),
        ("Y:\\", "Y:\\", ""),
        ("\\\\nas\\gelco\\2026\\Drone", "\\\\NAS\\GELCO", "2026/Drone"),
        ("Z:\\GELCO", "Y:\\GELCO", None),
        ("To Sort", "/", None),
    ],
)
def test_a_path_is_below_a_folder_or_it_is_not(path: str, prefix: str, rest: str | None) -> None:
    """Turning a computer's path back into the server's rests on this. A
    plain prefix test would put /Volumes/GELCO 2 inside /Volumes/GELCO, and
    would miss a Windows path typed with the other slash or case."""
    assert output.below(path, prefix) == rest


def test_a_name_no_share_can_hold_is_made_into_one_that_it_can() -> None:
    """A title becomes a file name, and a name the disk refuses would lose
    the cut: one over 255 bytes, or with a character Windows cannot hold."""
    assert output.file_name("Rough Cut v5.XML") == "Rough Cut v5.xml"
    assert output.file_name('Crew: "Thank You" 1/2?') == "Crew- -Thank You- 1-2-.xml"
    assert output.file_name(" .hidden. ") == "hidden.xml"
    long = output.file_name("Crew Thank-You – año nuevo " * 40)
    assert long.endswith(".xml") and len(long.encode()) <= 204
    assert len(f"{long[:-4]} (500).xml".encode()) <= 255
    with pytest.raises(output.OutputError, match="needs a name before .xml"):
        output.file_name("...xml")


async def test_a_title_too_long_for_a_file_name_still_writes_a_file(env: dict) -> None:  # noqa: F811
    """A rough cut's title has no limit and its file was named after all of
    it. A name longer than a directory entry can be fails on any disk,
    which would have sent every such cut to the answer instead."""
    root = await _share(env)
    video = str(await _video(env))
    title = "Ledgerock barn, the long version with every note the client sent " * 8
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        text = _said(
            await session.call_tool(
                "build_rough_cut",
                {"title": title, "cuts": [{"id": video, "in_s": 12.0, "out_s": 15.5}]},
            )
        )
    [written] = list((root / "_framefound").iterdir())
    assert f"Written to {written}" in text and len(written.name.encode()) <= 204


def test_the_length_of_a_timeline_is_read_from_the_document_itself() -> None:
    """The frame count in an answer is the sequence's own, read back from
    what was written, so it cannot differ from what the editor imports: a
    59.94 clip in a 29.97 sequence is counted at 29.97."""
    from framefound.nle import fcp7

    clip = fcp7.Clip(
        name="DJI_0059.MP4", path="/Volumes/GELCO/DJI_0059.MP4", duration_s=30.06, fps=59.94
    )
    timeline = output.read_timeline(fcp7.build_sequence("Add-ons", [fcp7.Cut(clip, 4.0, 14.0)]))
    assert timeline is not None
    assert (timeline.frames, timeline.rate, timeline.ntsc) == (299, "29.97", True)
    assert timeline.first_file == "file://localhost/Volumes/GELCO/DJI_0059.MP4"
    assert output.read_timeline("not a timeline") is None


def _picks(count: int, reason: str = "", asked: tuple[float, ...] = (6.5,)) -> list[Any]:
    from framefound.api.v1.selects import MarkerOut, SelectOut

    return [
        SelectOut(
            name=f"Coatesville CC 2026-12-10 – {reason or 'MVI_5001'}",
            filename=f"MVI_{5001 + n}.MP4",
            at_s=asked[0],
            in_s=5.0,
            out_s=9.2,
            reason=reason,
            markers=[
                MarkerOut(
                    at_s=at, in_s=at - 1.5, out_s=at + 2.7, marker_s=at, took="range", reason=reason
                )
                for at in asked
            ],
        )
        for n in range(count)
    ]


def test_the_lines_of_a_long_list_give_up_their_names_before_any_select_is_dropped() -> None:
    """The list has a size to keep to. Names go first, then all but the
    start of each reason; only when the bare lines do not fit are the last
    selects counted instead of listed, and the answer says the file has them."""
    from framefound.mcp import video

    whole = video._select_lines(_picks(3, "Thank you to every one of you."), 4000)
    assert whole[0] == (
        "1 MVI_5001.MP4 5-9.2 at 6.5 | Coatesville CC 2026-12-10 – Thank you to every one of you."
    )
    trimmed = video._select_lines(_picks(3, "Thank you to every one of you."), 150)
    assert trimmed == [
        "1 MVI_5001.MP4 5-9.2 at 6.5 | Thank you to ev...",
        "2 MVI_5002.MP4 5-9.2 at 6.5 | Thank you to ev...",
        "3 MVI_5003.MP4 5-9.2 at 6.5 | Thank you to ev...",
    ]
    assert video._size(trimmed) <= 150
    counted = video._select_lines(_picks(40, "Thank you."), 400)
    assert counted[-1] == "... and 28 more, not listed here; the file has every one."
    assert counted[:-1] == [f"{n} MVI_{5000 + n}.MP4 5-9.2 at 6.5" for n in range(1, 13)]
    assert video._size(counted) <= 400


def test_a_select_with_nothing_said_has_no_empty_name_after_its_line() -> None:
    """A range taken from a clip with no words has no reason to print. In a
    long list its line ended with a bar and nothing after it."""
    from framefound.mcp import video

    lines = video._select_lines(_picks(3), 150)
    assert lines == [
        "1 MVI_5001.MP4 5-9.2 at 6.5",
        "2 MVI_5002.MP4 5-9.2 at 6.5",
        "3 MVI_5003.MP4 5-9.2 at 6.5",
    ]


def test_a_select_made_of_several_moments_gives_the_time_asked_for_each() -> None:
    """Moments close enough to share a select each keep their marker, and
    the line gives each one's time so none of them reads as lost."""
    from framefound.mcp import video

    [line] = video._select_lines(_picks(1, "Two takes.", asked=(6.5, 9.0, 12.25)), 4000)
    assert line.startswith("1 MVI_5001.MP4 5-9.2 at 6.5 9 12.25 | ")
    [many] = video._select_lines(_picks(1, "", asked=tuple(float(n) for n in range(1, 10))), 4000)
    assert " at 1 2 3 4 5 6 +3 | " in many


async def test_a_rough_cut_with_a_reading_says_so_in_the_answer_and_the_record(
    env: dict,  # noqa: F811
) -> None:
    """The tool's `narration` names a reading the Speaker made. The answer
    says it is there and that it is a synthetic voice, the file carries the
    mark, and the record of the export says which reading."""
    from framefound.db.models import Asset, Library, SpokenAudio

    root = await _share(env)
    video = await _video(env)
    async with env["factory"]() as db:
        asset = await db.get(Asset, video)
        assert asset is not None
        library = await db.get(Library, asset.library_id)
        assert library is not None
        spoken = SpokenAudio(
            title="Ledgerock intro",
            library_id=library.id,
            path=f"{library.root_path.rstrip('/')}/_framefound/Narration/Ledgerock intro.wav",
            engine="kokoro-onnx/0.6.1",
            model="onnx-community/Kokoro-82M-v1.0-ONNX",
            voice="af_heart",
            script="Ledgerock.",
            audio_seconds=9.0,
        )
        db.add(spoken)
        await db.commit()
    cuts = [{"id": str(video), "in_s": 12.0, "out_s": 15.5}]
    async with serving(env["app"]), connect(env["app"], await _exporter(env)) as session:
        result = await session.call_tool(
            "build_rough_cut",
            {
                "title": "Ledgerock VO",
                "cuts": cuts,
                "profile": "Mac Mini",
                "narration": "Ledgerock intro",
            },
        )
        refused = await session.call_tool(
            "build_rough_cut", {"title": "No VO", "cuts": cuts, "narration": "Not read yet"}
        )
    text = _said(result)
    assert (
        "Narration 'Ledgerock intro.wav' (9.0s) lies whole on its own audio track from the "
        "start, marked as a synthetic voice; it is not fitted to the picture."
    ) in text.splitlines()[0]
    # The sequence is as long as the longer of the two: 9 s at 29.97.
    assert _line(text, "Sequence") == "Sequence: 269 frames at 29.97 fps."
    written = (root / "_framefound" / "Ledgerock VO.xml").read_text(encoding="utf-8")
    assert "<name>Synthetic voice: Ledgerock intro.wav</name>" in written
    async with env["factory"]() as db:
        rows = (
            await db.execute(select(AuditLog).where(AuditLog.event == "timeline.written"))
        ).scalars()
        [row] = rows
        cut_rows = (await db.execute(select(Cut))).scalars().all()
    assert row.detail["synthetic_voice"] == str(spoken.id)
    assert [c.narration_id for c in cut_rows] == [spoken.id]
    assert refused.is_error and "No reading 'Not read yet'" in refused.content[0].text
