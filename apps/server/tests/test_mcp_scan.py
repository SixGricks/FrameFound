"""The MCP `scan` tool: Claude starts a scan instead of asking someone to.

On Dec 10 new footage sat uncatalogued until the person at the keyboard
pressed Scan now, twice, because nothing Claude could call would start one.
The tool queues the same scan that button does. What is pinned here is what
makes it safe to hand out: it needs its own scope, it never queues the same
work twice, a mistyped folder queues nothing and names the folders that are
there, and every request is in the audit log with who asked.

Driven through a real MCP client over the real transport, like the rest of
the connector's tests.
"""

import shutil
from pathlib import Path

import pytest
from sqlalchemy import select
from structlog.testing import capture_logs
from test_mcp import _text, connect, env, serving  # noqa: F401  (env is a fixture)

from framefound.auth import panel_tokens
from framefound.db.models import AuditLog, Library, Scan, User

pytest.importorskip("mcp.server.mcpserver")


@pytest.fixture()
async def scanning(env: dict, tmp_path: Path) -> dict:  # noqa: F811
    """The shared environment, with the Intel library's folder on disk and a
    token that may start scans."""
    root = tmp_path / "intel"
    (root / "To Sort").mkdir(parents=True)
    (root / "To Sort" / "MVI_5243.MP4").write_bytes(b"a clip")
    (root / "Coatesville" / "2026").mkdir(parents=True)
    (root / "Coatesville" / "2026" / "a.jpg").write_bytes(b"a photo")
    resp = await env["client"].post(
        "/api/v1/auth/panel-tokens",
        json={"name": "Claude with scan", "host": "mcp", "scopes": ["read", "scan"]},
    )
    assert resp.status_code == 201, resp.text
    return {**env, "scanner": resp.json()["token"], "root": root}


async def _scans(scanning: dict) -> list[Scan]:
    async with scanning["factory"]() as db:
        return list((await db.execute(select(Scan).order_by(Scan.created_at))).scalars())


async def test_a_token_without_the_scan_scope_is_told_how_to_get_one(scanning: dict) -> None:
    """A token that can read and tag is not thereby allowed to set the
    server to work. The refusal has to say what is missing and where to get
    it, or the next step is a guess."""
    async with serving(scanning["app"]), connect(scanning["app"], scanning["tagger"]) as session:
        refused = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})

    assert refused.is_error
    said = _text(refused)
    # The box on the Security page is labelled "Allow starting scans"; the
    # refusal names it as the page does, and says whose token it must be.
    assert "is not allowed to start scans" in said
    assert "Security page" in said and "'Allow starting scans' ticked" in said
    assert "admin" in said
    assert await _nothing_was_queued_or_audited(scanning)


async def _nothing_was_queued_or_audited(scanning: dict) -> bool:
    async with scanning["factory"]() as db:
        asked = (
            await db.execute(select(AuditLog).where(AuditLog.event == "library.scan_requested"))
        ).scalar_one_or_none()
    return await _scans(scanning) == [] and asked is None


async def _token_of(scanning: dict, role: str) -> str:
    """A token with the scan scope, made by an account of `role` for itself
    (the Security page lets any signed-in account tick the box)."""
    async with scanning["factory"]() as db:
        member = User(email=f"{role}@example.com", password_hash="x", role=role)
        db.add(member)
        await db.flush()
        minted = await panel_tokens.mint(
            db, user=member, name=f"{role}'s own", host="mcp", scopes=["read", "scan"]
        )
        await db.commit()
    return minted.plaintext


async def test_an_ordinary_accounts_token_cannot_start_a_scan_even_with_the_box_ticked(
    scanning: dict,
) -> None:
    """Scan now in the web app is for admins only. A token must not let an
    ordinary account start what its owner could not start in a browser, and
    the refusal has to say that the account is what is missing, not the box:
    told to tick it again, the owner would go round in a circle."""
    token = await _token_of(scanning, "user")
    async with serving(scanning["app"]), connect(scanning["app"], token) as session:
        refused = await session.call_tool("scan", {"library": "Intel"})

    assert refused.is_error
    said = _text(refused)
    assert "does not belong to an admin account" in said
    assert "Ask an admin" in said and "Scan now on the Libraries page" in said
    assert "lacks" not in said and "Create one" not in said, "the box is ticked already"
    assert await _nothing_was_queued_or_audited(scanning)


