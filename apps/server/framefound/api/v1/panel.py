"""The surface editing panels talk to.

Deliberately its own module rather than reusing `/search` and `/assets`. A
panel is a client that cannot be redeployed as easily as the web UI — it lives
inside somebody's Premiere install — so the contract it depends on should be
small, explicit, and changed only on purpose. Everything here is designed to
survive the web UI being rewritten.

Two things a panel needs that a browser never does:

**A path it can actually open.** The catalogue stores `/media/gelco/...`,
which is meaningless on a Windows edit bay where the same share is ``Z:\\``.
`PathMapping` has held the per-workstation profiles since Milestone 2 and
nothing consumed them; this is what they were for.

**Its own credential.** Panels authenticate with a scoped, revocable token
rather than the operator's session — see `auth/panel_tokens.py`.
"""

import asyncio
import uuid
import weakref
from pathlib import Path
from typing import Any

import structlog
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from framefound.api.v1.selects import SelectsRequest, SelectsResult
from framefound.auth.deps import DbDep, PanelPrincipal, require_panel_scope
from framefound.config import get_settings
from framefound.db.models import Asset, Library, Listing, ListingItem, PathMapping, catalogued
from framefound.media import photo_index
from framefound.media.signing import SigningError, sign_media_url

# A panel authenticates with a bearer token, which an <img> or <video> element
# cannot send, and the media endpoint accepts a session cookie or a signed
# link — nothing else. Unsigned URLs meant a panel could find footage and
# never preview it. Signed as /assets/{id}/urls signs them for the web UI,
# and long enough to outlast an edit session.
PANEL_MEDIA_TTL_S = 12 * 3600


def _media_url(asset_id: uuid.UUID, kind: str) -> str:
    try:
        expires, sig = sign_media_url(get_settings().secret_key, asset_id, kind, PANEL_MEDIA_TTL_S)
    except SigningError:
        return f"/api/v1/media/{asset_id}/{kind}"
    return f"/api/v1/media/{asset_id}/{kind}?exp={expires}&sig={sig}"


log = structlog.get_logger()

router = APIRouter(prefix="/panel", tags=["panel"])

# A panel's result list is a scrolling strip, not a research tool. Keeping this
# modest keeps the round trip fast over a home connection.
MAX_RESULTS = 60


class PanelAsset(BaseModel):
    asset_id: uuid.UUID
    filename: str
    media_type: str
    duration_s: float | None
    width: int | None
    height: int | None
    captured_at: str | None
    # Where the panel should look for the file, already translated for the
    # workstation's profile. Null when no profile matches — the panel says so
    # rather than handing Premiere a path that cannot exist.
    path: str | None
    # Always available regardless of mapping: stream it from the server.
    proxy_url: str
    thumbnail_url: str
    # For a visual hit on a video, the frame that matched — so the panel can
    # land on the moment rather than the file. Null for a filename match.
    hit_ms: int | None = None
    # How this result was found: "name" (filename or folder) or "visual".
    matched: str = "name"


class PanelSearchResponse(BaseModel):
    query: str
    profile: str | None
    results: list[PanelAsset]
    note: str


class PathProfile(BaseModel):
    profile_name: str
    platform: str
    library_id: uuid.UUID
    library_name: str
    server_prefix: str
    mapped_prefix: str


def _translate(server_path: str, root: str, mapped_prefix: str) -> str:
    """Rewrite a catalogue path for a workstation.

    Windows separators are applied when the mapped prefix looks like a Windows
    path, because a profile pointing at `Z:\\Intel` and a path containing
    forward slashes is a combination Premiere will accept and then fail to
    resolve, which is a much more confusing failure than a wrong drive letter.
    """
    if not server_path.startswith(root):
        # Not under this library's root, so there is nothing to rewrite it
        # against. Joining it to the profile anyway would invent a location —
        # better to hand back something obviously wrong than something
        # plausibly wrong that an editor spends an afternoon chasing.
        return server_path

    relative = server_path[len(root) :].lstrip("/")
    windows = ":" in mapped_prefix[:3] or mapped_prefix.startswith("\\\\")
    separator = "\\" if windows else "/"
    if windows:
        relative = relative.replace("/", "\\")
    return mapped_prefix.rstrip("/\\") + separator + relative


