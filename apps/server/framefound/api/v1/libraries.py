"""Library management endpoints.

Authorization: reads for any signed-in user; anything that touches paths or
triggers work is admin-only. Library roots are validated against the media
root allowlist — the scanner never accepts arbitrary filesystem paths.
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select

from framefound.auth import service as auth_service
from framefound.auth.deps import CurrentUser, DbDep, SettingsDep, client_ip, require_admin
from framefound.db.models import Asset, AssetTag, Library, PathMapping, Scan, Tag
from framefound.local_models import availability
from framefound.media import capture_time, glossary, loudness, tag_vocabulary
from framefound.scanner import scan as scan_engine
from framefound.scanner.paths import PathValidationError, relative_folder, validate_library_root
from framefound.scanner.proxies import DEFAULT_PATTERN, ProxyPattern
from framefound.storage.stores import STORE_MARKERS

log = structlog.get_logger()
router = APIRouter(prefix="/libraries", tags=["libraries"])

ACTIVE_SCAN_STATUSES = ("pending", "running", "paused")


_WINDOWS_SHAPED = re.compile(r"^([A-Za-z]:[\\/]?|\\\\[^\\]+)")


def prefix_problem(platform: str, prefix: str) -> str | None:
    """Why `prefix` is not a path *that platform* can open, or None if it is.

    Translation decides Windows-or-POSIX from the prefix's shape, so a
    "macos" profile holding `Z:\\` was accepted and quietly handed the Mac
    Windows paths that nothing there can open.

    A plain function, not only a validator: the same rule refuses new
    profiles and *flags* stored ones. As a validator inherited by the
    response model it ran on rows saved before the rule existed, and one
    such row turned the library's profile list into a 500 (review, 2026-11).
    """
    prefix = prefix.strip()
    if platform == "windows" and not _WINDOWS_SHAPED.match(prefix):
        return "A Windows profile needs a drive (Z:\\Photos) or a share (\\\\nas\\Photos)"
    if platform in ("macos", "linux") and not prefix.startswith("/"):
        hint = "/Volumes/Photos" if platform == "macos" else "/mnt/photos"
        return f"A {platform} profile needs an absolute path such as {hint}"
    return None


class PathMappingDraft(BaseModel):
    """A profile's shape, before the platform check — what the PUT accepts,
    so the handler can name the profile that fails it (see there)."""

    profile_name: str = Field(min_length=1, max_length=100)
    platform: str = Field(pattern="^(windows|macos|linux)$")
    mapped_prefix: str = Field(min_length=1, max_length=1024)


class PathMappingIn(PathMappingDraft):
    @model_validator(mode="after")
    def _prefix_fits_platform(self) -> "PathMappingIn":
        problem = prefix_problem(self.platform, self.mapped_prefix)
        if problem:
            raise ValueError(problem)
        self.mapped_prefix = self.mapped_prefix.strip()
        return self


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    root_path: str = Field(min_length=1, max_length=1024)
    read_only: bool = True
    include_extensions: list[str] | None = None
    exclude_globs: list[str] = []
    scan_interval_minutes: int | None = Field(default=None, ge=5)
    watcher_enabled: bool = False
    path_mappings: list[PathMappingIn] = []


# Settings with no "none": null for one of these was stored as it came, and
# the row then failed LibraryOut, so every listing of libraries answered 500
# until the row was mended. Each has the value to send instead. Not here:
# scan_interval_minutes (null is "manual only"), include_extensions (null is
# "the usual ones"), time_zone and output_folder (null clears them).
_NO_NULL = {
    "name": "Send the library's name, or leave name out.",
    "exclude_globs": "Send [] to leave nothing out.",
    "watcher_enabled": "Send true or false.",
    "enabled": "Send true or false.",
    "generate_proxies": "Send true or false.",
    "proxy_resolution": "Send a height from 360 to 2160.",
    "transcribe_enabled": "Send true or false.",
    "proxy_pattern": 'Send "" to turn proxy pairing off.',
    "capture_time_rules": "Send {} for no rules.",
    "hot_folders": "Send [] to turn hot folders off.",
    "glossary": "Send [] for an empty glossary.",
}


def output_folder_problem(folder: str) -> str | None:
    """Why timelines cannot be written to `folder`, or None when they can.

    A scan skips a folder that holds an entry named like one of FrameFound's
    storage markers and flags every file under it missing, and a name that
    starts with a dot is hidden on a Mac. The builders refuse such a name
    when a timeline is written (nle/output.py); this is the same rule at the
    time of saving, when the person who typed it can still be told.
    """
    for part in folder.split("/"):
        if part.startswith(".") or part in STORE_MARKERS:
            return (
                f"The output folder cannot hold a folder named '{part}': FrameFound keeps "
                "names that start with a dot for its own storage, and a scan skips a folder "
                "that holds one. Enter a folder whose name does not start with a dot, such "
                "as Timelines"
            )
    return None


class LibraryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    include_extensions: list[str] | None = None
    exclude_globs: list[str] | None = None
    scan_interval_minutes: int | None = Field(default=None, ge=5)
    watcher_enabled: bool | None = None
    enabled: bool | None = None
    generate_proxies: bool | None = None
    proxy_resolution: int | None = Field(default=None, ge=360, le=2160)
    transcribe_enabled: bool | None = None
    # Where editors' proxies sit beside an original; "" turns pairing off.
    proxy_pattern: str | None = Field(default=None, max_length=200)
    # Have the Looker look at what arrives from now on (framefound/looking).
    look_at_ingest: bool | None = None
    # The zone the cameras' clocks are set to (an IANA name); "" clears it.
    time_zone: str | None = Field(default=None, max_length=64)
    # Folder and camera exceptions to it (media/capture_time.py).
    capture_time_rules: dict[str, Any] | None = None
    # Where new footage lands, listed every few minutes; [] turns that off.
    hot_folders: list[str] | None = Field(default=None, max_length=20)
    # Where built timelines are written, relative to the root; "" clears it.
    output_folder: str | None = Field(default=None, max_length=1024)
    # The names this library's people say: [{"term": ..., "heard_as": [...]}].
    # Used the next time a file is transcribed; existing transcripts change
    # only through `framefound ops glossary --apply`.
    glossary: list[dict[str, Any]] | None = None
    # The loudness (LUFS) dialogue is brought to in built timelines, from
    # -40 to -8. null turns the levelling off: clips play as recorded.
    dialogue_lufs: float | None = None

    @model_validator(mode="after")
    def _no_null_where_there_is_no_none(self) -> "LibraryUpdate":
        # A field left out is "leave it as it is"; only one sent as null is
        # refused. First of the validators, so this is the reason given.
        for field, instead in _NO_NULL.items():
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null. {instead}")
        return self

    @model_validator(mode="after")
    def _proxy_pattern_parses(self) -> "LibraryUpdate":
        if self.proxy_pattern is not None:
            ProxyPattern.parse(self.proxy_pattern)  # ValueError -> 422 with the reason
            self.proxy_pattern = self.proxy_pattern.strip().strip("/")
        return self

    @model_validator(mode="after")
    def _ingest_settings_parse(self) -> "LibraryUpdate":
        # Each raises ValueError with the reason, which becomes a 422.
        if self.time_zone is not None:
            self.time_zone = capture_time.check_zone(self.time_zone)
        if self.capture_time_rules is not None:
            self.capture_time_rules = capture_time.check_rules(self.capture_time_rules)
        if self.hot_folders is not None:
            self.hot_folders = [relative_folder(f, "A hot folder") for f in self.hot_folders]
        if self.output_folder is not None:
            self.output_folder = relative_folder(self.output_folder, "The output folder", True)
            problem = output_folder_problem(self.output_folder)
            if problem:
                raise ValueError(problem)
        if self.glossary is not None:
            # BadGlossary is a ValueError: the reason becomes the 422.
            self.glossary = [entry.stored() for entry in glossary.checked(self.glossary)]
        if self.dialogue_lufs is not None:
            self.dialogue_lufs = loudness.check_target(self.dialogue_lufs)
        return self


class LibraryOut(BaseModel):
    id: uuid.UUID
    name: str
    root_path: str
    read_only: bool
    include_extensions: list[str] | None
    exclude_globs: list[str]
    scan_interval_minutes: int | None
    watcher_enabled: bool
    enabled: bool
    generate_proxies: bool
    proxy_resolution: int
    transcribe_enabled: bool
    proxy_pattern: str = DEFAULT_PATTERN
    last_scan_at: datetime | None
    asset_count: int = 0
    look_at_ingest: bool = False
    # When looking at what arrives was switched on; nothing older is swept.
    look_since: datetime | None = None
    time_zone: str | None = None
    capture_time_rules: dict[str, Any] = {}
    hot_folders: list[str] = []
    output_folder: str | None = None
    glossary: list[dict[str, Any]] = []
    dialogue_lufs: float | None = None

    model_config = {"from_attributes": True}


class ScanRequest(BaseModel):
    """What "Scan now" may carry. Without it the whole library is scanned,
    as it always was."""

    # One folder, relative to the library's root, and everything under it.
    folder: str | None = Field(default=None, max_length=2048)


class ScanOut(BaseModel):
    id: uuid.UUID
    status: str
    # The folder this scan is of; None is the whole library.
    folder: str | None = None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    files_seen: int
    files_new: int
    files_changed: int
    files_moved: int
    files_missing: int
    files_deferred: int
    error: str | None

    model_config = {"from_attributes": True}


async def _get_library(db: DbDep, library_id: uuid.UUID) -> Library:
    library = await db.get(Library, library_id)
    if library is None:
        raise HTTPException(404, "Library not found")
    return library


@router.post("", response_model=LibraryOut, status_code=201, dependencies=[require_admin])
async def create_library(
    body: LibraryCreate, request: Request, db: DbDep, settings: SettingsDep, user: CurrentUser
) -> LibraryOut:
    try:
        resolved = validate_library_root(body.root_path, settings.media_root)
    except PathValidationError as exc:
        raise HTTPException(400, str(exc)) from exc
    duplicate = (
        await db.execute(select(Library).where(Library.name == body.name))
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(409, "A library with that name already exists")

    library = Library(
        name=body.name,
        root_path=str(resolved),
        read_only=body.read_only,
        include_extensions=body.include_extensions,
        exclude_globs=body.exclude_globs,
        scan_interval_minutes=body.scan_interval_minutes,
        watcher_enabled=body.watcher_enabled,
    )
    db.add(library)
    await db.flush()
    for mapping in body.path_mappings:
        db.add(PathMapping(library_id=library.id, **mapping.model_dump()))
    db.add(Scan(library_id=library.id, status="pending"))  # initial scan
    await auth_service.audit(
        db,
        "library.created",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"name": body.name},
    )
    await db.commit()
    return LibraryOut.model_validate(library)


@router.get("", response_model=list[LibraryOut])
async def list_libraries(_user: CurrentUser, db: DbDep) -> list[LibraryOut]:
    rows = (
        await db.execute(
            select(Library, func.count(Asset.id))
            .outerjoin(Asset, Asset.library_id == Library.id)
            .group_by(Library.id)
            .order_by(Library.name)
        )
    ).all()
    results = []
    for library, count in rows:
        out = LibraryOut.model_validate(library)
        out.asset_count = count
        results.append(out)
    return results


@router.get("/{library_id}", response_model=LibraryOut)
async def get_library(library_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> LibraryOut:
    library = await _get_library(db, library_id)
    count = (
        await db.execute(select(func.count(Asset.id)).where(Asset.library_id == library_id))
    ).scalar_one()
    out = LibraryOut.model_validate(library)
    out.asset_count = count
    return out


@router.patch("/{library_id}", response_model=LibraryOut, dependencies=[require_admin])
async def update_library(
    library_id: uuid.UUID, body: LibraryUpdate, request: Request, db: DbDep, user: CurrentUser
) -> LibraryOut:
    library = await _get_library(db, library_id)
    changes = body.model_dump(exclude_unset=True)
    look = changes.pop("look_at_ingest", None)
    if look is not None and look != library.look_at_ingest:
        await _switch_looking(db, library, look, request, user.id)
    for field in ("time_zone", "output_folder"):
        if changes.get(field) == "":
            changes[field] = None  # "" from a form means "none", as a NULL
    for field, value in changes.items():
        setattr(library, field, value)
    await db.commit()
    return LibraryOut.model_validate(library)


async def _switch_looking(
    db: DbDep, library: Library, on: bool, request: Request, actor: uuid.UUID
) -> None:
    """Turn looking at what arrives on or off, and say who did.

    Turning it on is refused where models cannot run (the containers): a
    switch that is on and does nothing is worse than one that cannot be
    turned on. Turning it off is always allowed. `look_since` is set when it
    goes on and cleared when it goes off, so turning it off and on again
    never reaches back to what arrived while it was off; asking for the
    state it is already in changes nothing, which keeps the line where it was.
    """
    if on:
        can = availability()
        if not can.ok:
            raise HTTPException(409, can.reason or "Local AI models cannot run here.")
    library.look_at_ingest = on
    library.look_since = datetime.now(UTC) if on else None
    await auth_service.audit(
        db,
        "library.look_at_ingest",
        actor_user_id=actor,
        ip=client_ip(request),
        detail={"name": library.name, "on": on},
    )


class GlossaryEntryOut(BaseModel):
    term: str
    heard_as: list[str] = []
    # How the Speaker says it; "" to read it as written.
    say_as: str = ""


class GlossaryLine(BaseModel):
    at_ms: int
    before: str
    after: str


class GlossaryFixes(BaseModel):
    """What the saved glossary changes in the transcripts a library already
    has: counted when `applied` is false, done when it is true."""

    applied: bool
    lines: int
    files: int
    # "Malik → Mallick": how many times.
    counts: dict[str, int]
    examples: list[GlossaryLine]


class GlossaryFixRequest(BaseModel):
    apply: bool = False


@router.get(
    "/{library_id}/glossary/suggestions",
    response_model=list[GlossaryEntryOut],
    dependencies=[require_admin],
)
async def glossary_suggestions(
    library_id: uuid.UUID,
    db: DbDep,
    folders_under: str | None = Query(default=None, max_length=1024),
) -> list[GlossaryEntryOut]:
    """Names found for this library that are not in its glossary yet: the
    list kept for it, the names on its lower-third graphics, and with
    `folders_under` the folders directly inside that folder ("" for the
    root). Nothing is saved; the page adds them to the form."""
    from framefound.media import glossary_seed
    from framefound.ops.glossary import suggestions

    library = await _get_library(db, library_id)
    under = None if folders_under is None else relative_folder(folders_under, "The folder", True)
    found = await suggestions(db, library, under)
    _, added = glossary_seed.merged(glossary.entries(library.glossary), found)
    return [
        GlossaryEntryOut(term=e.term, heard_as=list(e.heard_as), say_as=e.say_as) for e in added
    ]


@router.post(
    "/{library_id}/glossary/fixes", response_model=GlossaryFixes, dependencies=[require_admin]
)
async def glossary_fixes(
    library_id: uuid.UUID,
    body: GlossaryFixRequest,
    request: Request,
    db: DbDep,
    user: CurrentUser,
) -> GlossaryFixes:
    """Run the saved glossary over this library's existing transcripts.
    Reports unless `apply` is true. What the recogniser wrote is kept beside
    every line that changes."""
    from framefound.media import transcript_fixes

    library = await _get_library(db, library_id)
    report = await transcript_fixes.apply_glossary(db, library, apply=body.apply)
    if body.apply and report.segments:
        await auth_service.audit(
            db,
            "glossary.applied",
            actor_user_id=user.id,
            ip=client_ip(request),
            detail={
                "library": library.name,
                "lines_changed": report.segments,
                "files_changed": report.files,
            },
        )
        await db.commit()
    return GlossaryFixes(
        applied=body.apply,
        lines=report.segments,
        files=report.files,
        counts=report.counts,
        examples=[
            GlossaryLine(at_ms=line.at_ms, before=line.before, after=line.after)
            for line in report.examples
        ],
    )


@router.delete("/{library_id}", status_code=204, dependencies=[require_admin])
async def delete_library(
    library_id: uuid.UUID,
    confirm_name: str,
    request: Request,
    db: DbDep,
    user: CurrentUser,
) -> None:
    """Remove a library FROM THE CATALOG. Original files are never touched.
    Requires `confirm_name` to match the library name exactly."""
    library = await _get_library(db, library_id)
    if confirm_name != library.name:
        raise HTTPException(400, "Confirmation name does not match the library name")
    await auth_service.audit(
        db,
        "library.deleted",
        actor_user_id=user.id,
        ip=client_ip(request),
        detail={"name": library.name},
    )
    await db.delete(library)  # cascades to assets/scans/mappings (catalog rows only)
    await db.commit()


@router.post(
    "/{library_id}/scan", response_model=ScanOut, status_code=202, dependencies=[require_admin]
)
async def trigger_scan(
    library_id: uuid.UUID, db: DbDep, _user: CurrentUser, body: ScanRequest | None = None
) -> ScanOut:
    """Queue a scan of the library, or of one folder of it (`folder` in the
    body). The scanner starts it within a few seconds."""
    library = await _get_library(db, library_id)
    folder: str | None = None
    if body is not None and body.folder and body.folder.strip("/ "):
        # Checked now, while the person asking can still be told: a scan of
        # a folder that is not there would only fail a moment later.
        down = await scan_engine.unreachable(db, library)
        if down is not None:
            raise HTTPException(409, f"{down} A folder cannot be scanned until it is back.")
        try:
            folder = await scan_engine.folder_on_disk(library, body.folder)
        except scan_engine.FolderProblem as problem:
            raise HTTPException(404, str(problem)) from None
    # A scan that already takes this in, not any scan at all: a folder's scan
    # waiting must not stop the whole library being asked for, and two
    # different folders can wait their turn.
    if await scan_engine.active_scan_covering(db, library.id, folder) is not None:
        raise HTTPException(409, "A scan is already queued or running for this library")
    scan = Scan(library_id=library.id, status="pending", folder=folder)
    db.add(scan)
    await db.commit()
    return ScanOut.model_validate(scan)


@router.get("/{library_id}/scan", response_model=ScanOut)
async def latest_scan(library_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> ScanOut:
    await _get_library(db, library_id)
    scan = (
        await db.execute(
            select(Scan)
            .where(Scan.library_id == library_id)
            .order_by(Scan.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if scan is None:
        raise HTTPException(404, "No scans yet for this library")
    return ScanOut.model_validate(scan)


async def _transition_scan(
    db: DbDep, library_id: uuid.UUID, from_: tuple[str, ...], to: str
) -> Scan:
    scan = (
        await db.execute(
            select(Scan)
            .where(Scan.library_id == library_id, Scan.status.in_(from_))
            # More than one can be waiting now that a folder is scanned by
            # itself: the one the scanner is on first, then the oldest.
            .order_by(Scan.started_at.is_(None), Scan.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if scan is None:
        raise HTTPException(409, f"No scan in a state that can move to '{to}'")
    scan.status = to
    await db.commit()
    return scan


@router.post("/{library_id}/scan/pause", response_model=ScanOut, dependencies=[require_admin])
async def pause_scan(library_id: uuid.UUID, db: DbDep, _user: CurrentUser) -> ScanOut:
    return ScanOut.model_validate(await _transition_scan(db, library_id, ("running",), "paused"))


@router.post("/{library_id}/scan/resume", response_model=ScanOut, dependencies=[require_admin])
async def resume_scan(library_id: uuid.UUID, db: DbDep, _user: CurrentUser) -> ScanOut:
    return ScanOut.model_validate(await _transition_scan(db, library_id, ("paused",), "running"))


@router.post("/{library_id}/scan/cancel", response_model=ScanOut, dependencies=[require_admin])
async def cancel_scan(library_id: uuid.UUID, db: DbDep, _user: CurrentUser) -> ScanOut:
    return ScanOut.model_validate(
        await _transition_scan(db, library_id, ("pending", "running", "paused"), "cancelled")
    )


# --- path mappings --------------------------------------------------------
#
# These could only be set when a library was created, which made them
# unreachable for the four libraries that already existed — and the editing
# panels are the first thing that actually consumes them. A profile the
# operator cannot create is a feature that does not exist.


class PathMappingOut(BaseModel):
    """A stored profile, as it is — never re-validated.

    It inherited PathMappingIn's platform check once, and a row saved before
    that check existed made the whole list a 500. The editor then showed no
    profiles, and its replace-all Save deleted the ones it never loaded.
    A stored profile that fails the check is listed with a `warning`.
    """

    id: uuid.UUID
    profile_name: str
    platform: str
    mapped_prefix: str
    example: str
    warning: str | None = None


@router.get("/{library_id}/path-mappings", response_model=list[PathMappingOut])
async def list_path_mappings(
    library_id: uuid.UUID, _user: CurrentUser, db: DbDep
) -> list[PathMappingOut]:
    """Where each workstation mounts this library.

    Each entry carries a worked `example` — the library root as that machine
    would see it. A prefix looks right far more often than it is right, and one
    worked example is what makes a wrong drive letter obvious at a glance.
    """
    from framefound.api.v1.panel import _translate

    library = await db.get(Library, library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="No such library")

    rows = (
        (await db.execute(select(PathMapping).where(PathMapping.library_id == library_id)))
        .scalars()
        .all()
    )
    root = library.root_path.rstrip("/")
    return [
        PathMappingOut(
            id=row.id,
            profile_name=row.profile_name,
            platform=row.platform,
            mapped_prefix=row.mapped_prefix,
            example=_translate(f"{root}/Example/Clip.mp4", root, row.mapped_prefix),
            warning=prefix_problem(row.platform, row.mapped_prefix),
        )
        for row in rows
    ]


@router.put(
    "/{library_id}/path-mappings",
    response_model=list[PathMappingOut],
    dependencies=[require_admin],
)
async def replace_path_mappings(
    library_id: uuid.UUID, body: list[PathMappingDraft], _user: CurrentUser, db: DbDep
) -> list[PathMappingOut]:
    """Replace the whole set for one library.

    Replace rather than patch: there are rarely more than a handful, they are
    edited as a group, and a partial update across a unique (library, profile)
    constraint is a great deal of machinery for a form with three fields.
    """
    from sqlalchemy import delete as sql_delete

    library = await db.get(Library, library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="No such library")

    names = [m.profile_name.strip() for m in body]
    if len(set(names)) != len(names):
        raise HTTPException(status_code=400, detail="Two profiles cannot share a name")
    # Checked here, not by a validator on the body: a validator's reason only
    # reaches the 422's `detail`, and the editor showed "Invalid request"
    # with nothing to say which of the profiles was wrong, or why.
    for mapping in body:
        problem = prefix_problem(mapping.platform, mapping.mapped_prefix)
        if problem:
            raise HTTPException(status_code=422, detail=f"{mapping.profile_name}: {problem}")
        mapping.mapped_prefix = mapping.mapped_prefix.strip()

    await db.execute(sql_delete(PathMapping).where(PathMapping.library_id == library_id))
    for mapping in body:
        db.add(PathMapping(library_id=library_id, **mapping.model_dump()))
    await db.commit()
    log.info("library.path_mappings_replaced", library_id=str(library_id), count=len(body))
    return await list_path_mappings(library_id, _user, db)


# ------------------------------------------------- the library's tag list


class LibraryTagOut(BaseModel):
    id: uuid.UUID
    name: str
    # On this library's list. Every tag is, while the library has no list.
    listed: bool
    # Pictures and clips in this library the operator put it on or said yes to.
    used_here: int
    # Suggestions of it still waiting in this library.
    waiting_here: int


class LibraryTagsOut(BaseModel):
    # False: no list has been chosen, so every tag is suggested here.
    has_list: bool
    tags: list[LibraryTagOut]


class LibraryTagsUpdate(BaseModel):
    # The tags to suggest in this library. Null goes back to every tag.
    tag_ids: list[uuid.UUID] | None = Field(default=None, max_length=5000)


@router.get("/{library_id}/tags", response_model=LibraryTagsOut)
async def library_tags(library_id: uuid.UUID, _user: CurrentUser, db: DbDep) -> LibraryTagsOut:
    """Every tag, with whether this library uses it (media/tag_vocabulary.py)."""
    await _get_library(db, library_id)
    on_list = await tag_vocabulary.listed(db, library_id)
    here: dict[tuple[uuid.UUID, bool], int] = {}
    for tag_id, source, count in await db.execute(
        select(AssetTag.tag_id, AssetTag.source, func.count())
        .join(Asset, Asset.id == AssetTag.asset_id)
        .where(
            Asset.library_id == library_id,
            AssetTag.source.in_(("manual", "confirmed", "suggested")),
        )
        .group_by(AssetTag.tag_id, AssetTag.source)
    ):
        key = (tag_id, source == "suggested")
        here[key] = here.get(key, 0) + int(count)
    tags = (await db.execute(select(Tag.id, Tag.name).order_by(Tag.name))).all()
    return LibraryTagsOut(
        has_list=on_list is not None,
        tags=[
            LibraryTagOut(
                id=tag_id,
                name=name,
                listed=on_list is None or tag_id in on_list,
                used_here=here.get((tag_id, False), 0),
                waiting_here=here.get((tag_id, True), 0),
            )
            for tag_id, name in tags
        ],
    )


@router.put("/{library_id}/tags", response_model=LibraryTagsOut, dependencies=[require_admin])
async def choose_library_tags(
    library_id: uuid.UUID, body: LibraryTagsUpdate, user: CurrentUser, db: DbDep
) -> LibraryTagsOut:
    """Choose which tags are suggested in this library. Tags already on a
    picture, and suggestions already waiting, are left as they are."""
    await _get_library(db, library_id)
    chosen: set[uuid.UUID] | None = None
    if body.tag_ids is not None:
        known = set((await db.execute(select(Tag.id))).scalars().all())
        chosen = set(body.tag_ids) & known
        if not chosen:
            raise HTTPException(
                status_code=400,
                detail="Choose at least one tag, or go back to using every tag.",
            )
    await tag_vocabulary.choose(db, library_id, chosen)
    await db.commit()
    log.info(
        "library.tags_chosen",
        library_id=str(library_id),
        tags=len(chosen) if chosen is not None else None,
    )
    return await library_tags(library_id, user, db)


class SortMoveOut(BaseModel):
    asset_id: uuid.UUID
    filename: str
    from_folder: str
    # None: nothing to go on.
    to_folder: str | None
    # course | place | day | none
    basis: str
    why: str
    new_folder: bool
    # Most of the files it was compared with are in `to_folder`.
    sure: bool


class SortPlanOut(BaseModel):
    hot_folders: list[str]
    waiting: int
    placed: int
    sorted_files: int
    moves: list[SortMoveOut]


@router.get("/{library_id}/sort-plan", response_model=None)
async def library_sort_plan(
    library_id: uuid.UUID,
    _user: CurrentUser,
    db: DbDep,
    folder: str | None = None,
    format: str = "json",
) -> SortPlanOut | Response:
    """Where each file waiting in this library's hot folders belongs, from
    where files like it already are (media/sort_plan.py). A report: nothing
    is moved. `format=csv` gives the same plan as a sheet."""
    from framefound.media import sort_plan

    library = await _get_library(db, library_id)
    found = await sort_plan.for_library(db, library, folder)
    if format == "csv":
        return Response(
            content=sort_plan.as_csv(found),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="sort-plan.csv"'},
        )
    return SortPlanOut(
        hot_folders=found.hot_folders,
        waiting=len(found.moves),
        placed=found.placed,
        sorted_files=found.sorted_files,
        moves=[
            SortMoveOut(
                asset_id=move.asset_id,
                filename=move.filename,
                from_folder=move.from_folder,
                to_folder=move.to_folder,
                basis=move.basis,
                why=move.why,
                new_folder=move.new_folder,
                sure=move.sure,
            )
            for move in found.moves
        ],
    )
