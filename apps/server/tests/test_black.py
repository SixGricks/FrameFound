"""Black: stretches of a clip with no picture are found from the look
samples the motion pass already takes, end windows as a hard cut does,
and are left out of the shots offered (media/black.py)."""

from typing import Any

import numpy as np
import pytest
from sqlalchemy import select
from test_motion import FPS, H, W, _shifted, world  # noqa: F401 - `world` is a fixture
from test_shotlist import _names, env  # noqa: F401 - `env` is a fixture

from framefound.db.models import Asset, ShotWindow
from framefound.media import black, motion
from framefound.nle import shotlist


def test_dark_and_flat_is_black_and_a_night_shot_is_not() -> None:
    assert black.is_black(0.005, 0.003), "a capped lens"
    assert not black.is_black(0.05, 0.09), "a night shot has lights in it"
    assert not black.is_black(0.30, 0.01), "a grey card is flat but not dark"


def test_stretches_run_to_the_ends_of_the_clip_and_skip_a_flash() -> None:
    times = [i * 0.5 for i in range(20)]  # 0 .. 9.5 s
    bright = [0.4] * 20
    for i in (0, 1, 2, 3, 9, 17, 18, 19):
        bright[i] = 0.004
    flat = [0.003 if b < 0.01 else 0.2 for b in bright]

    found = black.stretches(times, bright, flat, 10.0)

    # 0-1.75 (the start), nothing for the single dark sample at 4.5 s
    # (half a second), and 8.25 to the clip's end.
    assert found == [(0.0, 1.75), (8.25, 10.0)]
    assert black.share(found, 0.0, 3.5) == pytest.approx(0.5)
    assert black.share(found, 2.0, 8.0) == 0.0
    assert black.stretches([], [], [], 10.0) == []


def test_a_window_says_whether_it_is_black_with_or_without_the_mark() -> None:
    assert black.of_window({"black": True, "brightness": 0.5, "contrast": 0.3})
    assert not black.of_window({"black": False, "brightness": 0.001, "contrast": 0.001})
    # Analysed before the mark existed: the means say it.
    assert black.of_window({"brightness": 0.004, "contrast": 0.002, "sky": "overcast"})
    assert not black.of_window({"brightness": 0.31, "contrast": 0.2, "sky": "direct"})
    assert not black.of_window({"sky": "direct"})
    assert not black.of_window(None)


def test_a_clip_that_opens_on_a_capped_lens_gives_a_black_window_then_its_shot(
    world: np.ndarray,  # noqa: F811
) -> None:
    def frames():  # type: ignore[no-untyped-def]
        dark = np.zeros((H, W, 3), dtype=np.uint8)
        for _ in range(int(3 * FPS)):
            yield dark
        x = 0.0
        for _ in range(int(5 * FPS)):
            x += 0.15 * W / FPS
            yield _shifted(world, x, 0.0)

    analysis = motion.analyse(frames(), FPS)
    found = motion.windows(analysis)
    track = motion.track(analysis)

    assert [bool(w.look.get("black")) for w in found] == [True, False]
    assert found[0].start_s == 0.0
    assert found[0].end_s == pytest.approx(3.0, abs=0.4)
    assert found[1].move == "pan"
    assert len(track["black"]) == 1
    assert track["black"][0][0] == 0.0
    assert track["black"][0][1] == pytest.approx(3.0, abs=0.4)


def test_a_clip_with_no_black_is_cut_as_before(world: np.ndarray) -> None:  # noqa: F811
    def frames():  # type: ignore[no-untyped-def]
        x = 0.0
        for _ in range(int(4 * FPS)):
            x += 0.15 * W / FPS
            yield _shifted(world, x, 0.0)

    analysis = motion.analyse(frames(), FPS)
    found = motion.windows(analysis)

    assert len(found) == 1 and found[0].look["black"] is False
    assert motion.track(analysis)["black"] == []


async def _blacken(env: dict[str, Any], name: str, look: dict[str, Any]) -> None:  # noqa: F811
    async with env["factory"]() as db:
        window = (
            await db.execute(select(ShotWindow).where(ShotWindow.asset_id == env["ids"][name]))
        ).scalar_one()
        window.look = look
        await db.commit()


async def test_black_windows_are_not_offered_as_shots(env: dict[str, Any]) -> None:  # noqa: F811
    await _blacken(env, "DJI_0900.MP4", {"black": True, "sky": "overcast"})
    # One analysed before the mark: only its means say it is black.
    await _blacken(env, "DJI_0700.MP4", {"brightness": 0.004, "contrast": 0.002})

    async with env["factory"]() as db:
        scan = await shotlist.scan_shots(db, shotlist.ShotFilter())
        static = await shotlist.scan_shots(db, shotlist.ShotFilter(moves=["static"]))

    assert sorted(_names(scan.shots)) == ["DJI_0800.MP4", "DJI_20261103051509_0639_D.MP4"]
    assert (scan.black, scan.scanned) == (2, 2)
    assert static.shots == [] and static.black == 1


async def test_a_piece_on_black_is_named_and_one_on_picture_is_not(
    env: dict[str, Any],  # noqa: F811
) -> None:
    await _blacken(env, "DJI_0900.MP4", {"black": True})
    ids = env["ids"]
    async with env["factory"]() as db:
        dark = await db.get(Asset, ids["DJI_0900.MP4"])
        fine = await db.get(Asset, ids["DJI_0800.MP4"])
        assert dark is not None and fine is not None
        found = await shotlist.pieces_on_black(
            db,
            [
                (dark.id, dark.filename, 0.0, 3.0),  # all of it on black
                (dark.id, dark.filename, 3.0, 9.0),  # a sixth of it
                (fine.id, fine.filename, 1.0, 5.0),
            ],
        )

    assert found == ["DJI_0900.MP4 0.0-3.0s"]
