import pytest
from uuid import uuid4
from sqlalchemy import select
from ai_gateway.metering.writer import write_usage, schedule_usage, wait_pending, UsageRowPayload
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.db import UsageEvent

@pytest.mark.asyncio
async def test_writes_happy_path(session, db_inited):
    payload = UsageRowPayload(
        token_id=uuid4(), subject="student:a", session_id=None,
        provider="anthropic", model_canonical="m", upstream_url="https://x",
        status=200, stream=True,
        usage=UsageSnapshot(input_tokens=7, output_tokens=2, cache_read_tokens=0, cache_write_tokens=0),
        latency_ms=42, error_code=None,
    )
    await write_usage(payload)
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].input_tokens == 7

@pytest.mark.asyncio
async def test_logs_on_db_failure(monkeypatch, caplog):
    # Point writer at a bogus DB; it must not raise.
    from ai_gateway.db import session as db_sess
    db_sess.init("postgresql+asyncpg://bad:bad@127.0.0.1:1/nope")
    payload = UsageRowPayload(
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", upstream_url=None,
        status=401, stream=False,
        usage=UsageSnapshot(),
        latency_ms=1, error_code=None,
    )
    # must not raise
    await write_usage(payload)
    assert any("metering write failed" in r.message for r in caplog.records)

@pytest.mark.asyncio
async def test_schedule_and_wait_writes_row(session, db_inited):
    payload = UsageRowPayload(
        token_id=None, subject="s", session_id=None,
        provider="anthropic", model_canonical="m", upstream_url=None,
        status=200, stream=False, usage=UsageSnapshot(input_tokens=1, output_tokens=1),
        latency_ms=1, error_code=None,
    )
    schedule_usage(payload)
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1

# ---------------------------------------------------------------------------
# Issue 5: oversize string fields must be truncated, not silently dropped.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_oversize_session_id_is_truncated_not_dropped(session, db_inited):
    """A 500-char X-Lab-Session would fail the INSERT against
    session_id VARCHAR(200) and disappear from usage_events.  Truncate
    in UsageRowPayload.__post_init__ instead."""
    payload = UsageRowPayload(
        token_id=None, subject="x", session_id="A" * 500,
        provider="anthropic", model_canonical="m", upstream_url=None,
        status=200, stream=False, usage=UsageSnapshot(),
        latency_ms=1, error_code=None,
    )
    # Truncation happens in __post_init__ before write_usage runs.
    assert payload.session_id is not None
    assert len(payload.session_id) == 200

    await write_usage(payload)
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert len(rows[0].session_id) == 200


@pytest.mark.asyncio
async def test_oversize_model_canonical_is_truncated(session, db_inited):
    payload = UsageRowPayload(
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m" * 200, upstream_url=None,
        status=400, stream=False, usage=UsageSnapshot(),
        latency_ms=1, error_code=None,
    )
    assert len(payload.model_canonical) == 100
    await write_usage(payload)
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert len(rows[0].model_canonical) == 100


@pytest.mark.asyncio
async def test_under_limit_strings_pass_through_unchanged():
    """Truncation only applies above the limit."""
    payload = UsageRowPayload(
        token_id=None, subject="short", session_id="also-short",
        provider="anthropic", model_canonical="m", upstream_url="https://x",
        status=200, stream=False, usage=UsageSnapshot(),
        latency_ms=1, error_code="ok",
    )
    assert payload.subject == "short"
    assert payload.session_id == "also-short"
    assert payload.model_canonical == "m"
    assert payload.error_code == "ok"


# ---------------------------------------------------------------------------
# Issue 1: non-string fallback values must not crash truncation.  A client
# sending {"model": 123} is well-formed JSON; resolver rejects it but the
# GatewayError handler still builds a metering row from body.get("model").
# ---------------------------------------------------------------------------

def test_non_string_model_canonical_is_coerced_not_crashed():
    payload = UsageRowPayload(
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical=12345,  # type: ignore[arg-type]
        upstream_url=None, status=400, stream=False,
        usage=UsageSnapshot(), latency_ms=1, error_code=None,
    )
    # Coerced to a string in __post_init__; no len() of int here.
    assert payload.model_canonical == "12345"


def test_non_string_session_id_is_coerced():
    payload = UsageRowPayload(
        token_id=None, subject=None,
        session_id=999,  # type: ignore[arg-type]
        provider="anthropic", model_canonical="m", upstream_url=None,
        status=200, stream=False, usage=UsageSnapshot(),
        latency_ms=1, error_code=None,
    )
    assert payload.session_id == "999"


@pytest.mark.asyncio
async def test_configured_default_statement_timeout_is_used():
    """`configure_default_statement_timeout` must update the legacy default
    writer's `_timeout_ms` — wire-through for GATEWAY_METERING_STATEMENT_TIMEOUT_MS."""
    from ai_gateway.metering import writer as w
    default = w._get_default()
    original = default._timeout_ms
    try:
        w.configure_default_statement_timeout(7777)
        assert default._timeout_ms == 7777
    finally:
        w.configure_default_statement_timeout(original)


@pytest.mark.asyncio
async def test_per_app_writer_owns_its_pending_set(session, db_inited):
    """A MeteringWriter instance must hold its own pending-task set, so
    one app's wait_pending() doesn't block on another app's tasks (the
    motivation behind the issue 2 refactor)."""
    from ai_gateway.metering.writer import MeteringWriter
    from ai_gateway.db.session import DbSession

    writer_a = MeteringWriter(DbSession(
        # use the same test DB; we just want to verify the pending sets
        # are independent, not actually run two engines
        "postgresql+asyncpg://gateway:gateway@localhost/gateway_test",
    ))
    writer_b = MeteringWriter(DbSession(
        "postgresql+asyncpg://gateway:gateway@localhost/gateway_test",
    ))
    payload = UsageRowPayload(
        token_id=None, subject="iso", session_id=None,
        provider="anthropic", model_canonical="m", upstream_url=None,
        status=200, stream=False, usage=UsageSnapshot(input_tokens=1, output_tokens=1),
        latency_ms=1, error_code=None,
    )
    writer_a.schedule(payload)
    # writer_b has no pending tasks yet — its set is independent.
    assert len(writer_b._pending) == 0
    assert len(writer_a._pending) == 1
    await writer_a.wait_pending()
    await writer_b.wait_pending()  # no-op
    await writer_a._db.dispose()
    await writer_b._db.dispose()
