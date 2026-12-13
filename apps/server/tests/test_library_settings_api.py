"""The December settings of a library through PATCH /libraries/{id}: the
zone its cameras' clocks are set to, its hot folders and its output folder.

The Libraries form is how these are set, and it leans on three things the
server does: "" stores no zone and no output folder, [] turns hot folders
off, and a value that cannot be used is a 422 whose reason is in
`error.detail[0].msg`. None of it was sent through the endpoint by any test:
the checks could be deleted with the suite still green, and a misspelt zone
would then be stored and silently do nothing (the web review, 2026-12).
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from conftest import TEST_SETUP_TOKEN
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from framefound.auth import service as auth_service
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.db.models import Library
from framefound.storage.stores import STORE_MARKERS

ADMIN = {"email": "admin@example.com", "password": "a-strong-password"}
EDITOR = {"email": "editor@example.com", "password": "another-strong-password"}


@pytest.fixture()
async def site(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[dict[str, Any]]:
    """A server with one library and an administrator signed in. A fault
    inside a request is answered (a 500), not raised into the test: what a
    caller gets is the thing under test."""
    url = f"sqlite+aiosqlite:///{(tmp_path / 'settings.db').as_posix()}"
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "library-settings-secret")
    monkeypatch.setenv("FRAMEFOUND_DATABASE_URL", url)
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    from framefound.main import create_app

    app = create_app()
    app.dependency_overrides[get_session] = override
    async with factory() as db:
        library = Library(name="GELCO", root_path=str(tmp_path / "GELCO"))
        db.add(library)
        await db.commit()

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as http:
        assert (
            await http.post("/api/v1/auth/setup", json={"setup_token": TEST_SETUP_TOKEN, **ADMIN})
        ).status_code == 201
        yield {"http": http, "factory": factory, "library_id": library.id}
    await engine.dispose()
    get_settings.cache_clear()


async def patch(site: dict[str, Any], **settings: Any) -> Any:
    return await site["http"].patch(f"/api/v1/libraries/{site['library_id']}", json=settings)


async def stored(site: dict[str, Any]) -> dict[str, Any]:
    """The settings as the database holds them."""
    async with site["factory"]() as db:
        library = await db.get(Library, site["library_id"])
        assert library is not None
        return {
            "name": library.name,
            "time_zone": library.time_zone,
            "capture_time_rules": library.capture_time_rules,
            "hot_folders": library.hot_folders,
            "output_folder": library.output_folder,
            "exclude_globs": library.exclude_globs,
            "scan_interval_minutes": library.scan_interval_minutes,
            "proxy_pattern": library.proxy_pattern,
            "proxy_resolution": library.proxy_resolution,
            "enabled": library.enabled,
        }


def reason(response: Any) -> str:
    """The sentence the form shows for a refusal."""
    assert response.status_code == 422, response.text
    return str(response.json()["error"]["detail"][0]["msg"])


async def test_a_zone_is_stored_and_an_empty_box_stores_none(site: dict[str, Any]) -> None:
    answer = await patch(site, time_zone="America/New_York")
    assert answer.status_code == 200, answer.text
    assert answer.json()["time_zone"] == "America/New_York"
    assert (await stored(site))["time_zone"] == "America/New_York"

    for empty in ("", "   "):
        await patch(site, time_zone="America/New_York")
        answer = await patch(site, time_zone=empty)
        assert answer.status_code == 200, answer.text
        assert answer.json()["time_zone"] is None
        assert (await stored(site))["time_zone"] is None


async def test_hot_folders_are_stored_tidied_and_an_empty_list_turns_them_off(
    site: dict[str, Any],
) -> None:
    assert (await stored(site))["hot_folders"] == ["To Sort"]  # every library starts with it
    answer = await patch(site, hot_folders=["To Sort/", " Incoming/Cards "])
    assert answer.status_code == 200, answer.text
    assert answer.json()["hot_folders"] == ["To Sort", "Incoming/Cards"]
    assert (await stored(site))["hot_folders"] == ["To Sort", "Incoming/Cards"]

    answer = await patch(site, hot_folders=[])
    assert answer.status_code == 200, answer.text
    assert answer.json()["hot_folders"] == []
    assert (await stored(site))["hot_folders"] == []


async def test_an_output_folder_is_stored_and_an_empty_box_stores_none(
    site: dict[str, Any],
) -> None:
    answer = await patch(site, output_folder="/Timelines/Built/")
    assert answer.status_code == 200, answer.text
    assert answer.json()["output_folder"] == "Timelines/Built"
    assert (await stored(site))["output_folder"] == "Timelines/Built"

    for empty in ("", "/"):
        await patch(site, output_folder="Timelines")
        answer = await patch(site, output_folder=empty)
        assert answer.status_code == 200, answer.text
        assert answer.json()["output_folder"] is None
        assert (await stored(site))["output_folder"] is None


REFUSED = [
    (
        {"time_zone": "America/New York"},
        "Value error, 'America/New York' is not a time zone name; use one like America/New_York",
    ),
    (
        {"hot_folders": [".."]},
        "Value error, A hot folder must be a plain path inside the library, without '..'",
    ),
    (
        {"hot_folders": ["/"]},
        "Value error, A hot folder needs a name, relative to the library's root",
    ),
    (
        {"output_folder": ".."},
        "Value error, The output folder must be a plain path inside the library, without '..'",
    ),
    (
        {"hot_folders": [f"Card {n}" for n in range(21)]},
        "List should have at most 20 items after validation, not 21",
    ),
    ({"time_zone": "A" * 70}, "String should have at most 64 characters"),
    ({"hot_folders": "To Sort"}, "Input should be a valid list"),
]


@pytest.mark.parametrize(("sent", "said"), REFUSED, ids=[str(i) for i in range(len(REFUSED))])
async def test_a_value_that_cannot_be_used_is_refused_with_the_reason_and_changes_nothing(
    site: dict[str, Any], sent: dict[str, Any], said: str
) -> None:
    """The sentences are the ones apps/web/tests/librarySettings.test.mjs
    quotes: the form shows them as they are."""
    assert (await patch(site, time_zone="Europe/London", output_folder="Timelines")).is_success
    before = await stored(site)
    # A good value sent beside the bad one is not stored either.
    answer = await patch(site, name="Renamed", **sent)
    assert reason(answer) == said
    assert await stored(site) == before


async def test_only_an_administrator_changes_a_library_s_settings(site: dict[str, Any]) -> None:
    async with site["factory"]() as db:
        await auth_service.create_user(db, EDITOR["email"], EDITOR["password"], "user")
        await db.commit()
    before = await stored(site)
    http = site["http"]
    http.cookies.clear()
    assert (await http.post("/api/v1/auth/login", json=EDITOR)).status_code == 200
    answer = await patch(
        site, time_zone="America/New_York", hot_folders=[], output_folder="Timelines"
    )
    assert answer.status_code == 403
    assert await stored(site) == before


# --- null for a setting that has no "none" (web-2, capture-v-1) ---------------

NO_NULL = [
    ("hot_folders", "hot_folders cannot be null. Send [] to turn hot folders off."),
    ("capture_time_rules", "capture_time_rules cannot be null. Send {} for no rules."),
    ("exclude_globs", "exclude_globs cannot be null. Send [] to leave nothing out."),
    ("name", "name cannot be null. Send the library's name, or leave name out."),
    ("proxy_pattern", 'proxy_pattern cannot be null. Send "" to turn proxy pairing off.'),
    ("proxy_resolution", "proxy_resolution cannot be null. Send a height from 360 to 2160."),
    ("enabled", "enabled cannot be null. Send true or false."),
    ("watcher_enabled", "watcher_enabled cannot be null. Send true or false."),
    ("generate_proxies", "generate_proxies cannot be null. Send true or false."),
    ("transcribe_enabled", "transcribe_enabled cannot be null. Send true or false."),
]


@pytest.mark.parametrize(("field", "said"), NO_NULL, ids=[field for field, _ in NO_NULL])
async def test_null_for_a_setting_that_has_no_none_is_refused_and_the_listing_still_answers(
    site: dict[str, Any], field: str, said: str
) -> None:
    """`{"hot_folders": null}` was stored as a JSON null: the PATCH answered
    500, and so did every listing of libraries after it, for everybody,
    until a second PATCH mended the row. The Libraries page then read "No
    libraries yet."."""
    before = await stored(site)
    answer = await patch(site, **{field: None})
    assert reason(answer) == f"Value error, {said}"
    assert await stored(site) == before
    http = site["http"]
    listing = await http.get("/api/v1/libraries")
    assert listing.status_code == 200, listing.text
    assert [library["name"] for library in listing.json()] == ["GELCO"]
    assert (await http.get(f"/api/v1/libraries/{site['library_id']}")).status_code == 200