async def test_a_read_only_accounts_token_cannot_start_a_scan(scanning: dict) -> None:
    """The same rule for the account that may change nothing at all."""
    token = await _token_of(scanning, "readonly")
    async with serving(scanning["app"]), connect(scanning["app"], token) as session:
        refused = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})

    assert refused.is_error
    assert "does not belong to an admin account" in _text(refused)
    assert await _nothing_was_queued_or_audited(scanning)


async def test_with_the_scope_a_folder_scan_is_queued_and_who_asked_is_recorded(
    scanning: dict,
) -> None:
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        with capture_logs() as logs:
            queued = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})

    assert not queued.is_error, _text(queued)
    said = _text(queued)
    assert said.splitlines()[0] == "Queued a scan of Intel / To Sort."
    assert "within a few seconds" in said and "processing_status" in said
    assert len(said.splitlines()) == 3 and len(said) < 400, "two or three short lines"
    (scan,) = await _scans(scanning)
    assert (scan.status, scan.folder) == ("pending", "To Sort")
    async with scanning["factory"]() as db:
        entry = (
            await db.execute(select(AuditLog).where(AuditLog.event == "library.scan_requested"))
        ).scalar_one()
        admin = (await db.execute(select(User))).scalar_one()
        library = (await db.execute(select(Library))).scalar_one()
    assert entry.actor_user_id == admin.id
    assert entry.detail == {
        "name": "Intel",
        "folder": "To Sort",
        "via": "mcp",
        "token": "Claude with scan",
    }
    assert scan.library_id == library.id
    assert [e for e in logs if e["event"] == "mcp.scan_queued"] == [
        {
            "event": "mcp.scan_queued",
            "log_level": "info",
            "library": "Intel",
            "folder": "To Sort",
            "by": "Claude with scan",
        }
    ]


async def test_asking_twice_queues_once(scanning: dict) -> None:
    """Asked again while the first is still waiting, a second row would only
    read the same folder twice and hold up whatever is queued behind it."""
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        first = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})
        again = await session.call_tool("scan", {"library": "Intel", "folder": "to sort/"})

    assert not first.is_error and not again.is_error
    assert _text(again).splitlines()[0] == (
        "Nothing queued: a scan of Intel / To Sort is waiting to start."
    )
    assert len(await _scans(scanning)) == 1
    async with scanning["factory"]() as db:
        entries = (
            await db.execute(select(AuditLog).where(AuditLog.event == "library.scan_requested"))
        ).scalars()
        assert len(list(entries)) == 1


async def test_a_whole_library_scan_already_takes_in_the_folder(scanning: dict) -> None:
    async with scanning["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        db.add(Scan(library_id=library.id, status="running"))
        await db.commit()
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        folder = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})
        whole = await session.call_tool("scan", {"library": "Intel"})

    assert _text(folder).splitlines()[0] == (
        "Nothing queued: a scan of the whole Intel library is running and takes in To Sort."
    )
    assert _text(whole).splitlines()[0] == (
        "Nothing queued: a scan of the whole Intel library is running."
    )
    assert len(await _scans(scanning)) == 1


async def test_a_folder_scan_under_way_does_not_stand_in_for_the_rest(scanning: dict) -> None:
    """A scan of `To Sort` covers `To Sort` and what is under it, and nothing
    else: another folder, or the whole library, still has to be queued."""
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        await session.call_tool("scan", {"library": "Intel", "folder": "Coatesville"})
        inside = await session.call_tool("scan", {"library": "Intel", "folder": "Coatesville/2026"})
        other = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})
        whole = await session.call_tool("scan", {"library": "Intel"})

    assert _text(inside).splitlines()[0] == (
        "Nothing queued: a scan of Intel / Coatesville is waiting to start "
        "and takes in Coatesville/2026."
    )
    assert _text(other).splitlines()[0] == "Queued a scan of Intel / To Sort."
    assert "It starts when the scan ahead of it finishes." in _text(other)
    assert _text(whole).splitlines()[0] == "Queued a scan of the whole Intel library."
    assert "It starts when the scans ahead of it finish." in _text(whole)
    queued = {scan.folder for scan in await _scans(scanning)}
    assert queued == {"Coatesville", "To Sort", None}
    assert len(await _scans(scanning)) == 3


