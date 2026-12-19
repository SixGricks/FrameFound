"""A finished timeline read into cut history from the Cuts page
(nle/cut_import.py, POST /cuts/import): what it would record is shown
first, a clip that is not in the library is left out by name, the same
timeline is not recorded twice, and a file that is no timeline is
refused in a sentence."""

import contextlib

from sqlalchemy import select
from test_cuts_api import (  # noqa: F401 - fixtures
    FOLDER,
    URL,
    Api,
    _nothing_runs,
    env,
    said,
)

from framefound.db.models import AuditLog, Cut, CutPiece

# The app loads the connector on its first request, and `_nothing_runs`
# has replaced subprocess.Popen by then, which the mcp package reads as a
# class when it is imported. Load it here, where Popen is still itself.
with contextlib.suppress(ImportError):
    import mcp.server.mcpserver  # noqa: F401


def clip(name: str, start: int, in_f: int, out_f: int, path: str = "") -> str:
    url = f"<pathurl>file://localhost/Volumes/GELCO/{path}</pathurl>" if path else ""
    return (
        f"<clipitem><name>{name}</name><start>{start}</start><in>{in_f}</in><out>{out_f}</out>"
        "<rate><timebase>30</timebase><ntsc>FALSE</ntsc></rate>"
        f"<file id='{name}{start}'><name>{name}</name>{url}</file></clipitem>"
    )


def timeline(*clips: str, name: str = "Pete Rev 2") -> str:
    return (
        "<?xml version='1.0'?><!DOCTYPE xmeml><xmeml version='4'><sequence>"
        f"<name>{name}</name><media><video><track>{''.join(clips)}</track></video></media>"
        "</sequence></xmeml>"
    )


def sent(env: Api, xml: str, **more: object) -> dict:  # noqa: F811
    return {"library_id": str(env.library.id), "xml": xml, "filename": "Rev 2.xml", **more}


async def test_a_timeline_is_shown_first_and_then_recorded(env: Api) -> None:  # noqa: F811
    first, second = env.clips[0], env.clips[1]
    xml = timeline(
        # Later on the timeline, earlier in the file: order is by start.
        clip(second.filename, 90, 30, 150, f"{FOLDER}/{second.filename}"),
        clip(first.filename, 0, 60, 150),
        clip("Nowhere.MP4", 210, 0, 60),
    )

    looked = await env.http.post(f"{URL}/import", json=sent(env, xml))

    assert looked.status_code == 200, looked.text
    seen = looked.json()
    assert (seen["title"], seen["pieces"], seen["matched"]) == ("Pete Rev 2", 3, 2)
    assert seen["unmatched"] == ["Nowhere.MP4"]
    assert seen["duration_s"] == 7.0
    assert [line["name"] for line in seen["lines"]] == [
        first.filename,
        second.filename,
        "Nowhere.MP4",
    ]
    assert seen["lines"][0]["relative_path"] == first.relative_path
    assert seen["lines"][2]["asset_id"] is None
    assert seen["recorded_id"] is None and seen["already_id"] is None
    assert await env.count(Cut) == 0, "looking records nothing"

    kept = await env.http.post(
        f"{URL}/import",
        json=sent(env, xml, record=True, client="GELCO", cut_on="2026-11-01T12:00:00Z"),
    )

    assert kept.status_code == 200, kept.text
    async with env.factory() as db:
        cut = (await db.execute(select(Cut))).scalar_one()
        pieces = (await db.execute(select(CutPiece).order_by(CutPiece.position))).scalars().all()
        written = (
            await db.execute(select(AuditLog).where(AuditLog.event == "cuts.imported"))
        ).scalar_one()
    assert kept.json()["recorded_id"] == str(cut.id)
    assert (cut.title, cut.source, cut.piece_count, cut.version) == ("Pete Rev 2", "import", 2, 1)
    assert cut.created_at.date().isoformat() == "2026-11-01"
    assert [(p.filename, p.in_ms, p.out_ms) for p in pieces] == [
        (first.filename, 2000, 5000),
        (second.filename, 1000, 5000),
    ]
    assert written.detail["pieces"] == 2
    listed = await env.listing()
    assert any(family["title"] == "Pete Rev 2" for family in listed["cuts"])


async def test_the_same_timeline_is_not_recorded_twice(env: Api) -> None:  # noqa: F811
    xml = timeline(clip(env.clips[0].filename, 0, 0, 90))
    assert (
        await env.http.post(f"{URL}/import", json=sent(env, xml, record=True))
    ).status_code == 200

    looked = await env.http.post(f"{URL}/import", json=sent(env, xml))
    again = await env.http.post(f"{URL}/import", json=sent(env, xml, record=True))
    renamed = await env.http.post(f"{URL}/import", json=sent(env, xml, title="Pete Rev 3"))

    assert looked.json()["already_id"] is not None
    assert again.status_code == 409
    assert "already in cut history" in said(again)
    assert renamed.json()["already_id"] is None, "another title is another cut"
    assert await env.count(Cut) == 1


async def test_a_title_falls_back_to_the_sequence_then_the_file(env: Api) -> None:  # noqa: F811
    xml = timeline(clip(env.clips[0].filename, 0, 0, 90), name="")

    from_file = await env.http.post(f"{URL}/import", json=sent(env, xml))
    typed = await env.http.post(f"{URL}/import", json=sent(env, xml, title=" Spring film "))

    assert from_file.json()["title"] == "Rev 2"
    assert typed.json()["title"] == "Spring film"


async def test_what_is_not_a_timeline_is_refused_in_a_sentence(env: Api) -> None:  # noqa: F811
    empty = timeline()
    entity = timeline(clip("a.mp4", 0, 0, 30)).replace(
        "<!DOCTYPE xmeml>", '<!DOCTYPE xmeml [<!ENTITY a "aaaa">]>'
    )
    nothing_here = timeline(clip("Nowhere.MP4", 0, 0, 60))

    for xml, words in (
        ("not xml at all", "could not be read as a Final Cut Pro 7 XML timeline"),
        (empty, "no video clips"),
        (entity, "declares XML entities"),
    ):
        refused = await env.http.post(f"{URL}/import", json=sent(env, xml))
        assert refused.status_code == 422, refused.text
        assert words in said(refused)

    looked = await env.http.post(f"{URL}/import", json=sent(env, nothing_here))
    kept = await env.http.post(f"{URL}/import", json=sent(env, nothing_here, record=True))
    assert looked.status_code == 200 and looked.json()["matched"] == 0
    assert kept.status_code == 409 and "nothing was recorded" in said(kept)
    assert await env.count(Cut) == 0


async def test_a_read_only_account_cannot_import(env: Api) -> None:  # noqa: F811
    reader = await env.account("reader@example.com", "readonly")
    xml = timeline(clip(env.clips[0].filename, 0, 0, 90))

    refused = await reader.post(f"{URL}/import", json=sent(env, xml, record=True))

    assert refused.status_code == 403
    assert await env.count(Cut) == 0
