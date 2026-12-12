from structlog.testing import capture_logs

from framefound.scanner.stability import FileObservation, is_file_stable, looks_at_rest

NOW = 1_000_000.0


def obs(size: int = 100, mtime: float = NOW - 60, at: float = NOW, readable: bool = True):
    return FileObservation(
        size_bytes=size, mtime_epoch=mtime, observed_at_epoch=at, readable=readable
    )


def test_settled_file_is_stable() -> None:
    assert is_file_stable(obs(at=NOW - 5), obs())


def test_growing_file_is_unstable() -> None:
    assert not is_file_stable(obs(size=100, at=NOW - 5), obs(size=200))


def test_touched_file_is_unstable() -> None:
    assert not is_file_stable(obs(mtime=NOW - 60, at=NOW - 5), obs(mtime=NOW - 1))


def test_zero_byte_placeholder_is_unstable() -> None:
    assert not is_file_stable(obs(size=0, at=NOW - 5), obs(size=0))


def test_unreadable_file_is_unstable() -> None:
    assert not is_file_stable(obs(at=NOW - 5), obs(readable=False))


def test_fresh_mtime_needs_quiet_period() -> None:
    recent = NOW - 2  # modified 2s ago; default quiet period is 10s
    assert not is_file_stable(obs(mtime=recent, at=NOW - 1), obs(mtime=recent, at=NOW))


def test_looks_at_rest() -> None:
    assert looks_at_rest(100, NOW - 3600, NOW)
    assert not looks_at_rest(100, NOW - 5, NOW)  # too fresh
    assert not looks_at_rest(0, NOW - 3600, NOW)  # empty placeholder


# --- a date ahead of the clock ---------------------------------------------------
# A camera whose clock runs fast, and a copy that keeps the file's date. How
# long ago the file was written cannot be read from such a date, so the two
# looks decide alone. Before, the file waited until the clock passed its date.

AHEAD = NOW + 3000


def test_a_file_dated_ahead_of_the_clock_is_judged_on_the_two_looks() -> None:
    with capture_logs() as logged:
        assert is_file_stable(obs(mtime=AHEAD, at=NOW - 10), obs(mtime=AHEAD))
    assert [(e["event"], e["ahead_seconds"]) for e in logged] == [
        ("stability.dated_ahead_of_clock", 3000)
    ]


def test_looks_too_close_together_do_not_settle_a_file_dated_ahead() -> None:
    with capture_logs() as logged:
        assert not is_file_stable(obs(mtime=AHEAD, at=NOW - 5), obs(mtime=AHEAD))
    assert logged == [], "said when it is let through, so once for a file"


def test_a_file_dated_ahead_that_changed_between_the_looks_is_unstable() -> None:
    assert not is_file_stable(obs(size=100, mtime=AHEAD, at=NOW - 10), obs(size=200, mtime=AHEAD))
    assert not is_file_stable(obs(mtime=AHEAD, at=NOW - 10), obs(mtime=AHEAD + 5))
    assert not is_file_stable(obs(mtime=AHEAD, at=NOW - 10), obs(mtime=AHEAD, readable=False))


def test_an_empty_file_dated_ahead_still_waits_for_its_five_minutes() -> None:
    """Ten seconds between two looks does not tell a placeholder from a
    failed copy, whatever the date says."""
    assert not is_file_stable(obs(size=0, mtime=AHEAD, at=NOW - 10), obs(size=0, mtime=AHEAD))
    assert is_file_stable(obs(size=0, mtime=AHEAD, at=NOW - 300), obs(size=0, mtime=AHEAD))


def test_a_file_dated_in_the_past_is_judged_as_before() -> None:
    with capture_logs() as logged:
        assert is_file_stable(obs(at=NOW - 10), obs())
        recent = NOW - 2
        assert not is_file_stable(obs(mtime=recent, at=NOW - 10), obs(mtime=recent))
    assert logged == []
