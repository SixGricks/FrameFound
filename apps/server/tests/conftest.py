"""Test fixtures: in-memory SQLite database, app with overridden session.

The schema is created lazily inside the first request's event loop —
aiosqlite connections are bound to the loop that created them, so creating
tables on a separate loop would break under TestClient.
"""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from framefound.auth.router import address_limiter, login_limiter
from framefound.config import get_settings
from framefound.db.base import Base
from framefound.db.engine import get_session
from framefound.local_models import schedule as _schedule

TEST_SETUP_TOKEN = "test-setup-token-123"

# The local AI memory budgets these tests were written with: 8 GB by day and
# 20 GB overnight, the defaults until 2026-12-13. Many tests place a model
# between the two to make it wait for the night. What an install really
# starts with is asserted in test_local_models_schedule.py. Set here, at
# import, because test modules build `Budgets()` as they are loaded.
_schedule.DEFAULT_DAY_GB = 8.0
_schedule.DEFAULT_NIGHT_GB = 20.0


@pytest.fixture()
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[FastAPI]:
    monkeypatch.setenv("FRAMEFOUND_SETUP_TOKEN", TEST_SETUP_TOKEN)
    monkeypatch.setenv("FRAMEFOUND_MEDIA_ROOT", str(tmp_path))
    monkeypatch.setenv("FRAMEFOUND_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FRAMEFOUND_SECRET_KEY", "test-secret-key-for-signing")
    get_settings.cache_clear()
    login_limiter._buckets.clear()  # module-level limiter persists across tests
    address_limiter._buckets.clear()

    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # one shared in-memory DB across connections
    )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    schema_ready = False

    async def override_session() -> AsyncIterator[AsyncSession]:
        nonlocal schema_ready
        if not schema_ready:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            schema_ready = True
        async with factory() as session:
            yield session

    from framefound.main import create_app

    application = create_app()
    application.dependency_overrides[get_session] = override_session
    yield application
    get_settings.cache_clear()


@pytest.fixture()
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


# `configure_logging` asks structlog to cache each logger at its first use,
# and a cached logger never reaches `capture_logs`. A test that started the
# app before a test that reads a module's logs made the second one fail,
# depending on the order they ran in. Under test nothing is cached.
_configure = structlog.configure


def _configure_without_cache(*args: Any, **kwargs: Any) -> None:
    kwargs["cache_logger_on_first_use"] = False
    _configure(*args, **kwargs)


structlog.configure = _configure_without_cache