async def test_an_unknown_library_names_the_ones_there_are(scanning: dict) -> None:
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        unknown = await session.call_tool("scan", {"library": "Gelco"})
        blank = await session.call_tool("scan", {"library": " "})

    assert unknown.is_error and "No library called 'Gelco'. Libraries: Intel" in _text(unknown)
    assert blank.is_error and "Say which library to scan. Libraries: Intel" in _text(blank)
    assert await _scans(scanning) == []


async def test_a_folder_that_is_not_there_queues_nothing_and_names_what_is(
    scanning: dict,
) -> None:
    """A queued scan of a mistyped folder would fail a minute later, where
    nobody asking through Claude would see it."""
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        missing = await session.call_tool("scan", {"library": "Intel", "folder": "To Srot"})
        deeper = await session.call_tool("scan", {"library": "Intel", "folder": "Coatesville/2025"})
        outside = await session.call_tool("scan", {"library": "Intel", "folder": "../elsewhere"})

    said = _text(missing)
    assert missing.is_error
    assert "No folder 'To Srot' in the library's top folder." in said
    assert "Folders there: Coatesville, To Sort." in said
    assert "Nothing was queued." in said and "leave `folder` out" in said
    assert deeper.is_error
    assert "No folder '2025' in 'Coatesville'. Folders there: 2026." in _text(deeper)
    assert outside.is_error and "Nothing was queued." in _text(outside)
    assert await _scans(scanning) == []


async def test_a_share_that_cannot_be_read_queues_nothing_and_says_so(scanning: dict) -> None:
    """With the share unmounted the mountpoint is an empty folder. A scan
    queued then would fail, and for the whole library mark it unmounted;
    better to say now what is wrong and what to check."""
    shutil.rmtree(scanning["root"])
    scanning["root"].mkdir()
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        down = await session.call_tool("scan", {"library": "Intel", "folder": "To Sort"})

    said = _text(down)
    assert down.is_error
    assert said.count("Intel cannot be read right now:") == 1
    assert "Nothing was queued." in said and "mounted on the server" in said
    assert await _scans(scanning) == []


async def test_a_library_that_is_switched_off_is_not_scanned(scanning: dict) -> None:
    async with scanning["factory"]() as db:
        library = (await db.execute(select(Library))).scalar_one()
        library.enabled = False
        await db.commit()
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        off = await session.call_tool("scan", {"library": "Intel"})

    assert off.is_error and "switched off" in _text(off) and "Libraries page" in _text(off)
    assert await _scans(scanning) == []


async def test_the_folder_is_stored_as_the_disk_spells_it(scanning: dict) -> None:
    """Typed in another case, the folder is still the one on disk, and it is
    the disk's spelling that the scan and the catalogue must carry."""
    async with serving(scanning["app"]), connect(scanning["app"], scanning["scanner"]) as session:
        queued = await session.call_tool(
            "scan", {"library": "intel", "folder": "/COATESVILLE/2026/"}
        )

    assert _text(queued).splitlines()[0] == "Queued a scan of Intel / Coatesville/2026."
    (scan,) = await _scans(scanning)
    assert scan.folder == "Coatesville/2026"


async def test_the_tool_says_what_it_is_for_and_what_it_needs(scanning: dict) -> None:
    async with serving(scanning["app"]), connect(scanning["app"], scanning["reader"]) as session:
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}

    scan = tools["scan"]
    assert "'scan' scope" in (scan.description or "")
    assert set(scan.input_schema["properties"]) == {"library", "folder"}
    assert scan.input_schema["required"] == ["library"]
