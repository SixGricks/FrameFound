"""A timeline built in the chat panel is a download, and nothing else.

When the builders began writing their file, every build in the panel also
left a copy at `<library>/_framefound/<title>.xml`, and a second, third
copy when asked again: not asked for, not confirmed, and not said to the
operator, whose panel shows only the download. The panel calls the
builders with `return_xml`, which writes no file anywhere, and it may not
name a place in a library: its caller has the read and tag scopes only.
"""

import json
from typing import Any

from test_builder_output import _share, _tree
from test_chat import Chat, answer, chat, results, say, text_of, use  # noqa: F401 - fixture
from test_mcp import env  # noqa: F401 - pytest fixture
from test_mcp_video import _video

from framefound.chat import store
from framefound.config import get_settings


def _everything(chat: Chat, root: Any) -> tuple[list[str], list[str]]:  # noqa: F811
    """Every file under every library root, and under the data folder's
    outputs: the two places a builder could have left one."""
    return _tree(root), _tree(get_settings().data_dir / "outputs")


async def test_a_build_in_the_panel_writes_no_file_to_a_library_or_the_data_folder(
    chat: Chat,  # noqa: F811
) -> None:
    root = await _share(chat.env)
    video = str(await _video(chat.env))
    before = _everything(chat, root)
    conversation = await chat.new()
    chat.script.then(
        answer(
            use(
                "toolu_cut",
                "build_rough_cut",
                title="Ledgerock 60",
                cuts=[{"id": video, "in_s": 12, "out_s": 16}],
                profile="Mac Mini",
            ),
            use(
                "toolu_selects",
                "build_selects",
                title="Ledgerock",
                moments=[{"id": video, "at_s": 30.5}],
            ),
        ),
        answer(say("Both are ready to download.")),
    )
    await chat.say(conversation, "Cut me four seconds of the barn line, and selects")

    assert (
        _everything(chat, root) == before == ([str(p) for p in ("2026", "2026/barn-wide.jpg")], [])
    )
    cut, selects = results(chat.script.requests[1]["messages"][2])
    for result in (cut, selects):
        told_claude = json.loads(text_of(result))
        assert "download" in told_claude["xml"] and "<?xml" not in text_of(result)
        # What Claude is told about the file is what the operator sees happen.
        assert told_claude["file"]["path"] is None
        assert told_claude["file"]["note"] == (
            "The timeline is handed over as a download in this chat; nothing was written to "
            "the library."
        )
    # The download itself is still made, under the conversation's own folder.
    calls = await chat.calls(conversation)
    assert sorted(call.artifact_name for call in calls) == [
        "Ledgerock 60.xml",
        "Ledgerock selects.xml",
    ]
    for call in calls:
        path = store.artifact_file(call.artifact_path)
        assert path is not None and path.read_text(encoding="utf-8").startswith("<?xml")


async def test_the_panel_cannot_name_a_place_in_a_library(chat: Chat) -> None:  # noqa: F811
    """The panel's model could pass `output_path` and make folders anywhere
    in a library without the operator's yes. It is refused in words written
    for the panel, and nothing is built or recorded."""
    root = await _share(chat.env)
    video = str(await _video(chat.env))
    before = _everything(chat, root)
    conversation = await chat.new()
    chat.script.then(
        answer(
            use(
                "toolu_cut",
                "build_rough_cut",
                title="Ledgerock 60",
                cuts=[{"id": video, "in_s": 12, "out_s": 16}],
                output_path="Anywhere/In/The Library",
            ),
            use(
                "toolu_selects",
                "build_selects",
                title="Ledgerock",
                moments=[{"id": video, "at_s": 30.5}],
                output_path="Anywhere/In/The Library/s.xml",
            ),
        ),
        answer(say("I cannot put it there; here is the download instead.")),
    )
    await chat.say(conversation, "Put the cut in Anywhere/In/The Library")

    for result in results(chat.script.requests[1]["messages"][2]):
        assert result.get("is_error") is True
        assert (
            "The chat panel does not write into a library, so output_path cannot be used here "
            "and nothing was built. Call again without output_path: the timeline is handed to "
            "the operator as a download in this chat."
        ) in text_of(result)
    assert _everything(chat, root) == before
    assert all(call.artifact_name is None for call in await chat.calls(conversation))
    from sqlalchemy import select

    from framefound.db.models import Cut

    async with chat.db() as db:
        assert (await db.execute(select(Cut))).first() is None
