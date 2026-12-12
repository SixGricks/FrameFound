"""Migration 0037 (migrations/versions/0037_december_fixes.py) adds nine
columns to `libraries`, `assets` and `scans`, leaves every row that was
there as it was, and takes the columns away again.

Two of the nine are NOT NULL with a default in the database that every
library already in the catalogue depends on: `hot_folders` '["To Sort"]'
and `capture_time_rules` '{}'. A later edit to either default, or to the
downgrade, would otherwise go unseen: CI only runs the chain over an empty
database.

The file is loaded by itself (the pattern of tests/test_cut_drafts_migration.py),
so it needs none of the migrations before it. The database it starts from
is the schema the models describe with 0037's own downgrade run over it: a
downgrade that missed anything shows up as an upgrade that cannot add it.
"""

import importlib.util
import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import Session

from framefound.db import models
from framefound.db.base import Base

NAME = "0037_december_fixes.py"
# What 0037 adds, and nothing else.
NEW_COLUMNS = {
    "libraries": {"time_zone", "capture_time_rules", "hot_folders", "output_folder"},
    "assets": {"frame_count", "damaged", "captured_wall", "captured_rule"},
    "scans": {"folder"},
}
VERSIONS = Path(__file__).parents[1] / "migrations" / "versions"
CAPTURED = datetime(2026, 12, 10, 14, 5, 9, tzinfo=UTC)


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{name[:4]}", VERSIONS / name)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(connection: sa.Connection, step: str) -> None:
    migration = load(NAME)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture()
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    """A database as it stood at 0036, holding a library, a clip and a scan.

    Foreign keys are off while migrating, as under alembic: SQLite rebuilds
    a table to drop a column, and dropping the old copy with them on would
    delete the rows that point at it.
    """
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'migrated.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        run(connection, "downgrade")
        catalogue(connection)
    yield engine
    engine.dispose()


def hexid(digit: str) -> str:
    return digit * 32


def type_text(kind: Any) -> str:
    return str(kind.compile(dialect=sqlite.dialect()))


def put(connection: sa.Connection, table: str, **values: Any) -> None:
    """Insert a row the way the application writes it: every NOT NULL column
    left out gets the model's Python default. The table is read from the
    database, so a row can be written before the upgrade."""
    made = sa.Table(table, sa.MetaData(), autoload_with=connection)
    described = Base.metadata.tables[table]
    row = dict(values)
    for column in made.columns:
        if column.name in row or column.nullable or column.primary_key:
            continue
        default = described.columns[column.name].default
        if isinstance(default, sa.ColumnDefault):
            row[column.name] = default.arg(None) if callable(default.arg) else default.arg
    connection.execute(made.insert().values(**row))


def catalogue(connection: sa.Connection) -> None:
    """A library, a clip with a capture time and a finished scan, as an
    install that has been running since before 0037 holds them."""
    put(connection, "libraries", id=hexid("2"), name="GELCO", root_path="/m/GELCO")
    put(
        connection,
        "assets",
        id=hexid("3"),
        library_id=hexid("2"),
        relative_path="To Sort/MVI_5240.MP4",
        filename="MVI_5240.MP4",
        extension="mp4",
        media_type="video",
        size_bytes=1,
        mtime=datetime(2026, 12, 10, 19, 5, 9, tzinfo=UTC),
        captured_at=CAPTURED,
    )
    put(connection, "scans", id=hexid("4"), library_id=hexid("2"), status="completed", files_seen=1)


def columns(connection: sa.Connection, table: str) -> dict[str, tuple[bool, str]]:
    """A table's columns as made: name to (nullable, type)."""
    return {
        column["name"]: (column["nullable"], type_text(column["type"]))
        for column in sa.inspect(connection).get_columns(table)
    }


def modelled(table: str) -> dict[str, tuple[bool, str]]:
    """The same, as the models describe it."""
    return {
        column.name: (bool(column.nullable), type_text(column.type))
        for column in Base.metadata.tables[table].columns
    }


def rows(connection: sa.Connection) -> dict[str, Any]:
    """What was in the catalogue before, read without the new columns."""
    return {
        "library": tuple(
            connection.execute(sa.text("SELECT id, name, root_path FROM libraries")).one()
        ),
        "asset": tuple(
            connection.execute(
                sa.text("SELECT id, library_id, relative_path, captured_at FROM assets")
            ).one()
        ),
        "scan": tuple(
            connection.execute(
                sa.text("SELECT id, library_id, status, files_seen FROM scans")
            ).one()
        ),
    }


def test_it_follows_the_cut_drafts_migration_and_has_its_number_to_itself() -> None:
    migration = load(NAME)
    assert (migration.revision, migration.down_revision) == ("0037", "0036")
    assert load("0036_cut_drafts.py").revision == "0036"
    # One file per number, and only one file after 0036: anything else is
    # two heads and an upgrade that will not run.
    assert [path.name for path in VERSIONS.glob("0037_*.py")] == [NAME]
    after = [
        path.name
        for path in sorted(VERSIONS.glob("0*.py"))
        if load(path.name).down_revision == "0036"
    ]
    assert after == [NAME]


