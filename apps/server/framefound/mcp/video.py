"""MCP tools for making video from the catalogue — the Cowork workflow.

What an agent needs to go from "find the footage of the Ledgerock barn and
cut a sixty-second piece" to a timeline an editor opens:

1. **Where things are, for this machine.** The server's `/media/...` path
   opens nowhere. Path profiles ("Mac Mini", "DJ's PC") already translate
   it for the Premiere panel and Lightroom; `get_media_files` and
   `build_rough_cut` take the same `profile` so a path handed back opens
   on the computer asking, Windows or Mac.
2. **What was said, and when.** `get_transcript` returns every timed cue,
   so a quote can be cut on its words rather than on a guess.
3. **Where the shots change.** `get_scenes` turns the sampled frames into
   ranges, one per detected shot, which is how b-roll gets chosen. Claude
   *looks* at a shot with `view_media(id, ts_ms=...)`, which returns the
   picture itself; a signed `frame_url` is only a link for a person, since
   Claude Desktop's own fetching runs off-machine and cannot reach the LAN.
4. **Selects to review.** `build_selects` turns a search (or chosen moments)
   into a bin with a marker on each moment and a "Selects" string-out with
   handles — the step between a pile of clips and an edit.
5. **Something to edit.** `build_rough_cut` writes an FCP7 XML *sequence*
   (Premiere Pro and DaVinci Resolve open it; Final Cut Pro 10/11 reads only
   FCPXML and needs a converter such as 7toX) referencing the originals
   through the profile, in the order and with the in/out points chosen.

Everything here reads the catalogue and the originals. Originals are never
served over the connector — they open through the share on the workstation;
what downloads is the 1080p proxy, which is plenty for an agent to cut,
caption or preview.

The two builders write one thing: the timeline they made, as a new file
(`nle/output.py`). They used to answer with the XML itself, 30 to 115 KB a
call, which Claude read and then saved to the share by hand. The answer is
now the file's path and a few lines about the cut.

Where the file goes depends on what the token may do (`_save`):

- A token with the `export` scope: the library's output folder, or the
  place `output_path` names inside a library. Writing into a library needs
  `export`, the scope that already means "have the server produce a new
  file"; a token without it is refused an `output_path` before anything is
  built.
- A token without it: FrameFound's own data folder, never a library.
- `return_xml` with no `output_path` is the old answer exactly: the XML in
  the answer and no file anywhere, for any token. The chat panel calls the
  builders this way and hands the XML to the operator as a download.
"""

import uuid
from typing import Any

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult
from pydantic import BaseModel, Field
from sqlalchemy import select

from framefound.api.v1.selects import MomentIn, SelectOut, SelectsResult
from framefound.db.models import (
    Asset,
    Derivative,
    Frame,
    Library,
    PathMapping,
    Transcript,
    TranscriptSegment,
)
from framefound.mcp import compact
from framefound.mcp.auth import Principal, open_session, principal
from framefound.media import transcript_fixes
from framefound.nle import fcp7, output, revise, roughcut
from framefound.nle.roughcut import DEFAULT_STILL_S as DEFAULT_STILL_S
from framefound.nle.roughcut import MAX_CUTS as MAX_CUTS
from framefound.nle.roughcut import CutIn as CutIn
from framefound.nle.roughcut import RoughCut as RoughCut
from framefound.nle.selects import (
    DEFAULT_HANDLES_S,
    DEFAULT_MAX_PICTURE_S,
    DEFAULT_MAX_SPEECH_S,
    Order,
    scene_groups,
    scene_ranges,
)

log = structlog.get_logger()

MAX_SEGMENTS = 2000
# A builder's short answer is held to about this many bytes: the list of
# selects is what grows, and it gives way first (`_select_lines`).
ANSWER_BYTES = 3800
# How many file names one line of an answer spells out before counting.
MAX_NAMED = 10
READ_ONLY_ACCOUNT = (
    "Not written to a file: this token belongs to a read-only account, which may not "
    "write to the share."
)
# The label of the box on the Security page (apps/web PanelTokensCard.tsx).
# A token's scopes are chosen when it is made and cannot be changed after,
# so the next step is a new token.
# Ends the note of an answer that carries the XML because no file was made.
XML_HERE = "The XML is in this answer instead."
GRANT_EXPORT = 'a token made with "Allow export" ticked on the Security page'
# The name `chat.tools.principal_for` gives the chat panel's caller. Used
# only to choose words: the panel hands a timeline over as a download.
CHAT_PANEL = "chat panel"
# How a downloaded link is described to the agent, per derivative kind.
DOWNLOADS = {
    "proxy": "1080p H.264 MP4 of the video, with sound — download this to cut or caption",
    "poster": "a still from the video",
    "preview": "a large JPEG of the photograph",
    "thumbnail": "a small preview image",
    "subtitle": "WebVTT captions from the transcript",
    "waveform": "an image of the audio's waveform",
}


# --- shapes ------------------------------------------------------------------


class ProfileOut(BaseModel):
    name: str
    platform: str = Field(description="windows, macos or linux")
    libraries: dict[str, str] = Field(description="Library name -> where this machine sees it")


class LocalPath(BaseModel):
    profile: str
    platform: str
    path: str


class MediaFiles(BaseModel):
    id: str
    filename: str
    media_type: str
    duration_s: float | None
    fps: float | None
    width: int | None
    height: int | None
    has_audio: bool
    local_paths: list[LocalPath] = Field(
        description="The original, as each workstation profile opens it"
    )
    downloads: dict[str, str] = Field(description="Signed links (12 hours) per derivative")
    about_downloads: dict[str, str]
    note: str