class PanelIdentity(BaseModel):
    # "token" for a panel token, "session" for a signed-in browser.
    kind: str
    name: str
    scopes: list[str]
    user_email: str
    server_version: str


@router.get("/me", response_model=PanelIdentity)
async def panel_me(request: Request, user: PanelPrincipal, db: DbDep) -> PanelIdentity:
    """Who the panel is connected as, and what it may do.

    Until this existed a token without the `export` scope found out at the
    moment a frame grab or an XML failed — reported by Lightroom as "could
    not add" and by Premiere as "import unavailable". A connection test can
    now say "connected as Edit bay: read, export" and name what is missing.
    """
    from framefound import __version__
    from framefound.auth import panel_tokens
    from framefound.auth.deps import bearer_token

    token = bearer_token(request)
    if token is not None:
        record = await panel_tokens.resolve_record(db, token)
        if record is None:  # revoked between the dependency and here
            raise HTTPException(status_code=401, detail="That panel token is not valid")
        scopes = sorted(s.strip() for s in record.scopes.split(",") if s.strip())
        return PanelIdentity(
            kind="token",
            name=record.name or record.prefix,
            scopes=scopes,
            user_email=user.email,
            server_version=__version__,
        )
    # A browser session is the operator: scopes exist to make a token weaker
    # than the person who issued it, not to limit that person.
    return PanelIdentity(
        kind="session",
        name="browser session",
        scopes=["export", "read"],
        user_email=user.email,
        server_version=__version__,
    )


@router.get("/profiles", response_model=list[PathProfile])
async def list_profiles(_user: PanelPrincipal, db: DbDep) -> list[PathProfile]:
    """Path profiles the panel can choose from.

    Shown in the panel's settings so an editor picks their workstation once.
    Guessing from the User-Agent was considered and rejected: two editors on
    the same OS can mount the same share at different letters, and a silently
    wrong guess produces offline media in a sequence.
    """
    rows = (
        await db.execute(
            select(PathMapping, Library)
            .join(Library, Library.id == PathMapping.library_id)
            .order_by(PathMapping.profile_name)
        )
    ).all()
    return [
        PathProfile(
            profile_name=mapping.profile_name,
            platform=mapping.platform,
            library_id=library.id,
            library_name=library.name,
            server_prefix=library.root_path,
            mapped_prefix=mapping.mapped_prefix,
        )
        for mapping, library in rows
    ]


