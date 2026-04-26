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

# Column limits from db/models.py.UsageEvent — keep in sync with the schema.
# Without these caps, an oversize client-supplied X-Lab-Session header or
# fallback model name would fail the INSERT, and the metering writer would
# log + drop the row.  Truncating in __post_init__ means the bad value
# survives in usage_events instead of vanishing.
_MAX_SUBJECT_LEN = 200
_MAX_SESSION_ID_LEN = 200
_MAX_MODEL_CANONICAL_LEN = 100
_MAX_UPSTREAM_URL_LEN = 500
_MAX_ERROR_CODE_LEN = 50


def _truncate(value: str | None, limit: int, *, field_name: str) -> str | None:
    if value is None or len(value) <= limit:
        return value
    log.debug(
        "metering: truncating %s from %d to %d chars",
        field_name, len(value), limit,
    )
    return value[:limit]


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

    def __post_init__(self) -> None:
        # Truncate any string field that maps to a bounded VARCHAR column so
        # the DB INSERT can't fail on oversize input.
        self.subject = _truncate(self.subject, _MAX_SUBJECT_LEN, field_name="subject")
        self.session_id = _truncate(self.session_id, _MAX_SESSION_ID_LEN, field_name="session_id")
        self.model_canonical = _truncate(
            self.model_canonical, _MAX_MODEL_CANONICAL_LEN, field_name="model_canonical",
        ) or ""
        self.upstream_url = _truncate(
            self.upstream_url, _MAX_UPSTREAM_URL_LEN, field_name="upstream_url",
        )
        self.error_code = _truncate(self.error_code, _MAX_ERROR_CODE_LEN, field_name="error_code")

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