class Cue(BaseModel):
    start_s: float
    end_s: float
    text: str


class CorrectionLine(BaseModel):
    at_s: float
    before: str
    after: str


class CorrectionResult(BaseModel):
    id: str
    filename: str
    applied: bool
    cues: int = Field(description="Cues changed, or that would change")
    examples: list[CorrectionLine] = Field(description="The first few, before and after")
    note: str


class TranscriptResult(BaseModel):
    id: str
    filename: str
    state: str = Field(description="speech, no_speech, or none (not transcribed)")
    language: str | None
    model: str | None
    cues: list[Cue]
    truncated: bool
    captions_url: str | None = Field(description="Signed WebVTT link, when captions exist")


class Scene(BaseModel):
    scene: int
    start_s: float
    end_s: float
    frame_ms: int = Field(description="The scene's picture: look at it with view_media(id, ts_ms)")
    sampled_ms: list[int] = Field(
        description="Every sampled moment inside the scene; any can be passed to view_media"
    )
    frame_url: str | None = Field(
        description="Signed link to the picture, for a person on the network to open"
    )
    windows: list[str] = Field(
        default_factory=list,
        description=(
            "The shot windows inside this scene, one compact line each: "
            "in–out, move, smoothness, subject energy, light, subjects"
        ),
    )


class ScenesResult(BaseModel):
    id: str
    filename: str
    duration_s: float | None
    scenes: list[Scene]
    note: str


class RoughCutFile(RoughCut):
    """build_rough_cut's answer with the XML in it (`return_xml`): what the
    tool answered before timelines were written to a file, and where the
    file went."""

    file: output.Written


class SelectsFile(SelectsResult):
    """build_selects's answer with the XML in it (`return_xml`), likewise."""

    file: output.Written


# --- helpers -----------------------------------------------------------------


def _signed(base: str, asset_id: uuid.UUID, kind: str, query: str = "") -> str | None:
    from framefound.mcp.server import _media_url

    url = _media_url(base, asset_id, kind)
    if url is None:
        return None
    if query:
        path, _, signature = url.partition("?")
        return f"{path}?{query}&{signature}"
    return url


async def _asset(db: Any, asset_id: str) -> Asset:
    from framefound.mcp.server import _asset as find

    return await find(db, asset_id)


async def _profile_map(db: Any, profile: str | None) -> dict[uuid.UUID, tuple[Any, Any]]:
    try:
        return await roughcut.profile_map(db, profile)
    except roughcut.CutError as exc:
        raise ToolError(str(exc)) from exc


# One rule for a path and for sound, shared with the cut writer.
_local_path = roughcut.local_path
_has_audio = roughcut.has_audio


# --- a built timeline: where it goes, and what the answer says ------------------


def _may_write(who: Principal) -> bool:
    """Whether this caller may have a timeline written into a library: the
    token has the `export` scope and its account is not read-only. A token
    is never stronger than its account, and a read token must not be able
    to make files and folders on the share."""
    return who.can_export


def _refuse_output_path(who: Principal, output_path: str | None) -> None:
    """Refuse `output_path` from a caller who may not write into a library.
    Called before anything is built, so no cut is recorded for a file that
    was never made. Each refusal gives the reason and what to do next."""
    if not (output_path and output_path.strip()) or _may_write(who):
        return
    if who.token_name == CHAT_PANEL:
        raise ToolError(
            "The chat panel does not write into a library, so output_path cannot be used "
            "here and nothing was built. Call again without output_path: the timeline is "
            "handed to the operator as a download in this chat."
        )
    if who.role == "readonly":
        raise ToolError(
            "output_path writes the timeline into a library, and this token belongs to a "
            "read-only account, which may not. Nothing was built. Call again without "
            "output_path: the XML comes back in the answer."
        )
    raise ToolError(
        "output_path writes the timeline into a library, and this token does not have "
        f"Export. Nothing was built. Next: use {GRANT_EXPORT}; or call again without "
        "output_path to have the file kept in FrameFound's data folder; or pass "
        "return_xml=true to get the XML itself."
    )


async def _place(
    db: Any, output_path: str | None, home: uuid.UUID | None, profile: str | None
) -> output.Destination:
    try:
        return await output.destination(db, output_path, library_id=home, profile=profile)
    except output.OutputError as exc:
        raise ToolError(str(exc)) from exc


async def _first_library(db: Any, cuts: list[CutIn]) -> uuid.UUID | None:
    """The library the cut's first clip is in, before the cut is built. None
    when that clip cannot be found: the build then says what is wrong with
    it, in the words it always has."""
    from framefound.mcp.server import _asset_key

    if not cuts:
        return None
    try:
        key = await _asset_key(db, cuts[0].id)
    except ToolError:
        return None
    found: uuid.UUID | None = await db.scalar(select(Asset.library_id).where(Asset.id == key))
    return found


async def _clips_used(db: Any, refs: list[str]) -> tuple[uuid.UUID | None, list[str]]:
    """For a cut that was just built: the library its first clip is in, and
    the clips that are not on the share now, each named once in the order
    they are used. The cut is still written with them in it (they relink
    when the share is back), so the answer has to name them."""
    from framefound.mcp.server import _asset_key

    keys = {ref: await _asset_key(db, ref) for ref in dict.fromkeys(refs)}
    rows = (
        await db.execute(
            select(Asset.id, Asset.library_id, Asset.filename, Asset.availability).where(
                Asset.id.in_(set(keys.values()))
            )
        )
    ).all()
    by_id = {row.id: row for row in rows}
    first = by_id.get(keys[refs[0]])
    offline = [
        by_id[key].filename
        for key in keys.values()
        if key in by_id and by_id[key].availability != "online"
    ]
    return (first.library_id if first is not None else None), list(dict.fromkeys(offline))