@router.get("/search", response_model=PanelSearchResponse)
async def panel_search(
    _user: PanelPrincipal,
    db: DbDep,
    q: str = Query(default="", max_length=300),
    profile: str = Query(default="", max_length=100),
    media_type: str = Query(default="", max_length=20),
    limit: int = Query(default=24, ge=1, le=MAX_RESULTS),
) -> PanelSearchResponse:
    """Search, with every result already carrying a workstation-usable path.

    Falls back to filename matching when semantic search is unavailable, so the
    panel still works on an install where embeddings have not been generated —
    an editor hunting for `A007_C012` by name is the common case anyway.
    """
    from framefound.api.v1.search import _visual_search

    term = q.strip()
    ordered: list[uuid.UUID] = []
    # The matching frame for each visual hit, and how each result was found.
    hit_ms: dict[uuid.UUID, int] = {}
    matched: dict[uuid.UUID, str] = {}
    # A file the share no longer has is not a result: Premiere would be
    # handed a path that does not exist and fail into the XML fallback.
    # A paired editing proxy is not a result either: the original is.
    online = (Asset.availability == "online") & catalogued()

    if term:
        # Name matches first. An editor typing `A007_C012` or a filename
        # means that file; with embeddings present, CLIP's nearest frames to
        # the *string* used to come first and the exact match fell past the
        # limit — Lightroom's path diagnostic showed a different photograph.
        name_query = select(Asset.id).where(
            Asset.filename.ilike(f"%{term}%") | Asset.relative_path.ilike(f"%{term}%"), online
        )
        if media_type:
            name_query = name_query.where(Asset.media_type == media_type)
        by_name = (await db.execute(name_query.order_by(Asset.filename).limit(limit))).scalars()
        for asset_id in by_name:
            if asset_id not in matched:
                ordered.append(asset_id)
                matched[asset_id] = "name"

        # Then visual hits — "the wide of the barn" is what a panel is for.
        # Any failure in the embedding path is logged and stepped over: an
        # install with no embeddings yet must still be able to find A007_C012.
        if len(ordered) < limit:
            try:
                hits, _ = await _visual_search(db, term, None, limit)
            except Exception as exc:  # noqa: BLE001 - embeddings unavailable, model missing, ...
                hits = []
                log.info("panel.visual_search_unavailable", error=str(exc)[:200])
            for hit in hits:
                if media_type and hit.media_type != media_type:
                    continue
                if hit.asset_id in matched:
                    continue  # the first (strongest) frame of a clip ranks it
                ordered.append(hit.asset_id)
                matched[hit.asset_id] = "visual"
                hit_ms[hit.asset_id] = hit.ts_ms

    if ordered:
        found = (
            (await db.execute(select(Asset).where(Asset.id.in_(ordered), online))).scalars().all()
        )
        rank = {aid: i for i, aid in enumerate(ordered)}
        results = sorted(found, key=lambda a: rank.get(a.id, len(ordered)))
    elif term:
        results = []
    else:
        # No query: the most recent material, which is what an editor opening
        # the panel mid-shoot actually wants.
        recent = select(Asset).where(online).order_by(Asset.captured_at.desc().nullslast())
        if media_type:
            recent = recent.where(Asset.media_type == media_type)
        results = list((await db.execute(recent.limit(limit))).scalars().all())

    # Applied in SQL above rather than to the sliced list. Filtering after the
    # limit meant asking for six images returned whatever happened to be an
    # image among the six most recent assets of *any* kind — frequently none,
    # which reads as "the catalogue has no photographs".
    if media_type:
        results = [a for a in results if a.media_type == media_type]

    profiles = await _profiles(db, profile)
    entries = [
        PanelAsset(
            asset_id=asset.id,
            filename=asset.filename,
            media_type=asset.media_type,
            duration_s=asset.duration_s,
            width=asset.width,
            height=asset.height,
            captured_at=asset.captured_at.isoformat() if asset.captured_at else None,
            path=_translate_for(asset, profiles),
            proxy_url=_media_url(asset.id, "proxy"),
            thumbnail_url=_media_url(asset.id, "thumbnail"),
            hit_ms=hit_ms.get(asset.id) if asset.media_type == "video" else None,
            matched=matched.get(asset.id, "name"),
        )
        for asset in results[:limit]
    ]

    if not profiles:
        note = (
            "No path profile selected, so these results carry no local path. Pick "
            "this machine's profile to import them."
        )
    else:
        unmapped = sum(1 for e in entries if e.path is None)
        note = f"Paths translated for {profile.strip()}."
        if unmapped:
            # Naming the gap beats leaving nulls to be discovered on import.
            note += (
                f" {unmapped} of {len(entries)} are in a library this workstation "
                "has no profile for, and will be linked from the server."
            )

    return PanelSearchResponse(query=q, profile=profile.strip() or None, results=entries, note=note)


async def _profiles(db: DbDep, name: str) -> dict[uuid.UUID, tuple[Any, Any]]:
    """Every library this profile name covers, keyed by library.

    A workstation mounts more than one share — this one has Grick Family
    Storage on W: alongside two others — and `profile_name` is unique per
    *library*, not globally. Resolving a single mapping for the whole search
    meant results from any other library came back with no path at all, which
    looks exactly like a broken profile.
    """
    if not name.strip():
        return {}
    rows = (
        await db.execute(
            select(PathMapping, Library)
            .join(Library, Library.id == PathMapping.library_id)
            .where(PathMapping.profile_name == name.strip())
        )
    ).all()
    return {library.id: (mapping, library) for mapping, library in rows}


