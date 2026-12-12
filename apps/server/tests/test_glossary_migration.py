"""Migration 0038 (migrations/versions/0038_glossary_and_words.py) adds the
glossary to libraries, word timing and the heard text to transcript
segments, and the hand-correction mark to transcripts. Additive: what was
there stays, and going back takes away only what was added."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
import test_december_fixes_migration as earlier
from alembic.migration import MigrationContext
from alembic.operations import Operations

from framefound.db.base import Base

NAME = "0038_glossary_and_words.py"
NEW_COLUMNS = {
    "libraries": {"glossary"},
    "transcripts": {"corrected_at"},
    "transcript_segments": {"words", "heard"},
}


def run(connection: sa.Connection, step: str) -> None:
    migration = earlier.load(NAME)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture()
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    """A database as it stood at 0037, holding a library and a transcript."""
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
            full_text="Andrew Malik runs the crew.",
            segment_count=1,
        )
        earlier.put(
            connection,
            "transcript_segments",
            id=earlier.hexid("7"),
            transcript_id=earlier.hexid("6"),
            start_ms=0,
            end_ms=3000,
            text="Andrew Malik runs the crew.",
        )
    yield engine
    engine.dispose()


def test_it_follows_the_december_fixes_and_has_its_number_to_itself() -> None:
    migration = earlier.load(NAME)
    assert (migration.revision, migration.down_revision) == ("0038", "0037")
    assert earlier.load(earlier.NAME).revision == "0037"
    assert [path.name for path in earlier.VERSIONS.glob("0038_*.py")] == [NAME]


def test_upgrade_adds_what_the_models_describe_and_keeps_the_rows(database: sa.Engine) -> None:
    with database.begin() as connection:
        for table, added in NEW_COLUMNS.items():
            assert not added & set(earlier.columns(connection, table))
        run(connection, "upgrade")
        for table in NEW_COLUMNS:
            assert earlier.columns(connection, table) == earlier.modelled(table)
        glossary = connection.execute(sa.text("SELECT glossary FROM libraries")).scalar_one()
        segment = connection.execute(
            sa.text("SELECT text, words, heard FROM transcript_segments")
        ).one()
        corrected = connection.execute(sa.text("SELECT corrected_at FROM transcripts")).scalar_one()
    assert json.loads(glossary) == []
    assert tuple(segment) == ("Andrew Malik runs the crew.", None, None)
    assert corrected is None


def test_a_library_written_without_a_glossary_gets_an_empty_one(database: sa.Engine) -> None:
    with database.begin() as connection:
        run(connection, "upgrade")
        connection.execute(
            sa.text(
                "INSERT INTO libraries (id, name, root_path, read_only, exclude_globs, "
                "watcher_enabled, enabled, generate_proxies, proxy_resolution, "
                "transcribe_enabled, proxy_pattern, look_at_ingest, capture_time_rules, "
                "hot_folders) "
                "SELECT :id, 'Ledgerock', '/m/Ledgerock', read_only, exclude_globs, "
                "watcher_enabled, enabled, generate_proxies, proxy_resolution, "
                "transcribe_enabled, proxy_pattern, look_at_ingest, capture_time_rules, "
                "hot_folders FROM libraries"
            ),
            {"id": earlier.hexid("5")},
        )
        made = connection.execute(
            sa.text("SELECT glossary FROM libraries WHERE id = :id"), {"id": earlier.hexid("5")}
        ).scalar_one()
    assert json.loads(made) == []


def test_downgrade_takes_away_exactly_what_upgrade_made_and_keeps_the_rows(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: earlier.columns(connection, table) for table in NEW_COLUMNS}
        run(connection, "upgrade")
        connection.execute(sa.text("""UPDATE libraries SET glossary = '[{"term": "GELCO"}]'"""))
        connection.execute(sa.text("UPDATE transcript_segments SET heard = 'as heard'"))
        run(connection, "downgrade")
        assert {table: earlier.columns(connection, table) for table in NEW_COLUMNS} == before
        text = connection.execute(sa.text("SELECT text FROM transcript_segments")).scalar_one()
        name = connection.execute(sa.text("SELECT name FROM libraries")).scalar_one()
    assert (text, name) == ("Andrew Malik runs the crew.", "GELCO")
