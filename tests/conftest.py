import os
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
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
async def session(_engine) -> AsyncSession:
    sm = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    async with sm() as s:
        yield s
        await s.rollback()

@pytest_asyncio.fixture(autouse=True)
async def _clean_tables(_engine):
    yield
    async with _engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())

@pytest_asyncio.fixture
async def db_inited(_engine):
    os.environ["GATEWAY_DB_URL"] = TEST_DB_URL
    db_session.init(TEST_DB_URL)
    yield
    os.environ.pop("GATEWAY_DB_URL", None)

import respx
import pytest

@pytest.fixture
def mock_upstream():
    with respx.mock(assert_all_called=False) as m:
        yield m