def _translate_for(asset: Asset, profiles: dict[uuid.UUID, tuple[Any, Any]]) -> str | None:
    """This asset's path on the workstation, or None if nothing maps it."""
    found = profiles.get(asset.library_id)
    if found is None:
        return None
    mapping, library = found
    root = library.root_path.rstrip("/")
    return _translate(f"{root}/{asset.relative_path}", root, mapping.mapped_prefix)


@router.get("/assets/{asset_id}/paths")
async def asset_paths(asset_id: uuid.UUID, _user: PanelPrincipal, db: DbDep) -> dict[str, Any]:
    """Every known path for one asset, one per workstation profile.

    The endpoint ADR-0019 named. A panel calls this when the editor asks
    "where is this actually?" and it is also the honest answer when a profile
    is wrong: seeing all four mappings side by side is how somebody notices
    that the Windows profile points at the wrong drive letter.
    """
    asset = await db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="No such asset")
    library = await db.get(Library, asset.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="That library no longer exists")

    root = library.root_path.rstrip("/")
    server_path = f"{root}/{asset.relative_path}"
    mappings = (
        (await db.execute(select(PathMapping).where(PathMapping.library_id == library.id)))
        .scalars()
        .all()
    )
    return {
        "asset_id": str(asset_id),
        "filename": asset.filename,
        "server_path": server_path,
        "paths": [
            {
                "profile_name": m.profile_name,
                "platform": m.platform,
                "path": _translate(server_path, root, m.mapped_prefix),
            }
            for m in mappings
        ],
        "proxy_url": _media_url(asset_id, "proxy"),
    }


# RAW formats a photograph may have a twin in. DJI drones and Canon bodies
# write the RAW beside the JPEG under the same name, and the RAW is what an
# editor wants: a calendar page needs the sky highlights the JPEG threw away.
RAW_EXTENSIONS = ("dng", "cr3", "cr2", "nef", "arw", "raf", "orf", "rw2")


class PanelListing(BaseModel):
    listing_id: uuid.UUID
    name: str
    photos: int
    created_at: str


class PanelListingItem(BaseModel):
    asset_id: uuid.UUID
    position: int
    filename: str
    caption: str
    path: str | None
    # The RAW original beside it, when the catalogue has one.
    raw_filename: str | None
    raw_path: str | None
    # The name a copy should carry, less its extension: place first for a
    # showcase ("ledgerock-03-fall-drone"), gallery order for a property
    # ("01-kitchen-island-130-davis-rd-auction").
    copy_name: str
    # A frame of a video: no file to add where it is, so the panel downloads
    # a full-size grab from here (under /api/v1) and adds that.
    frame_ms: int | None = None
    grab_url: str | None = None
    # The grab's file type, for the copy's name: a 16-bit TIFF.
    grab_ext: str | None = None


class PanelListingDetail(BaseModel):
    listing_id: uuid.UUID
    name: str
    profile: str | None
    items: list[PanelListingItem]
    note: str


# What a listing holds for an editor: photographs, and frames of videos.
_A_PHOTOGRAPH = or_(Asset.media_type == "image", ListingItem.frame_ms.is_not(None))
# A frame grab is a 16-bit TIFF (ffmpeg.extract_still).
GRAB_EXT = "tif"
# Stills kept per video. A listing uses a handful of frames from a clip;
# a few hundred is generous, and bounds what a loop over frame_ms can write.
MAX_GRABS_PER_VIDEO = 300


