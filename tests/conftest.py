"""Shared test fixtures.

Pure-CPU unit tests (parsers, request_builder, errors, config, limiter)
do NOT touch any DB-related fixture and therefore never trigger the
session-scoped `_engine` setup — running them against a host without
Postgres works fine.

DB-backed tests opt in by requesting `session` or `db_inited`; both
fixtures depend on `_clean_tables`, which truncates between tests so
the table-cleanup behavior is preserved without making it autouse.
"""
import os
import pytest
import pytest_asyncio
import respx
from sqlalchemy.ext.asyncio import (
    AsyncSession, async_sessionmaker, create_async_engine,
)
from ai_gateway.db import Base
from ai_gateway.db import session as db_session

TEST_DB_URL = os.environ.get(
    "GATEWAY_TEST_DB_URL",
    "postgresql+asyncpg://gateway:gateway@localhost/gateway_test",
)


@pytest_asyncio.fixture(scope="session")
async def _engine():
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def _clean_tables(_engine):
    """Truncates every table after the test.  Not autouse — opt in by
    requesting `session` or `db_inited` (or directly).  Tests that don't
    use DB fixtures don't trigger `_engine`, so they don't need a live
    Postgres."""
    yield
    async with _engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())


@pytest_asyncio.fixture
async def session(_engine, _clean_tables) -> AsyncSession:
    sm = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    async with sm() as s:
        yield s
        await s.rollback()


@pytest_asyncio.fixture
async def db_inited(_engine, _clean_tables):
    os.environ["GATEWAY_DB_URL"] = TEST_DB_URL
    db_session.init(TEST_DB_URL)
    yield
    os.environ.pop("GATEWAY_DB_URL", None)
    # Explicit dispose at fixture teardown so engines don't accumulate
    # over the test session.  init() also schedules a fire-and-forget
    # dispose if it gets called again, but doing it here as well keeps
    # the cleanup deterministic.
    await db_session.close_default()


@pytest.fixture
def mock_upstream():
    with respx.mock(assert_all_called=False) as m:
        yield m
