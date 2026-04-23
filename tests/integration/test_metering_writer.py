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
        provider="anthropic", model_canonical="m", azure_deployment="https://x",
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
        provider="anthropic", model_canonical="m", azure_deployment=None,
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
        provider="anthropic", model_canonical="m", azure_deployment=None,
        status=200, stream=False, usage=UsageSnapshot(input_tokens=1, output_tokens=1),
        latency_ms=1, error_code=None,
    )
    schedule_usage(payload)
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