async def _selects_library(
    db: Any, result: SelectsResult, timeline: output.Timeline | None, profile: str | None
) -> uuid.UUID | None:
    """The library the first select's clip is in.

    The answer names a clip by its file name, and a camera's names repeat:
    DJI_0027.MP4 is in more than one library. Where it is, the first file
    in the document settles which one is meant, since the bin lists the
    clips in the order the selects use them.
    """
    if not result.selects:
        return None
    rows = (
        await db.execute(
            select(Asset, Library)
            .join(Library, Library.id == Asset.library_id)
            .where(Asset.filename == result.selects[0].filename)
        )
    ).all()
    if len({library.id for _, library in rows}) > 1 and timeline is not None:
        profiles = await _profile_map(db, profile)
        for asset, library in rows:
            path = _local_path(asset, profiles) if profiles else None
            path = path or f"{library.root_path.rstrip('/')}/{asset.relative_path}"
            if fcp7.file_url(path) == timeline.first_file:
                found: uuid.UUID = library.id
                return found
    return rows[0][1].id if rows else None


async def _save(
    db: Any,
    who: Principal,
    xml: str,
    *,
    filename: str,
    title: str,
    tool: str,
    where: output.Destination | None,
    output_path: str | None,
    return_xml: bool,
    home: uuid.UUID | None,
    profile: str | None,
    detail: dict[str, Any],
) -> output.Written:
    """Put the timeline where this caller's go, and say where that is.

    `output_path` (already refused for a caller without Export): into the
    library. `return_xml` alone: no file at all, as the tools answered
    before files were written. Neither: the library's output folder with
    Export, FrameFound's data folder without, and for a read-only account
    no file.
    """
    asked = bool(output_path and output_path.strip())
    if return_xml and not asked:
        if who.token_name == CHAT_PANEL:
            note = (
                "The timeline is handed over as a download in this chat; nothing was "
                "written to the library."
            )
        else:
            note = (
                "Not written to a file: return_xml gives the XML in this answer and writes no file."
            )
        return output.Written(path=None, note=note)
    if who.role == "readonly":
        return output.Written(path=None, note=f"{READ_ONLY_ACCOUNT} {XML_HERE}")
    saved: dict[str, Any] = {
        "filename": filename,
        "tool": tool,
        "title": title,
        "actor": who.user_id,
        "by": who.token_name,
        "detail": detail,
    }
    if _may_write(who):
        if where is None:
            where = await _place(db, output_path, home, profile)
        written = await output.write(db, where, xml, **saved)
    else:
        library = await db.scalar(select(Library.name).where(Library.id == home)) if home else None
        written = await output.keep(db, xml, library=library or "", **saved)
        if written.path is not None:
            written.note = " ".join(
                said
                for said in (
                    f"Written to {written.path}.",
                    written.note,
                    "That is FrameFound's data folder on the server, not the library, because "
                    f"this token does not have Export. With {GRANT_EXPORT}, timelines go to "
                    "the library's output folder instead. return_xml=true gives the XML "
                    "itself.",
                )
                if said
            )
    if written.path is None:
        written.note += f" {XML_HERE}"
    return written


def _with_xml(model: RoughCutFile | SelectsFile) -> CallToolResult:
    """The whole structure, XML included, as the tool answered before."""
    return compact.structured(model)


def _names(names: list[str]) -> str:
    more = len(names) - MAX_NAMED
    return ", ".join(names[:MAX_NAMED]) + (f" (+{more} more)" if more > 0 else "")


def _where_lines(written: output.Written, profile: str | None) -> list[str]:
    """Where the file is, for the short answer."""
    if written.path is None or written.fallback:
        return [written.note]
    lines = [f"Written to {written.path}"]
    named = (profile or "").strip()
    if written.local_path:
        lines.append(f"On {named}: {written.local_path}")
    if written.note:
        lines.append(written.note)
    if named and not written.local_path:
        # No path on that computer, so "import it" would send the editor
        # looking for a file they cannot reach: the next step instead.
        library = written.library or "that library"
        lines.append(
            f"Profile {named!r} has no folder for {library}, so there is no path to this "
            f"file on that computer. Next: add a folder for {library} to profile {named!r} "
            "on the Libraries page, or pass output_path inside a library that profile has."
        )
    else:
        lines.append("Import it in Premiere Pro (File > Import) or Resolve (Import > Timeline).")
    return lines


def _sequence_line(timeline: output.Timeline | None, handles: bool = False) -> list[str]:
    if timeline is None:
        return []
    line = f"Sequence: {timeline.frames} frames at {timeline.rate} fps"
    if handles:
        line += f" ({timeline.seconds:.1f}s with handles)"
    return [line + "."]


def _rough_cut_said(
    result: RoughCut, written: output.Written, timeline: output.Timeline | None, offline: list[str]
) -> list[str]:
    """build_rough_cut's short answer: what was made, where it is, its place
    in cut history, and every clip that will import offline."""
    lines = [f"Rough cut {result.title!r}: {result.note}", *_sequence_line(timeline)]
    lines += _where_lines(written, result.profile)
    if result.recorded:
        lines.append(f"Cut id {result.cut_id}, version {result.version}.")
    else:
        lines.append("Not in cut history: recent_cuts will not list it.")
    if result.unmapped:
        lines.append(f"No path, so offline until relinked: {_names(result.unmapped)}")
    if offline:
        lines.append(f"Not on the share now, so offline until it is back: {_names(offline)}")
    return lines


