"""Migration 0041 (migrations/versions/0041_same_picture.py) adds the
fingerprint of a shot's middle picture to its look, whose answer a look is
when it took another's, and a review's count of those. Additive: what was
there stays, and going back takes away only what was added."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
import test_december_fixes_migration as earlier
from alembic.migration import MigrationContext
from alembic.operations import Operations

from framefound.db.base import Base

NAME = "0041_same_picture.py"
NEW_COLUMNS = {"looks": {"still_hash", "same_as"}, "look_requests": {"same_picture"}}


def run(connection: sa.Connection, step: str) -> None:
    migration = earlier.load(NAME)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture()
def database(tmp_path: Path) -> Iterator[sa.Engine]:
    """A database as it stood at 0040, holding a review and a look."""
    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'migrated.db').as_posix()}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        run(connection, "downgrade")
        earlier.catalogue(connection)
        earlier.put(
            connection,
            "look_requests",
            id=earlier.hexid("6"),
            library_id=earlier.hexid("1"),
            folder="Interview",
            done=3,
        )
        earlier.put(
            connection,
            "looks",
            id=earlier.hexid("7"),
            asset_id=earlier.hexid("3"),
            start_ms=0,
            end_ms=4000,
            caption="A man at a desk.",
            request_id=earlier.hexid("6"),
        )
    yield engine
    engine.dispose()


def test_it_follows_cut_points_and_has_its_number_to_itself() -> None:
    migration = earlier.load(NAME)
    assert (migration.revision, migration.down_revision) == ("0041", "0040")
    assert [path.name for path in earlier.VERSIONS.glob("0041_*.py")] == [NAME]


def test_upgrade_adds_what_the_models_describe_and_keeps_the_rows(database: sa.Engine) -> None:
    with database.begin() as connection:
        for table, added in NEW_COLUMNS.items():
            assert not added & set(earlier.columns(connection, table))
        run(connection, "upgrade")
        for table in NEW_COLUMNS:
            assert earlier.columns(connection, table) == earlier.modelled(table)
        look = connection.execute(sa.text("SELECT caption, still_hash, same_as FROM looks")).one()
        review = connection.execute(sa.text("SELECT done, same_picture FROM look_requests")).one()
    # A look from before has no fingerprint: nothing takes its answer.
    assert tuple(look) == ("A man at a desk.", None, None)
    assert tuple(review) == (3, 0)


def test_downgrade_takes_away_exactly_what_upgrade_made_and_keeps_the_rows(
    database: sa.Engine,
) -> None:
    with database.begin() as connection:
        before = {table: earlier.columns(connection, table) for table in NEW_COLUMNS}
        run(connection, "upgrade")
        run(connection, "downgrade")
        for table in NEW_COLUMNS:
            assert earlier.columns(connection, table) == before[table]
        assert connection.execute(sa.text("SELECT caption FROM looks")).scalar() == (
            "A man at a desk."
        )
        assert connection.execute(sa.text("SELECT done FROM look_requests")).scalar() == 3
