"""Async DB session management.

Two surfaces:

- ``DbSession`` — instance-based, owned by a FastAPI app and stored on
  ``app.state.db``.  This is what the HTTP server uses; it isolates DB
  state per app instance so one app's shutdown can't dispose another
  app's engine.

- ``init(url)`` / ``session()`` / ``sessionmaker()`` — legacy module-level
  shims that operate on a process-default ``DbSession``.  These exist for
  single-process consumers (the TUI, the test conftest fixtures) where
  isolation is not a concern.  The HTTP server should NOT call these.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import (
    AsyncSession, async_sessionmaker, create_async_engine,
)

log = logging.getLogger(__name__)


class DbSession:
    """Wraps an async engine + sessionmaker for one app instance."""

    def __init__(self, db_url: str) -> None:
        self._engine = create_async_engine(
            db_url, pool_pre_ping=True, pool_size=10, max_overflow=10,
        )
        self._sm = async_sessionmaker(
            self._engine, expire_on_commit=False, class_=AsyncSession,
        )

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        return self._sm

    @asynccontextmanager
    async def session(self):
        async with self._sm() as s:
            yield s

    async def dispose(self) -> None:
        await self._engine.dispose()


# ---------------------------------------------------------------------------
# Legacy process-singleton API (TUI, tests).  Do not use from the HTTP server.
# ---------------------------------------------------------------------------

_default: DbSession | None = None


def init(db_url: str) -> None:
    """Initialise the process-default DbSession.  Used by the TUI and tests.

    If a previous default exists (the test conftest's ``db_inited``
    fixture rebinds this on every DB-backed test), schedule the old
    engine's ``dispose()`` so its connection pool is released rather
    than leaked.  Disposal is async-only on AsyncEngine; we fire-and-
    forget on the running loop and accept that no-loop callers (process
    startup before any async work) just drop the reference for GC.
    """
    global _default
    old = _default
    _default = DbSession(db_url)
    if old is not None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # No running loop — engine will be GC'd; pool released on
            # finalize.  Acceptable for one-shot startup.
            return
        loop.create_task(_safe_dispose(old))


async def _safe_dispose(db: DbSession) -> None:
    try:
        await db.dispose()
    except Exception:
        log.exception("dispose of previous default DbSession failed; ignoring")


async def close_default() -> None:
    """Dispose and clear the process-default DbSession.

    For test fixtures that want explicit cleanup at teardown rather
    than relying on init's fire-and-forget scheduling.
    """
    global _default
    if _default is not None:
        old = _default
        _default = None
        await old.dispose()


def sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _default is None:
        raise RuntimeError("DB session not initialized; call db.session.init(url) first")
    return _default.sessionmaker


@asynccontextmanager
async def session():
    if _default is None:
        raise RuntimeError("DB session not initialized; call db.session.init(url) first")
    async with _default.session() as s:
        yield s
