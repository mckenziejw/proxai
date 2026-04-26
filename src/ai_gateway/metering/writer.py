import asyncio
import logging
from dataclasses import asdict, dataclass
from uuid import UUID
from sqlalchemy import text
from ai_gateway.db import UsageEvent
from ai_gateway.db import session as db_session
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.metrics import METERING_WRITE_FAILURES

log = logging.getLogger(__name__)

_pending: set[asyncio.Task] = set()
_default_statement_timeout_ms: int = 2000

def configure_default_statement_timeout(ms: int) -> None:
    """Set the default statement_timeout used by schedule_usage / write_usage.

    Call once at app startup with the value from
    Settings.metering_statement_timeout_ms.  Tests may also call this to
    override.
    """
    global _default_statement_timeout_ms
    _default_statement_timeout_ms = int(ms)

def schedule_usage(p: "UsageRowPayload", *, statement_timeout_ms: int | None = None) -> None:
    """Fire-and-forget schedule of write_usage. Failures are logged inside write_usage."""
    ms = statement_timeout_ms if statement_timeout_ms is not None else _default_statement_timeout_ms
    task = asyncio.create_task(write_usage(p, statement_timeout_ms=ms))
    _pending.add(task)
    task.add_done_callback(_pending.discard)

async def wait_pending() -> None:
    """Wait for all scheduled write_usage tasks. For shutdown and tests."""
    if _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)

@dataclass
class UsageRowPayload:
    token_id: UUID | None
    subject: str | None
    session_id: str | None
    provider: str
    model_canonical: str
    upstream_url: str | None
    status: int
    stream: bool
    usage: UsageSnapshot
    latency_ms: int
    error_code: str | None

async def write_usage(p: UsageRowPayload, *, statement_timeout_ms: int | None = None) -> None:
    if statement_timeout_ms is None:
        statement_timeout_ms = _default_statement_timeout_ms
    try:
        async with db_session.session() as s:
            await s.execute(text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"))
            s.add(UsageEvent(
                token_id=p.token_id, subject=p.subject, session_id=p.session_id,
                provider=p.provider, model_canonical=p.model_canonical,
                upstream_url=p.upstream_url, status=p.status, stream=p.stream,
                input_tokens=p.usage.input_tokens, output_tokens=p.usage.output_tokens,
                cache_read_tokens=p.usage.cache_read_tokens,
                cache_write_tokens=p.usage.cache_write_tokens,
                latency_ms=p.latency_ms, error_code=p.error_code,
            ))
            await s.commit()
    except Exception as e:
        METERING_WRITE_FAILURES.inc()
        log.error("metering write failed", extra={"payload": _safe_payload(p), "error": str(e)})

def _safe_payload(p: UsageRowPayload) -> dict:
    d = asdict(p)
    if d["token_id"] is not None:
        d["token_id"] = str(d["token_id"])
    return d
