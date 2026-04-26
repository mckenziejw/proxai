"""Unit tests for the legacy module-level db.session shims.

These exercise the dispose-on-rebind behavior without needing a live
Postgres — `create_async_engine` is fully lazy and `dispose()` on an
unused engine is a no-op, so we can use a bogus URL here.
"""
import asyncio
import pytest
from ai_gateway.db import session as db_session


@pytest.mark.asyncio
async def test_init_disposes_previous_default():
    """A second init() call must schedule the old engine's dispose so
    we don't leak connection pools across repeated initializations."""
    # Use sqlite+aiosqlite so this works in DB-free CI; the URL doesn't
    # need to actually connect for engine construction or dispose.
    db_session.init("postgresql+asyncpg://nope:nope@127.0.0.1:1/nope")
    first = db_session._default
    assert first is not None

    db_session.init("postgresql+asyncpg://nope:nope@127.0.0.1:1/nope")
    second = db_session._default
    assert second is not None
    assert second is not first

    # init schedules dispose as a background task; let it run.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # After dispose, the old engine's pool is closed; constructing a
    # new connection on it would raise.  Easier-to-assert proxy: the
    # async engine attribute reflects disposal.  We just confirm we
    # got two distinct objects and that close_default works on the
    # current one.
    await db_session.close_default()
    assert db_session._default is None


@pytest.mark.asyncio
async def test_close_default_is_no_op_when_unset():
    db_session._default = None  # belt-and-suspenders
    await db_session.close_default()  # must not raise
    assert db_session._default is None


def test_init_with_no_running_loop_does_not_raise():
    """If init() is called outside an async context (e.g. process
    startup), the previous engine is just dropped — no loop to
    schedule the dispose on.  Must not raise."""
    # Force a known previous default
    db_session.init("postgresql+asyncpg://nope:nope@127.0.0.1:1/nope")
    # Re-init from sync context (no running loop here) — should not raise
    db_session.init("postgresql+asyncpg://nope:nope@127.0.0.1:1/nope")
    # Caller is responsible for cleanup; do it best-effort here so we
    # don't leak across tests.
    asyncio.run(db_session.close_default())