def test_the_database_it_starts_from_has_none_of_the_new_columns(database: sa.Engine) -> None:
    with database.connect() as connection:
        for table, added in NEW_COLUMNS.items():
            wanted = modelled(table)
            assert added <= set(wanted), table
            assert set(columns(connection, table)) == set(wanted) - added, table


def test_the_migration_adds_the_nine_columns_and_the_tables_then_match_the_models(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: set(columns(connection, table)) for table in NEW_COLUMNS}
        run(connection, "upgrade")
        for table, added in NEW_COLUMNS.items():
            made = columns(connection, table)
            assert set(made) - before[table] == added, table
            assert made == modelled(table), table
        assert sum(len(added) for added in NEW_COLUMNS.values()) == 9

        # A NOT NULL column with no default of its own in the database would
        # make the upgrade fail on a catalogue that already has a library.
        inspector = sa.inspect(connection)
        for table, added in NEW_COLUMNS.items():
            for column in inspector.get_columns(table):
                if column["name"] in added and not column["nullable"]:
                    assert column["default"] is not None, f"{table}.{column['name']}"


def test_a_library_that_was_already_there_gets_to_sort_and_no_rules(database: sa.Engine) -> None:
    with database.begin() as connection:
        was = rows(connection)
        run(connection, "upgrade")
        assert rows(connection) == was
        library = connection.execute(sa.text("SELECT * FROM libraries")).mappings().one()
        asset = connection.execute(sa.text("SELECT * FROM assets")).mappings().one()
        scan = connection.execute(sa.text("SELECT * FROM scans")).mappings().one()

    # New footage is looked for in To Sort from the first minute, no zone is
    # assumed, and timelines go to the default folder until one is chosen.
    assert json.loads(library["hot_folders"]) == ["To Sort"]
    assert json.loads(library["capture_time_rules"]) == {}
    assert (library["time_zone"], library["output_folder"]) == (None, None)
    # No row is rewritten: a capture time changes only when an operator
    # runs `framefound ops fix_capture_times --apply`.
    assert datetime.fromisoformat(asset["captured_at"]).replace(tzinfo=UTC) == CAPTURED
    new = ("frame_count", "damaged", "captured_wall", "captured_rule")
    assert [asset[name] for name in new] == [None] * 4
    # A scan from before is of the whole library.
    assert scan["folder"] is None

    # The models read the defaults back as their own types, not as text.
    with Session(database) as session:
        read = session.get(models.Library, uuid.UUID(hexid("2")))
        assert read is not None
        assert (read.hot_folders, read.capture_time_rules) == (["To Sort"], {})
        assert (read.time_zone, read.output_folder) == (None, None)
        clip = session.get(models.Asset, uuid.UUID(hexid("3")))
        assert clip is not None
        assert clip.captured_at is not None
        assert clip.captured_at.replace(tzinfo=UTC) == CAPTURED
        assert (clip.frame_count, clip.damaged, clip.captured_wall) == (None, None, None)


def test_a_library_written_by_hand_after_the_upgrade_takes_the_defaults(
    database: sa.Engine,
) -> None:
    """An older server, or a restore script, writes a library without the
    new settings. It must not fail, and must not get JSON null."""
    with database.begin() as connection:
        run(connection, "upgrade")
        connection.execute(
            sa.text(
                "INSERT INTO libraries (id, name, root_path, read_only, exclude_globs, "
                "watcher_enabled, enabled, generate_proxies, proxy_resolution, "
                "transcribe_enabled, proxy_pattern, look_at_ingest) "
                "SELECT :id, 'Ledgerock', '/m/Ledgerock', read_only, exclude_globs, "
                "watcher_enabled, enabled, generate_proxies, proxy_resolution, "
                "transcribe_enabled, proxy_pattern, look_at_ingest FROM libraries"
            ),
            {"id": hexid("5")},
        )
        made = connection.execute(
            sa.text("SELECT hot_folders, capture_time_rules FROM libraries WHERE id = :id"),
            {"id": hexid("5")},
        ).one()
    assert (json.loads(made[0]), json.loads(made[1])) == (["To Sort"], {})


def test_downgrade_takes_away_exactly_what_upgrade_made_and_keeps_the_rows(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: columns(connection, table) for table in NEW_COLUMNS}
        was = rows(connection)
        run(connection, "upgrade")
        # Settings made while on 0037 go with their columns; the rest stays.
        connection.execute(
            sa.text("UPDATE libraries SET time_zone = 'America/New_York', hot_folders = '[]'")
        )
        connection.execute(sa.text("UPDATE assets SET frame_count = 240, damaged = 'cut short'"))
        connection.execute(sa.text("UPDATE scans SET folder = 'To Sort'"))
        run(connection, "downgrade")
        assert {table: columns(connection, table) for table in NEW_COLUMNS} == before
        assert rows(connection) == was

        # And up again: the library gets the defaults afresh.
        run(connection, "upgrade")
        assert rows(connection) == was
        library = connection.execute(sa.text("SELECT * FROM libraries")).mappings().one()
        assert json.loads(library["hot_folders"]) == ["To Sort"]
        assert library["time_zone"] is None