async def test_null_is_still_a_value_where_it_means_none(site: dict[str, Any]) -> None:
    """The Libraries page sends `scan_interval_minutes: null` for "Manual
    only"; a null zone or output folder clears it, as "" does."""
    assert (
        await patch(
            site,
            scan_interval_minutes=60,
            time_zone="America/New_York",
            output_folder="Timelines",
            include_extensions=["mp4"],
        )
    ).is_success
    answer = await patch(
        site,
        scan_interval_minutes=None,
        time_zone=None,
        output_folder=None,
        include_extensions=None,
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert [
        body[name]
        for name in ("scan_interval_minutes", "time_zone", "output_folder", "include_extensions")
    ] == [None] * 4
    # Leaving a setting out is still not the same as sending null for it.
    assert (await patch(site, name="GELCO 2026")).status_code == 200
    assert (await stored(site))["hot_folders"] == ["To Sort"]


# --- an output folder the scanner would read as FrameFound's own storage -----


@pytest.mark.parametrize(
    "folder",
    [
        *sorted(STORE_MARKERS),
        *(f"Timelines/{marker}" for marker in sorted(STORE_MARKERS)),
        ".hidden",
        "Timelines/.built/Dec",
    ],
)
async def test_an_output_folder_named_like_framefound_s_own_storage_is_refused(
    site: dict[str, Any], folder: str
) -> None:
    """A timeline written into `.framefound-incoming` made a folder of that
    name on the share, and a scan skips whatever holds one: the whole
    library was flagged missing (compliance-v-1). The setting is where the
    default folder comes from, so it refuses the name when it is saved."""
    assert (await patch(site, output_folder="Timelines")).is_success
    bad = next(part for part in folder.split("/") if part.startswith("."))
    answer = await patch(site, output_folder=folder)
    assert reason(answer) == (
        f"Value error, The output folder cannot hold a folder named '{bad}': FrameFound keeps "
        "names that start with a dot for its own storage, and a scan skips a folder that holds "
        "one. Enter a folder whose name does not start with a dot, such as Timelines"
    )
    assert (await stored(site))["output_folder"] == "Timelines"


async def test_a_dot_inside_a_folder_name_is_an_ordinary_output_folder(
    site: dict[str, Any],
) -> None:
    answer = await patch(site, output_folder="Timelines/v1.2 built")
    assert answer.status_code == 200, answer.text
    assert (await stored(site))["output_folder"] == "Timelines/v1.2 built"


async def test_the_dialogue_level_is_stored_cleared_by_null_and_refused_out_of_range(
    site: dict[str, Any],
) -> None:
    """The loudness a timeline's dialogue is brought to (media/loudness.py).
    A library starts at -22; null turns the levelling off; a number nobody
    mixes to is refused with the range, and nothing is stored."""
    listed = (await site["http"].get(f"/api/v1/libraries/{site['library_id']}")).json()
    assert listed["dialogue_lufs"] == -22.0

    answer = await patch(site, dialogue_lufs=-20.04)
    assert answer.status_code == 200, answer.text
    assert answer.json()["dialogue_lufs"] == -20.0

    for wrong in (20, -3, -55):
        assert "-40 to -8" in reason(await patch(site, dialogue_lufs=wrong))
    async with site["factory"]() as db:
        library = await db.get(Library, site["library_id"])
        assert library is not None and library.dialogue_lufs == -20.0

    answer = await patch(site, dialogue_lufs=None)
    assert answer.status_code == 200, answer.text
    assert answer.json()["dialogue_lufs"] is None
    # Leaving it out of a later save does not bring it back.
    assert (await patch(site, time_zone="America/New_York")).json()["dialogue_lufs"] is None