def _count_grabs(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    return sum(1 for name in folder.iterdir() if name.suffix == f".{GRAB_EXT}")


# The cap and the free-space floor are checks before a write, and a burst of
# concurrent GETs all ran their checks before any ffmpeg had written a byte:
# every one saw 0 stills and the same free space, and each wrote ~50 MB
# (review, 2026-11). So a video's count, check and extraction happen under
# that video's lock, and extractions across all videos share two slots, which
# bounds how far past the floor the writes in flight can go. In-process locks
# are enough: the API is one uvicorn process.
_GRAB_LOCKS: weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock] = weakref.WeakValueDictionary()
_GRAB_SLOTS_PER_LOOP: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)
GRAB_SLOTS = 2


def _grab_lock(asset_id: uuid.UUID) -> asyncio.Lock:
    lock = _GRAB_LOCKS.get(asset_id)
    if lock is None:
        lock = _GRAB_LOCKS[asset_id] = asyncio.Lock()
    return lock


def _grab_slots() -> asyncio.Semaphore:
    # Per event loop only because an asyncio primitive belongs to one loop,
    # and each test runs in a loop of its own; the server has the one.
    loop = asyncio.get_running_loop()
    slots = _GRAB_SLOTS_PER_LOOP.get(loop)
    if slots is None:
        slots = _GRAB_SLOTS_PER_LOOP[loop] = asyncio.Semaphore(GRAB_SLOTS)
    return slots


@router.get("/grabs/{asset_id}/{frame_ms}", dependencies=[require_panel_scope("export")])
async def frame_grab(
    asset_id: uuid.UUID, frame_ms: int, _user: PanelPrincipal, db: DbDep
) -> FileResponse:
    """A full-size still of one frame of a video, for an editor to work on.

    Grabbed from the original by ffmpeg — which only reads it — at the
    video's own resolution and bit depth (a 16-bit TIFF: see
    ffmpeg.extract_still), and kept in the data directory so a second
    import does not grab it again. Needs the `export` scope: it is a new
    full-size file, as an FCP7 bin is.
    """
    from framefound.api.v1.showcase import GRAB_EXTENSIONS
    from framefound.processing.ffmpeg import FfmpegError, extract_still

    asset = await db.get(Asset, asset_id)
    if asset is None or asset.media_type != "video":
        raise HTTPException(status_code=404, detail="No such video")
    if asset.extension.lower() not in GRAB_EXTENSIONS or frame_ms < 0:
        raise HTTPException(status_code=422, detail="No still can be grabbed from this video")
    library = await db.get(Library, asset.library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="That library no longer exists")
    if asset.duration_s is not None and frame_ms > asset.duration_s * 1000:
        raise HTTPException(status_code=422, detail="That time is past the end of the video")
    grab = get_settings().data_dir / "grabs" / str(asset_id) / f"{frame_ms}.{GRAB_EXT}"
    if grab.is_file():
        return FileResponse(grab, media_type="image/tiff")
    async with _grab_lock(asset_id), _grab_slots():
        # Asked again while this request waited for the lock: serve it.
        if grab.is_file():
            return FileResponse(grab, media_type="image/tiff")
        # Each new millisecond is a new full-size 16-bit TIFF (~50 MB at 4K),
        # and this is a GET: a loop over frame_ms filled the data disk, and
        # Postgres with it. Real use is a listing's dozen frames per clip.
        from framefound.processing.derivatives import OutOfSpace, ensure_space

        existing = await asyncio.to_thread(_count_grabs, grab.parent)
        if existing >= MAX_GRABS_PER_VIDEO:
            raise HTTPException(
                status_code=429,
                detail=f"This video already has {existing} grabbed stills; that is the limit",
            )
        try:
            await asyncio.to_thread(ensure_space, get_settings().data_dir)
        except OutOfSpace as err:
            raise HTTPException(status_code=507, detail=str(err)) from err
        source = Path(library.root_path) / asset.relative_path
        # A partial of its own, renamed into place only when complete: a
        # request that dies mid-write must never leave a truncated TIFF where
        # the next import would be served it.
        partial = grab.with_name(f"{frame_ms}.{uuid.uuid4().hex}.part.{GRAB_EXT}")
        partial.parent.mkdir(parents=True, exist_ok=True)
        try:
            await asyncio.to_thread(extract_still, source, partial, frame_ms / 1000)
        except FfmpegError as err:
            partial.unlink(missing_ok=True)
            log.warning("panel.grab_failed", asset_id=str(asset_id), frame_ms=frame_ms)
            raise HTTPException(
                status_code=502, detail=f"Could not grab that frame: {err}"
            ) from err
        partial.replace(grab)
        log.info("panel.grabbed", asset_id=str(asset_id), frame_ms=frame_ms)
    return FileResponse(grab, media_type="image/tiff")


