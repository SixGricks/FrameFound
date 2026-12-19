"""`revise_cut`: a cut in history is changed by naming only what changes
(nle/revise.py), and the result is the next version beside the one it
came from. The changes are applied by a pure function; the tool reads
the pieces from history and builds as `build_rough_cut` does."""

import pytest
from sqlalchemy import select
from test_mcp import _text, connect, env, serving  # noqa: F401 - pytest fixture
from test_mcp_video import _video

from framefound.db.models import Cut, CutPiece
from framefound.nle import revise
from framefound.nle.revise import ChangeIn, Entry, ReviseError
from framefound.nle.roughcut import CutIn

pytest.importorskip("mcp.server.mcpserver")


def cut_of(*spans: tuple[float, float]) -> list[Entry | None]:
    return [
        Entry(
            number, CutIn(id=f"clip{number}", in_s=a, out_s=b, note=f"n{number}"), f"{number}.mp4"
        )
        for number, (a, b) in enumerate(spans, start=1)
    ]


def ids(revision: revise.Revision) -> list[str]:
    return [cut.id for cut in revision.cuts]


def test_changes_name_pieces_as_the_cut_has_them_whatever_else_changes() -> None:
    pieces = cut_of((0, 4), (1, 5), (2, 6), (3, 7))

    made = revise.apply(
        pieces,
        [
            ChangeIn(do="drop", piece=1),
            # Still "piece 3" though piece 1 has gone.
            ChangeIn(do="trim", piece=3, out_s=4.5),
            ChangeIn(do="swap", piece=4, id="other", in_s=10, out_s=12),
            ChangeIn(do="add", piece=2, id="new", in_s=0, out_s=2, note="a breath"),
        ],
    )

    assert ids(made) == ["clip2", "new", "clip3", "other"]
    assert (made.cuts[2].in_s, made.cuts[2].out_s) == (2, 4.5)
    assert (made.cuts[3].in_s, made.cuts[3].out_s, made.cuts[3].note) == (10, 12, "n4")
    assert made.cuts[1].note == "a breath"
    assert made.said == [
        "Dropped piece 1.",
        "Trimmed piece 3 to 2-4.5s.",
        "Swapped piece 4 for other.",
        "Added new 0-2s after 2.",
    ]


def test_moves_are_made_last_and_in_the_order_given() -> None:
    made = revise.apply(
        cut_of((0, 1), (0, 1), (0, 1), (0, 1)),
        [
            ChangeIn(do="move", piece=4, to=1),
            ChangeIn(do="drop", piece=2),
            ChangeIn(do="move", piece=1, to=99),
            ChangeIn(do="add", piece=0, id="opener", out_s=3),
        ],
    )

    assert ids(made) == ["clip4", "opener", "clip3", "clip1"]
    assert made.said[-1] == "Moved piece 4 to place 1; 1 to place 4."


def test_a_piece_may_be_trimmed_and_moved_but_not_changed_twice() -> None:
    pieces = cut_of((0, 4), (1, 5))

    made = revise.apply(
        pieces, [ChangeIn(do="trim", piece=2, in_s=2), ChangeIn(do="move", piece=2, to=1)]
    )
    assert ids(made) == ["clip2", "clip1"] and made.cuts[0].in_s == 2

    with pytest.raises(ReviseError, match="changed twice"):
        revise.apply(
            cut_of((0, 4)), [ChangeIn(do="trim", piece=1, in_s=1), ChangeIn(do="drop", piece=1)]
        )


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ([], "No changes were given"),
        ([ChangeIn(do="drop", piece=3)], "no piece 3: the cut has pieces 1 to 2"),
        ([ChangeIn(do="drop", piece=0)], "no piece 0"),
        ([ChangeIn(do="trim", piece=1)], "trim needs"),
        ([ChangeIn(do="trim", piece=1, out_s=0)], "no length at all"),
        ([ChangeIn(do="swap", piece=1)], "swap needs `id`"),
        ([ChangeIn(do="add", piece=1)], "add needs `id`"),
        ([ChangeIn(do="add", piece=5, id="x")], "cannot be added after piece 5"),
        ([ChangeIn(do="move", piece=1)], "move needs `to`"),
        ([ChangeIn(do="drop", piece=1), ChangeIn(do="move", piece=1, to=2)], "dropped and moved"),
        ([ChangeIn(do="drop", piece=1), ChangeIn(do="drop", piece=2)], "leaves no cut"),
    ],
)
def test_every_refusal_is_a_sentence(changes: list[ChangeIn], words: str) -> None:
    with pytest.raises(ReviseError, match=words):
        revise.apply(cut_of((0, 4), (1, 5)), changes)


