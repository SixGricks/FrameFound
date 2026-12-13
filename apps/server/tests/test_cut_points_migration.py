"""Migration 0040 (migrations/versions/0040_cut_points.py) adds the in and
out points of each transcript segment. Additive: what was there stays, and
going back takes away only what was added."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
import test_december_fixes_migration as earlier
from alembic.migration import MigrationContext
from alembic.operations import Operations

from framefound.db.base import Base

NAME = "0040_cut_points.py"
NEW_COLUMNS = {"transcript_segments": {"cut_in_ms", "cut_out_ms"}}


def run(connection: sa.Connection, step: str) -> None:
    migration = earlier.load(NAME)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture()
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    """A database as it stood at 0039, holding a transcript."""
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'migrated.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        run(connection, "downgrade")
        earlier.catalogue(connection)
        earlier.put(
            connection,
            "transcripts",
            id=earlier.hexid("6"),
            asset_id=earlier.hexid("3"),
            language="en",
            model_name="faster-whisper/base",
            full_text="Corey ran the crew.",
            segment_count=1,
        )
        earlier.put(
            connection,
            "transcript_segments",
            id=earlier.hexid("7"),
            transcript_id=earlier.hexid("6"),
            start_ms=0,
            end_ms=3000,
            text="Corey ran the crew.",
        )
    yield engine
    engine.dispose()


def test_it_follows_loudness_and_has_its_number_to_itself() -> None:
    migration = earlier.load(NAME)
    assert (migration.revision, migration.down_revision) == ("0040", "0039")
    assert [path.name for path in earlier.VERSIONS.glob("0040_*.py")] == [NAME]


def test_upgrade_adds_what_the_models_describe_and_keeps_the_rows(database: sa.Engine) -> None:
    with database.begin() as connection:
        for table, added in NEW_COLUMNS.items():
            assert not added & set(earlier.columns(connection, table))
        run(connection, "upgrade")
        for table in NEW_COLUMNS:
            assert earlier.columns(connection, table) == earlier.modelled(table)
        segment = connection.execute(
            sa.text("SELECT text, cut_in_ms, cut_out_ms FROM transcript_segments")
        ).one()
    assert tuple(segment) == ("Corey ran the crew.", None, None)


def test_downgrade_takes_away_exactly_what_upgrade_made_and_keeps_the_rows(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: earlier.columns(connection, table) for table in NEW_COLUMNS}
        run(connection, "upgrade")
        connection.execute(sa.text("UPDATE transcript_segments SET cut_in_ms = 880"))
        run(connection, "downgrade")
        assert {table: earlier.columns(connection, table) for table in NEW_COLUMNS} == before
        text = connection.execute(sa.text("SELECT text FROM transcript_segments")).scalar_one()
    assert text == "Corey ran the crew."