@router.get("/listings", response_model=list[PanelListing])
async def panel_listings(
    _user: PanelPrincipal, db: DbDep, limit: int = Query(default=40, ge=1, le=200)
) -> list[PanelListing]:
    """Recent listings with photographs in them, newest first — what a
    panel offers when asked to open one."""
    photos = func.count(ListingItem.id)
    rows = (
        await db.execute(
            select(Listing, photos)
            .join(ListingItem, ListingItem.listing_id == Listing.id)
            .join(Asset, Asset.id == ListingItem.asset_id)
            .where(_A_PHOTOGRAPH)
            .group_by(Listing.id)
            .order_by(Listing.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [
        PanelListing(
            listing_id=listing.id,
            name=listing.name,
            photos=int(count),
            created_at=listing.created_at.isoformat() if listing.created_at else "",
        )
        for listing, count in rows
    ]


def _stem(relative_path: str) -> str:
    return relative_path.rsplit(".", 1)[0].lower()


async def _raw_twins(db: DbDep, assets: list[Asset]) -> dict[uuid.UUID, Asset]:
    """asset id -> the catalogued RAW file in the same folder under the same
    name, for every photograph that has one."""
    wanted = {
        (asset.library_id, _stem(asset.relative_path)): asset.id
        for asset in assets
        if asset.extension.lower() not in RAW_EXTENSIONS
    }
    if not wanted:
        return {}
    candidates = [f"{stem}.{ext}" for _library, stem in wanted for ext in RAW_EXTENSIONS]
    rows = (
        await db.execute(
            select(Asset).where(
                Asset.library_id.in_({library for library, _stem in wanted}),
                func.lower(Asset.relative_path).in_(candidates),
            )
        )
    ).scalars()
    twins: dict[uuid.UUID, Asset] = {}
    for raw in rows:
        owner = wanted.get((raw.library_id, _stem(raw.relative_path)))
        if owner is not None:
            twins[owner] = raw
    return twins


@router.get("/listings/{listing_id}", response_model=PanelListingDetail)
async def panel_listing(
    listing_id: uuid.UUID,
    _user: PanelPrincipal,
    db: DbDep,
    profile: str = Query(default="", max_length=100),
) -> PanelListingDetail:
    """A listing's photographs in order, each at a path this workstation can
    open, with its RAW original when there is one — so Lightroom can add
    them where they are, the way the showcase picks were chosen."""
    listing = await db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="No such listing")
    rows = (
        await db.execute(
            select(ListingItem, Asset)
            .join(Asset, Asset.id == ListingItem.asset_id)
            .where(ListingItem.listing_id == listing.id, _A_PHOTOGRAPH)
            .order_by(ListingItem.position, ListingItem.created_at)
        )
    ).all()
    twins = await _raw_twins(db, [asset for item, asset in rows if item.frame_ms is None])
    profiles = await _profiles(db, profile)
    suffix = listing.file_suffix or photo_index.default_suffix(listing.name)
    items = []
    for position, (item, asset) in enumerate(rows, start=1):
        twin = twins.get(asset.id)
        if listing.file_naming == "place" and item.slug:
            copy_name = item.slug
        else:
            copy_name = photo_index.export_filename(
                position, len(rows), slug=item.slug, room=item.room, suffix=suffix
            ).removesuffix(".jpg")
        frame = item.frame_ms
        items.append(
            PanelListingItem(
                asset_id=asset.id,
                position=position,
                filename=asset.filename if frame is None else f"{asset.filename} @ {frame} ms",
                caption=item.caption or "",
                path=_translate_for(asset, profiles) if frame is None else None,
                raw_filename=twin.filename if twin else None,
                raw_path=_translate_for(twin, profiles) if twin else None,
                copy_name=copy_name,
                frame_ms=frame,
                grab_url=None if frame is None else f"/panel/grabs/{asset.id}/{frame}",
                grab_ext=None if frame is None else GRAB_EXT,
            )
        )
    raws = sum(1 for i in items if i.raw_filename)
    if not profiles:
        note = "No path profile chosen, so there is nothing this machine can open."
    else:
        note = f"Paths for {profile.strip()}. {raws} of {len(items)} have a RAW original."
        unmapped = sum(1 for i in items if i.path is None)
        if unmapped:
            note += f" {unmapped} are in a library this workstation has no profile for."
    return PanelListingDetail(
        listing_id=listing.id,
        name=listing.name,
        profile=profile.strip() or None,
        items=items,
        note=note,
    )


class ExportRequest(BaseModel):
    asset_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    profile: str = Field(default="", max_length=100)
    sequence_name: str = Field(default="FrameFound selection", max_length=120)


@router.post("/export/fcp7", dependencies=[require_panel_scope("export")])
async def export_fcp7(body: ExportRequest, _user: PanelPrincipal, db: DbDep) -> dict[str, Any]:
    """An FCP7 XML bin for the selected clips.

    The same export the web UI offers, reachable by the panel, and the reason
    the panel is worth building at all: a search result becomes a bin with the
    clips already in it, at paths the workstation can open.

    Requires the `export` scope. A read-only token can find footage and stream
    a proxy; producing a file the host application will act on is a step
    further and is opted into per token.
    """
    from framefound.nle.fcp7 import Clip, build_bin

    rows = (
        (
            await db.execute(
                select(Asset).where(Asset.id.in_(body.asset_ids), Asset.availability == "online")
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise HTTPException(status_code=400, detail="None of those clips are available")

    order = {aid: i for i, aid in enumerate(body.asset_ids)}
    rows = sorted(rows, key=lambda a: order.get(a.id, len(order)))

    libraries = {
        library.id: library for library in (await db.execute(select(Library))).scalars().all()
    }
    profiles = await _profiles(db, body.profile)

    clips: list[Clip] = []
    for asset in rows:
        library = libraries[asset.library_id]
        root = library.root_path.rstrip("/")
        server_path = f"{root}/{asset.relative_path}"
        # This is what the existing web export left as a TODO: the path written
        # into the XML is the *workstation's*, not the server's, whenever a
        # profile applies. An XML full of /media/gelco paths imports into
        # Premiere as offline media on every machine that is not this server.
        path = _translate_for(asset, profiles) or server_path
        clips.append(
            Clip(
                name=asset.filename,
                path=path,
                duration_s=asset.duration_s,
                fps=asset.fps,
                width=asset.width,
                height=asset.height,
                has_audio=asset.audio_codec is not None or asset.media_type == "audio",
                frame_count=asset.frame_count,
            )
        )

    log.info("panel.exported", clips=len(clips), profile=body.profile or "none")
    return {
        "filename": f"{body.sequence_name}.xml",
        "xml": build_bin(body.sequence_name, clips),
        "clips": len(clips),
    }


@router.post("/export/selects", dependencies=[require_panel_scope("export")])
async def export_selects(body: SelectsRequest, _user: PanelPrincipal, db: DbDep) -> SelectsResult:
    """A selects reel for Premiere: a bin of the clips with a marker at each
    chosen moment, and a sequence of those moments with handles
    (api/v1/selects.py). The same builder the web UI and Claude use; the
    panel gets it with the `export` scope, like the bin export above."""
    from framefound.api.v1.selects import SelectsError, assemble

    try:
        return await assemble(db, body)
    except SelectsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
