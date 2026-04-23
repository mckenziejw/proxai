from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_engine = None
_sessionmaker = None

def init(db_url: str) -> None:
    global _engine, _sessionmaker
    _engine = create_async_engine(db_url, pool_pre_ping=True, pool_size=10, max_overflow=10)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)

def sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("DB session not initialized; call db.session.init(url) first")
    return _sessionmaker

@asynccontextmanager
async def session():
    async with sessionmaker()() as s:
        yield s