def test_a_piece_whose_clip_is_gone_cannot_be_changed_and_is_left_out() -> None:
    pieces: list[Entry | None] = [*cut_of((0, 4)), None, *cut_of((0, 1), (0, 1), (2, 3))[2:]]

    made = revise.apply(pieces, [ChangeIn(do="trim", piece=1, out_s=3)])
    assert ids(made) == ["clip1", "clip3"]
    with pytest.raises(ReviseError, match="no longer in the catalogue"):
        revise.apply(pieces, [ChangeIn(do="drop", piece=2)])
    assert revise.listing(pieces)[1].startswith("2 (clip no longer in the catalogue")


async def test_the_tool_lists_then_revises_and_keeps_both_versions(env: dict) -> None:  # noqa: F811
    video = str(await _video(env))
    photo = str(env["ids"]["barn-wide.jpg"])
    first = {
        "title": "Ledgerock 60",
        "profile": "Mac Mini",
        "cuts": [
            {"id": video, "in_s": 12.0, "out_s": 15.5, "note": "Look at that barn."},
            {"id": photo, "out_s": 3},
            {"id": video, "in_s": 40.0, "out_s": 44.0},
        ],
    }
    async with serving(env["app"]), connect(env["app"], env["reader"]) as session:
        built = await session.call_tool("build_rough_cut", first)
        assert not built.is_error, _text(built)
        async with env["factory"]() as db:
            original = (await db.execute(select(Cut))).scalar_one()

        listed = await session.call_tool("revise_cut", {"cut": str(original.id)})
        revised = await session.call_tool(
            "revise_cut",
            {
                "cut": str(original.id)[:8],
                "profile": "Mac Mini",
                "changes": [
                    {"do": "drop", "piece": 2},
                    {"do": "trim", "piece": 3, "out_s": 42.5},
                    {"do": "move", "piece": 3, "to": 1},
                ],
            },
        )
        refused = await session.call_tool(
            "revise_cut", {"cut": str(original.id), "changes": [{"do": "drop", "piece": 9}]}
        )

    said = _text(listed)
    assert "3 piece(s). Nothing was changed" in said
    assert f"1 DJI_0042.MP4 12-15.5s {video[:8]} | Look at that barn." in said
    assert "2 barn-wide.jpg" in said

    assert not revised.is_error, _text(revised)
    out = _text(revised)
    assert "version 2" in out
    assert "Revises cut" in out and "version 1." in out
    assert "Dropped piece 2. Trimmed piece 3 to 40-42.5s. Moved piece 3 to place 1." in out

    assert refused.is_error and "no piece 9" in _text(refused)
    assert "Nothing was built." in _text(refused)

    async with env["factory"]() as db:
        cuts = (await db.execute(select(Cut).order_by(Cut.version))).scalars().all()
        pieces = (
            (
                await db.execute(
                    select(CutPiece)
                    .where(CutPiece.cut_id == cuts[-1].id)
                    .order_by(CutPiece.position)
                )
            )
            .scalars()
            .all()
        )
        kept = await db.scalar(
            select(CutPiece.id).where(CutPiece.cut_id == cuts[0].id, CutPiece.position == 1)
        )
    assert [(c.version, c.title) for c in cuts] == [(1, "Ledgerock 60"), (2, "Ledgerock 60")]
    assert cuts[1].parent_id == cuts[0].id and (cuts[1].root_id or cuts[0].id) == cuts[0].id
    assert [(p.in_ms, p.out_ms) for p in pieces] == [(40_000, 42_500), (12_000, 15_500)]
    assert pieces[1].note == "Look at that barn."
    assert kept is not None, "the cut that was revised still has its pieces"