async def _build_and_save(
    db: Any,
    who: Principal,
    title: str,
    cuts: list[CutIn],
    *,
    profile: str | None,
    still_s: float = DEFAULT_STILL_S,
    client: str | None = None,
    record: bool = True,
    parent: str | None = None,
    output_path: str | None = None,
    return_xml: bool = False,
    snap_to_speech: bool = False,
    narration: str | None = None,
    music: str | None = None,
    music_gain_db: float | None = None,
    also: list[str] | None = None,
) -> CallToolResult:
    """build_rough_cut from its arguments to its answer, in a session the
    caller holds: where the file may go is settled first, the cut is built
    and recorded, the file is written, and the short answer is made.
    `also` is more lines for that answer (what `revise_cut` changed)."""
    _refuse_output_path(who, output_path)
    where: output.Destination | None = None
    if output_path and output_path.strip():
        # Read before the cut is built: a path that is refused must
        # not leave a cut in history for a file that was never made.
        if profile and profile.strip():
            await _profile_map(db, profile)
        first = await _first_library(db, cuts)
        if first is not None:
            where = await _place(db, output_path, first, profile)
    try:
        result = await roughcut.build_rough_cut(
            db,
            title,
            cuts,
            profile=profile,
            still_s=still_s,
            client=client,
            record=record,
            created_by=who.user_id,
            by=who.token_name,
            parent=parent,
            snap_to_speech=snap_to_speech,
            narration=narration,
            music=music,
            music_gain_db=music_gain_db,
        )
    except roughcut.CutError as exc:
        raise ToolError(str(exc)) from exc
    home, offline = await _clips_used(db, [cut.id for cut in cuts])
    written = await _save(
        db,
        who,
        result.xml,
        filename=result.filename,
        title=result.title,
        tool="build_rough_cut",
        where=where,
        output_path=output_path,
        return_xml=return_xml,
        home=home,
        profile=profile,
        detail={
            "cuts": result.cuts,
            "cut_id": result.cut_id,
            # A timeline that carries a generated voice says so in
            # the record of its export too (ADR-0029).
            **({"synthetic_voice": result.narration["id"]} if result.narration is not None else {}),
        },
    )
    if return_xml or written.path is None:
        return _with_xml(RoughCutFile(**result.model_dump(), file=written))
    said = _rough_cut_said(result, written, output.read_timeline(result.xml), offline)
    said += also or []
    return compact.table(said[0], said[1:])


