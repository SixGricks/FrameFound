"""Migration 0039 (migrations/versions/0039_loudness.py) adds a loudness to
transcript segments and a dialogue level to libraries. Additive: what was
there stays, an existing library starts at -22 LUFS, and going back takes
away only what was added."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
import test_december_fixes_migration as earlier
from alembic.migration import MigrationContext
from alembic.operations import Operations

from framefound.db.base import Base

NAME = "0039_loudness.py"
NEW_COLUMNS = {
    "libraries": {"dialogue_lufs"},
    "transcript_segments": {"loudness_lufs"},
    "cut_pieces": {"gain_db"},
}


def run(connection: sa.Connection, step: str) -> None:
    migration = earlier.load(NAME)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture()
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    """A database as it stood at 0038, holding a library and a transcript."""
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
            full_text="We are the George E. Ley Company.",
            segment_count=1,
        )
        earlier.put(
            connection,
            "transcript_segments",
            id=earlier.hexid("7"),
            transcript_id=earlier.hexid("6"),
            start_ms=0,
            end_ms=3000,
            text="We are the George E. Ley Company.",
        )
    yield engine
    engine.dispose()


def test_it_follows_the_glossary_and_has_its_number_to_itself() -> None:
    migration = earlier.load(NAME)
    assert (migration.revision, migration.down_revision) == ("0039", "0038")
    assert [path.name for path in earlier.VERSIONS.glob("0039_*.py")] == [NAME]


def test_upgrade_adds_what_the_models_describe_and_keeps_the_rows(database: sa.Engine) -> None:
    with database.begin() as connection:
        for table, added in NEW_COLUMNS.items():
            assert not added & set(earlier.columns(connection, table))
        run(connection, "upgrade")
        for table in NEW_COLUMNS:
            assert earlier.columns(connection, table) == earlier.modelled(table)
        level = connection.execute(sa.text("SELECT dialogue_lufs FROM libraries")).scalar_one()
        segment = connection.execute(
            sa.text("SELECT text, loudness_lufs FROM transcript_segments")
        ).one()
    # A library that was there before is levelled like a new one.
    assert level == -22.0
    assert tuple(segment) == ("We are the George E. Ley Company.", None)


def test_downgrade_takes_away_exactly_what_upgrade_made_and_keeps_the_rows(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: earlier.columns(connection, table) for table in NEW_COLUMNS}
        run(connection, "upgrade")
        connection.execute(sa.text("UPDATE transcript_segments SET loudness_lufs = -18.2"))
        run(connection, "downgrade")
        assert {table: earlier.columns(connection, table) for table in NEW_COLUMNS} == before
        text = connection.execute(sa.text("SELECT text FROM transcript_segments")).scalar_one()
        name = connection.execute(sa.text("SELECT name FROM libraries")).scalar_one()
    assert (text, name) == ("We are the George E. Ley Company.", "GELCO")