def _seconds(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _select_lines(selects: list[SelectOut], room: int) -> list[str]:
    """One line per select: its clip, the in and out that were taken, the
    time or times asked for, and its name, in at most `room` bytes.

    The name is what gives way. Where every line cannot carry the whole
    name, each carries as much of its reason as fits; where even the bare
    lines do not fit, the first ones are listed and the rest are counted.
    The file holds them all either way.
    """
    bare = []
    for number, pick in enumerate(selects, start=1):
        asked = [marker.at_s for marker in pick.markers] or [pick.at_s]
        at = " ".join(_seconds(value) for value in asked[:6])
        if len(asked) > 6:
            at += f" +{len(asked) - 6}"
        bare.append(
            f"{number} {pick.filename} {_seconds(pick.in_s)}-{_seconds(pick.out_s)} at {at}"
        )
    full = [f"{line} | {pick.name}" for line, pick in zip(bare, selects, strict=True)]
    if _size(full) <= room:
        return full
    each = (room - _size(bare)) // max(len(bare), 1) - 4
    if each >= 12:
        short = [_cut_to(pick.reason, each) for pick in selects]
        return [
            f"{line} | {reason}" if reason else line
            for line, reason in zip(bare, short, strict=True)
        ]
    if _size(bare) <= room:
        return bare
    kept: list[str] = []
    for line in bare:
        if _size([*kept, line]) > room - 60:
            break
        kept.append(line)
    left = len(bare) - len(kept)
    return [*kept, f"... and {left} more, not listed here; the file has every one."]


def _size(lines: list[str]) -> int:
    return sum(len(line.encode()) + 1 for line in lines)


def _cut_to(text: str, size: int) -> str:
    """`text` on one line, in at most `size` bytes."""
    words = " ".join(text.split())
    if len(words.encode()) <= size:
        return words
    while len(words.encode()) > size - 3:
        words = words[:-1]
    return words.rstrip() + "..."


def _selects_said(
    result: SelectsResult, written: output.Written, timeline: output.Timeline | None
) -> list[str]:
    """build_selects's short answer: what was made, where it is, what was
    left out, and a line per select so the in and out that were taken can be
    checked against the time that was asked for."""
    lines = [f"Selects {result.title!r}: {result.note}", *_sequence_line(timeline, handles=True)]
    if len(result.offline) > MAX_NAMED:
        lines.append(f"{len(result.offline)} clips in all are not on the share now.")
    lines += _where_lines(written, result.profile)
    lines.append("# clip in-out at (seconds; at is the time asked for) | name")
    return [*lines, *_select_lines(result.selects, ANSWER_BYTES - _size(lines))]


# --- the tools ---------------------------------------------------------------


def register(server: MCPServer) -> None:
    @server.tool()
    async def path_profiles() -> list[ProfileOut]:
        """The workstation path profiles: how each computer (a Windows PC, a
        Mac) sees the libraries. Pass a profile's name as `profile` to
        get_media_files or build_rough_cut to get paths that open on that
        machine. Ask the person which computer they are on if unsure."""
        principal()
        async with open_session() as db:
            rows = (
                await db.execute(
                    select(PathMapping, Library)
                    .join(Library, Library.id == PathMapping.library_id)
                    .order_by(PathMapping.profile_name, Library.name)
                )
            ).all()
        grouped: dict[str, ProfileOut] = {}
        for mapping, library in rows:
            entry = grouped.setdefault(
                mapping.profile_name,
                ProfileOut(name=mapping.profile_name, platform=mapping.platform, libraries={}),
            )
            entry.libraries[library.name] = mapping.mapped_prefix
        return list(grouped.values())

    @server.tool()
    async def get_media_files(id: str, profile: str | None = None) -> MediaFiles:
        """How to get at one item's media: the original's path on each
        workstation (or just `profile`'s), and signed download links for the
        proxy, poster, captions and previews. Originals are not downloadable;
        they open from the share on a machine that has it mounted."""
        who = principal()
        async with open_session() as db:
            asset = await _asset(db, id)
            if profile and profile.strip():
                wanted = await _profile_map(db, profile)
                mappings = [
                    (mapping, library)
                    for library_id, (mapping, library) in wanted.items()
                    if library_id == asset.library_id
                ]
            else:
                mappings = [
                    (row[0], row[1])
                    for row in (
                        await db.execute(
                            select(PathMapping, Library)
                            .join(Library, Library.id == PathMapping.library_id)
                            .where(PathMapping.library_id == asset.library_id)
                            .order_by(PathMapping.profile_name)
                        )
                    ).all()
                ]
            kinds = (
                (
                    await db.execute(
                        select(Derivative.kind).where(
                            Derivative.asset_id == asset.id, Derivative.status == "ready"
                        )
                    )
                )
                .scalars()
                .all()
            )
        local: list[LocalPath] = []
        for mapping, library in mappings:
            path = _local_path(asset, {asset.library_id: (mapping, library)})
            if path:
                local.append(
                    LocalPath(profile=mapping.profile_name, platform=mapping.platform, path=path)
                )
        downloads = {
            str(kind): url
            for kind in kinds
            if str(kind) in DOWNLOADS and (url := _signed(who.base_url, asset.id, str(kind)))
        }
        note = (
            "Use the proxy link to download the video for cutting; use a local path to "
            "open the full-quality original on that computer."
            if asset.media_type == "video"
            else "Use a local path to open the original on that computer."
        )
        if not local:
            note += " No workstation profile covers this library yet."
        return MediaFiles(
            id=str(asset.id),
            filename=asset.filename,
            media_type=asset.media_type,
            duration_s=asset.duration_s,
            fps=asset.fps,
            width=asset.width,
            height=asset.height,
            has_audio=_has_audio(asset),
            local_paths=local,
            downloads=downloads,
            about_downloads={kind: DOWNLOADS[kind] for kind in downloads},
            note=note,
        )

    @server.tool()
    async def get_transcript(
        id: str, start_s: float | None = None, end_s: float | None = None
    ) -> TranscriptResult:
        """Everything said in a video or recording, as timed cues (seconds).
        Narrow with start_s/end_s for a long one. Use the cue times as in/out
        points for build_rough_cut to cut a quote on its words."""
        who = principal()
        async with open_session() as db:
            asset = await _asset(db, id)
            transcript = (
                await db.execute(select(Transcript).where(Transcript.asset_id == asset.id))
            ).scalar_one_or_none()
            cues: list[Cue] = []
            truncated = False
            if transcript is not None:
                query = select(TranscriptSegment).where(
                    TranscriptSegment.transcript_id == transcript.id
                )
                if start_s is not None:
                    query = query.where(TranscriptSegment.end_ms >= int(start_s * 1000))
                if end_s is not None:
                    query = query.where(TranscriptSegment.start_ms <= int(end_s * 1000))
                rows = (
                    (
                        await db.execute(
                            query.order_by(TranscriptSegment.start_ms).limit(MAX_SEGMENTS + 1)
                        )
                    )
                    .scalars()
                    .all()
                )
                truncated = len(rows) > MAX_SEGMENTS
                cues = [
                    Cue(start_s=row.start_ms / 1000, end_s=row.end_ms / 1000, text=row.text)
                    for row in rows[:MAX_SEGMENTS]
                ]
            has_captions = (
                await db.execute(
                    select(Derivative.id).where(
                        Derivative.asset_id == asset.id,
                        Derivative.kind == "subtitle",
                        Derivative.status == "ready",
                    )
                )
            ).first() is not None
        if transcript is None:
            state = "none"
        else:
            state = "speech" if transcript.segment_count else "no_speech"
        return TranscriptResult(
            id=str(asset.id),
            filename=asset.filename,
            state=state,
            language=transcript.language if transcript else None,
            model=transcript.model_name if transcript else None,
            cues=cues,
            truncated=truncated,
            captions_url=_signed(who.base_url, asset.id, "subtitle") if has_captions else None,
        )

    @server.tool()
    async def correct_transcript(
        id: str,
        find: str,
        replace: str,
        apply: bool = False,
        at_s: float | None = None,
        remember: bool = False,
    ) -> CorrectionResult:
        """Put a wrongly heard word or name right in one file's transcript
        ("Malik" -> "Mallick"). `find` matches whole words whatever their
        capitals. Reports first: without apply it says how many cues would
        change and shows a few; call again with apply=true to make the
        change. at_s narrows it to the cue being said at that second.
        remember=true also adds the pair to the library's glossary so later
        files are spelled right (administrators only). What was heard is kept, and a corrected
        transcript is not replaced by a later re-transcription. Needs the
        'tag' scope."""
        who = principal()
        if not who.can_tag:
            raise ToolError(
                "This token cannot change transcripts. Create one on the Security page "
                "with the 'tag' scope (and not for a read-only account)."
            )
        if remember and who.role != "admin":
            # The glossary is a library setting: as on the library page and
            # in the API, only an administrator changes it.
            raise ToolError(
                "Only an administrator can add to a library's glossary. "
                "Call again without remember to correct this file alone."
            )
        async with open_session() as db:
            asset = await _asset(db, id)
            try:
                report = await transcript_fixes.correct(
                    db,
                    asset,
                    find,
                    replace,
                    apply=apply,
                    at_ms=None if at_s is None else int(at_s * 1000),
                    remember=remember,
                )
            except transcript_fixes.CannotCorrect as err:
                raise ToolError(str(err)) from err
            if apply and (report.segments or report.added_to_glossary):
                log.info(
                    "mcp.transcript_corrected",
                    asset_id=str(asset.id),
                    cues=report.segments,
                    user_id=str(who.user_id),
                )
        if not report.segments:
            note = "No cue has those words"
            note += " at that moment." if at_s is not None else "."
        elif apply:
            note = f"Changed {report.segments} cue(s)."
        else:
            note = f"Would change {report.segments} cue(s). Call again with apply=true."
        if report.added_to_glossary:
            note += (
                " Added to the library's glossary."
                if apply
                else " Would also be added to the library's glossary."
            )
        return CorrectionResult(
            id=str(asset.id),
            filename=asset.filename,
            applied=apply and bool(report.segments or report.added_to_glossary),
            cues=report.segments,
            examples=[
                CorrectionLine(
                    at_s=line.at_ms / 1000, before=line.before[:200], after=line.after[:200]
                )
                for line in report.examples
            ],
            note=note,
        )

    @server.tool()
    async def get_scenes(id: str) -> ScenesResult:
        """A video's shots: where each scene starts and ends (seconds). Use
        them to choose b-roll and in/out points. To see a scene, call
        view_media(id, ts_ms=frame_ms) — it returns the picture itself, and
        any of `sampled_ms` shows another moment inside the shot. frame_url
        is a link for the person, not something you can open."""
        who = principal()
        async with open_session() as db:
            asset = await _asset(db, id)
            if asset.media_type != "video":
                raise ToolError(f"{asset.filename} is a {asset.media_type}, not a video")
            rows = (
                await db.execute(
                    select(Frame.ts_ms, Frame.scene_number)
                    .where(Frame.asset_id == asset.id)
                    .order_by(Frame.ts_ms)
                )
            ).all()
            from framefound.mcp.shots import window_line, windows_for

            windows = (await windows_for(db, [asset.id])).get(asset.id, [])
        duration = asset.duration_s
        # One grouping for this tool and for build_selects (nle/selects.py),
        # so "the scene holding this frame" means the same in both.
        groups, numbered = scene_groups((int(ts), scene) for ts, scene in rows)

        def inside(start_s: float, end_s: float) -> list[str]:
            """The shot windows that overlap this scene."""
            start_ms, end_ms = round(start_s * 1000), round(end_s * 1000)
            return [
                window_line(w)
                for w in windows
                if min(w.end_ms, end_ms) - max(w.start_ms, start_ms) > 0
            ]

        scenes = [
            Scene(
                scene=position + 1,
                start_s=start_s,
                end_s=end_s,
                frame_ms=sampled[0],
                sampled_ms=sampled,
                frame_url=_signed(who.base_url, asset.id, "frame", f"ts={sampled[0]}"),
                windows=inside(start_s, end_s),
            )
            for position, (sampled, (start_s, end_s)) in enumerate(
                zip(groups, scene_ranges(groups, duration), strict=True)
            )
        ]
        note = (
            "Scene changes as detected."
            if numbered
            else "No scene detection for this clip; these are evenly sampled moments."
        )
        if not scenes:
            note = "No frames have been sampled from this video yet."
        if windows:
            note += (
                " Each scene lists its shot windows (camera moves, smoothness at 100%); "
                "find_shots searches them across clips and at other speeds."
            )
        return ScenesResult(
            id=str(asset.id),
            filename=asset.filename,
            duration_s=duration,
            scenes=scenes,
            note=note,
        )

    @server.tool()
    async def build_rough_cut(
        title: str,
        cuts: list[CutIn],
        profile: str | None = None,
        still_s: float = DEFAULT_STILL_S,
        client: str | None = None,
        record: bool = True,
        parent: str | None = None,
        output_path: str | None = None,
        return_xml: bool = False,
        snap_to_speech: bool = False,
        narration: str | None = None,
        music: str | None = None,
        music_gain_db: float | None = None,
    ) -> CallToolResult:
        """Lay clips end to end into an FCP7 XML sequence that Premiere Pro
        and DaVinci Resolve open as a timeline (Final Cut Pro 10/11 cannot:
        it needs the file converted to FCPXML first, e.g. with 7toX, so say
        so rather than promising a Final Cut timeline). Each cut is an asset
        id with in_s/out_s in seconds of its source (a photograph is held for
        out_s - in_s, or `still_s`). Pass the `profile` of the computer that
        will open it (path_profiles) so the clips link to the originals there.

        The timeline is written to a file and the answer is short text: the
        file's path (and its path on the profile's computer), the cuts, the
        length in seconds and frames, the cut's id and version, and any clip
        that has no path or is offline. With a token that has Export, the
        file goes to the output folder of the library the first clip is in
        (`_framefound` at its root unless the library names another), named
        after the title, or to `output_path`: a folder, or a name ending
        .xml, inside a library, as a path on the profile's computer, a path
        on the server, or one relative to that library's root; a bare name
        goes to the output folder under that name. Folder names starting
        with a dot are refused. Nothing is overwritten: a taken name gets
        " (2)". Without Export the file is kept in FrameFound's data folder
        on the server, never in a library, and `output_path` is refused.
        `return_xml: true` returns the XML and the full structure in the
        answer, as this tool answered before, and writes no file unless
        `output_path` is passed too; you rarely need it.

        Each cut built is recorded in cut history (title, date, client,
        every piece's in/out and the shot it came from), which recent_cuts
        summarises and find_shots uses to flag or skip shots already used.
        `client` defaults to the library most pieces come from; pass
        `record: false` for a throwaway draft.

        A piece that is mostly speech gets a clip level that brings it to
        its library's dialogue loudness (-22 LUFS unless the library says
        otherwise); the answer says how many pieces and by how much. It is
        an ordinary clip volume the editor can change.

        `snap_to_speech: true` moves each in or out point that is within
        0.6 s of the start or end of a line of speech into the gap beside
        that line (a few frames before its first sound, a little after its
        last), so a bite cut at a transcript's times does not clip a word.
        Points further from any line stay as given; the answer counts the
        ones moved. Off unless asked for.

        `parent` is the id of a cut this one revises: the new cut is kept
        beside it as the next version and neither is replaced. A local
        draft's id is in the review request about it (recent_cuts does not
        list a draft that was never downloaded); a finished cut's id is in
        recent_cuts with verbose.

        `narration` is a reading the Speaker made (AI models, Speaker): its
        name there, or its id. The file is laid whole on a third audio
        track from the first frame, and its clip is named and marked
        "Synthetic voice"; that mark is not optional. It is not fitted to
        the picture: the answer gives both lengths and the editor decides.
        A reading kept on the server because the library's folder could
        not be written is refused, since no editing computer can open it.

        `music` is the id of a sound file in a library (find_media with
        media_type "audio"). It is laid under the cut from the first frame
        on two more audio tracks, left and right, linked so Premiere
        handles them as one stereo clip, and it stops where the picture
        stops. `music_gain_db` sets its level (say -18 under speech);
        left out, it plays as recorded and the editor rides it. Cut
        history keeps it, so a later download or revise_cut has it too."""
        who = principal()
        async with open_session() as db:
            return await _build_and_save(
                db,
                who,
                title,
                cuts,
                music=music,
                music_gain_db=music_gain_db,
                profile=profile,
                still_s=still_s,
                client=client,
                record=record,
                parent=parent,
                output_path=output_path,
                return_xml=return_xml,
                snap_to_speech=snap_to_speech,
                narration=narration,
            )

    @server.tool()
    async def revise_cut(
        cut: str,
        changes: list[revise.ChangeIn] | None = None,
        title: str | None = None,
        profile: str | None = None,
        output_path: str | None = None,
        snap_to_speech: bool = False,
        music: str | None = None,
        music_gain_db: float | None = None,
    ) -> CallToolResult:
        """Change a cut that is in cut history without sending every piece
        again: the pieces are read from history, `changes` are applied, and
        the result is built as build_rough_cut builds it and kept as the
        next version beside the cut it came from. Neither replaces the
        other, so a revision can always be compared with what it revised.

        Called with no `changes`, it lists the cut's pieces, numbered from
        1, with each clip's id, in and out: read that first. Every change
        names a piece by its number in that list, whatever the other
        changes do, so their order does not matter (moves are made last,
        in the order given):

        - `{"do": "drop", "piece": 3}`
        - `{"do": "trim", "piece": 4, "in_s": 12.5}` (or `out_s`, or both)
        - `{"do": "swap", "piece": 5, "id": "<clip>", "in_s": 2, "out_s": 6}`
        - `{"do": "add", "piece": 5, "id": "<clip>", "in_s": 0, "out_s": 4}`
          puts a new piece after piece 5 (`"piece": 0` puts it first)
        - `{"do": "move", "piece": 9, "to": 1}` gives it that place in the
          revised cut

        `note` on a trim, swap or add sets the piece's marker. A piece
        whose clip has left the catalogue is left out and named. One
        change for a piece (a move may come with another).

        `cut` is an id from recent_cuts, or from the review request about a
        local draft. `title` renames the new version; left out, it keeps
        the cut's. `profile`, `output_path` and `snap_to_speech` are as in
        build_rough_cut, and the answer is the same short text with a
        line for what was changed. Dialogue levels are worked out afresh,
        and a reading or music under the cut is carried over. `music` puts
        another song under it and `music_gain_db` changes its level, as
        in build_rough_cut; a change of music alone still needs one change
        to a piece."""
        who = principal()
        async with open_session() as db:
            try:
                found = await roughcut.find_cut(db, cut)
            except roughcut.CutError as err:
                raise ToolError(str(err)) from err
            short = compact.short_id(found.id)
            if not changes:
                entries, _missing = await revise.pieces_of(db, found)
                return compact.table(
                    f"Cut {short} {found.title!r}, version {found.version}: "
                    f"{len(entries)} piece(s). Nothing was changed; give `changes` to revise it.",
                    revise.listing(entries),
                )
            try:
                revision = await revise.revise(db, found, changes)
            except revise.ReviseError as err:
                raise ToolError(f"{err} Nothing was built.") from err
            also = [f"Revises cut {short}, version {found.version}. " + " ".join(revision.said)]
            if revision.missing:
                also.append(
                    "No longer in the catalogue, left out: " + ", ".join(revision.missing[:6])
                )
            return await _build_and_save(
                db,
                who,
                (title or "").strip() or found.title,
                revision.cuts,
                profile=profile,
                client=found.client or None,
                parent=str(found.id),
                output_path=output_path,
                snap_to_speech=snap_to_speech,
                narration=str(found.narration_id) if found.narration_id is not None else None,
                music=music if music and music.strip() else await roughcut.kept_music(db, found),
                music_gain_db=music_gain_db if music_gain_db is not None else found.music_gain_db,
                also=also,
            )

    @server.tool()
    async def build_selects(
        title: str,
        query: str | None = None,
        moments: list[MomentIn] | None = None,
        library: str | None = None,
        profile: str | None = None,
        handles_s: float = DEFAULT_HANDLES_S,
        max_moment_s: float = DEFAULT_MAX_PICTURE_S,
        max_speech_s: float = DEFAULT_MAX_SPEECH_S,
        still_s: float = DEFAULT_STILL_S,
        order: Order = "rank",
        limit: int = 25,
        output_path: str | None = None,
        return_xml: bool = False,
    ) -> CallToolResult:
        """A selects reel for Premiere Pro: one FCP7 XML with a bin of the
        source clips (a marker at each selected moment, its comment saying why:
        the sentence said, the tag, or "visual: <query>") and a "Selects"
        sequence stringing the moments end to end with handles. Use it when
        the person wants material to review and cut from, not a finished edit
        (that is build_rough_cut).

        Give `query` to select from a search (what was said gives each whole
        sentence, up to max_speech_s; what it shows gives the detected shot,
        up to max_moment_s; photos hold for still_s), or `moments` you chose
        (asset id plus at_s, or in_s and out_s together). A spoken moment
        takes the sentence being said at at_s; any time inside the sentence
        will do. The time search_media gives for a transcript hit is where
        the sentence that says the query starts, so pass it as it is. A
        transcript cue can hold two sentences, and a cue's start means its
        first. With `query` passed too, a spoken moment with no reason at a
        cue's start takes the sentence of that cue that says the query.
        Moments of one clip close enough to overlap become one select with a
        marker each. Pass the `profile` of the computer that will open it
        (path_profiles): without it every clip imports offline.
        order="captured" runs it by shooting date (year-end videos).
        Spoken selects get a clip level that brings them to the library's
        dialogue loudness, as build_rough_cut's pieces do.

        The XML is written to a file and the answer is short text: the path
        (and the path on the profile's computer), the counts and length,
        anything left out or without a path (tell the person), and a line
        per select: clip, the in-out taken, the time asked for (one per
        marker) and its name. Check there that each select took what you
        meant. With a token that has Export, the file goes to the output
        folder of the library the first select is in (`_framefound` at its
        root unless the library names another), or to `output_path`: a
        folder, or a name ending .xml, inside a library, as a path on the
        profile's computer, on the server, or relative to that library's
        root. Folder names starting with a dot are refused. Nothing is
        overwritten: a taken name gets " (2)". Without Export the file is
        kept in FrameFound's data folder on the server, never in a library,
        and `output_path` is refused. `return_xml: true` returns the XML and
        the full structure (every marker's in, out and words) in the answer,
        as this tool answered before, and writes no file unless
        `output_path` is passed too."""
        from framefound.api.v1.selects import SelectsError, SelectsRequest, assemble

        who = principal()
        _refuse_output_path(who, output_path)
        async with open_session() as db:
            from framefound.mcp.server import _asset_key, _library_id

            if profile and profile.strip():
                await _profile_map(db, profile)  # a clear error for a wrong name
            # The short ids find_media, search_media and find_shots print.
            moments = [
                m.model_copy(update={"id": str(await _asset_key(db, m.id))}) for m in moments or []
            ]
            try:
                request = SelectsRequest(
                    title=title,
                    profile=(profile or "").strip(),
                    query=(query or "").strip(),
                    library_id=await _library_id(db, library),
                    moments=moments,
                    handles_s=min(max(handles_s, 0.0), 10.0),
                    max_moment_s=min(max(max_moment_s, 1.0), 120.0),
                    max_speech_s=min(max(max_speech_s, 2.0), 120.0),
                    still_s=min(max(still_s, 0.5), 60.0),
                    order=order,
                    limit=min(max(limit, 1), 60),
                )
                result = await assemble(db, request)
            except SelectsError as exc:
                raise ToolError(str(exc)) from exc
            timeline = output.read_timeline(result.xml)
            # Nothing is recorded for selects, so a refused output_path
            # leaves nothing behind although it is read after the build.
            home = await _selects_library(db, result, timeline, profile)
            written = await _save(
                db,
                who,
                result.xml,
                filename=result.filename,
                title=result.title,
                tool="build_selects",
                where=None,
                output_path=output_path,
                return_xml=return_xml,
                home=home,
                profile=profile,
                detail={"selects": len(result.selects), "clips": result.clips},
            )
        log.info("mcp.selects", selects=len(result.selects), by=who.token_name)
        if return_xml or written.path is None:
            return _with_xml(SelectsFile(**result.model_dump(), file=written))
        said = _selects_said(result, written, timeline)
        return compact.table(said[0], said[1:])
