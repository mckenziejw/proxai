"""Per-app fire-and-forget usage event writer.

Owned by ``build_app()`` and stored on ``app.state.metering``.  Holds the
pending-task set and the configured statement_timeout for this app, so
two apps in one process can no longer have one's `wait_pending()` block
on the other's tasks, or the configured timeout silently change under a
test that didn't expect it.
"""
import asyncio
import logging
from dataclasses import asdict, dataclass
from uuid import UUID
from sqlalchemy import text
from ai_gateway.db import UsageEvent
from ai_gateway.db.session import DbSession
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.metrics import METERING_WRITE_FAILURES

log = logging.getLogger(__name__)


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


def _truncate(value, limit: int, *, field_name: str) -> str | None:
    """Coerce-to-string then truncate to *limit*.  None passes through.

    Tolerant of non-string input because the handler can hand us a
    fallback `model` that came from the client request body
    (`{"model": 123}` is well-formed JSON; resolver rejects it but we
    still build a metering row in the GatewayError handler).  Calling
    `len()` on an int would TypeError and turn a clean 400 into a 500.
    """
    if value is None:
        return value
    if not isinstance(value, str):
        value = str(value)
    if len(value) <= limit:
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


def _safe_payload(p: UsageRowPayload) -> dict:
    d = asdict(p)
    if d["token_id"] is not None:
        d["token_id"] = str(d["token_id"])
    return d


class MeteringWriter:
    """Per-app pending-task set and statement_timeout for usage_events writes."""

    def __init__(self, db: DbSession, statement_timeout_ms: int = 2000) -> None:
        self._db = db
        self._timeout_ms = int(statement_timeout_ms)
        self._pending: set[asyncio.Task] = set()

    def schedule(
        self, payload: UsageRowPayload, *, statement_timeout_ms: int | None = None,
    ) -> None:
        """Fire-and-forget schedule of write().  Failures are logged inside write()."""
        ms = statement_timeout_ms if statement_timeout_ms is not None else self._timeout_ms
        task = asyncio.create_task(self.write(payload, statement_timeout_ms=ms))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def wait_pending(self) -> None:
        """Wait for all scheduled write() tasks.  For shutdown and tests."""
        if self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def write(
        self, p: UsageRowPayload, *, statement_timeout_ms: int | None = None,
    ) -> None:
        ms = statement_timeout_ms if statement_timeout_ms is not None else self._timeout_ms
        try:
            async with self._db.session() as s:
                await s.execute(text(f"SET LOCAL statement_timeout = {int(ms)}"))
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


# ---------------------------------------------------------------------------
# Legacy process-singleton API (tests).  The HTTP server uses
# ``app.state.metering`` instead — no module global, no cross-app contamination.
#
# The default writer lazily binds to ``db.session`` (the legacy default
# DbSession) on first use, so tests that already call ``db_session.init(url)``
# don't need a separate setup step.
# ---------------------------------------------------------------------------


class _LegacyDb:
    """Minimal DbSession-shape adapter that defers to the legacy
    ``ai_gateway.db.session`` module-level default."""

    def session(self):  # pragma: no cover — trivial passthrough
        from ai_gateway.db import session as db_session
        return db_session.session()


_default: MeteringWriter | None = None


def _get_default() -> MeteringWriter:
    global _default
    if _default is None:
        _default = MeteringWriter(_LegacyDb())  # type: ignore[arg-type]
    return _default


def configure_default_statement_timeout(ms: int) -> None:
    """Update the default writer's statement timeout (legacy entrypoint)."""
    _get_default()._timeout_ms = int(ms)


def schedule_usage(
    p: UsageRowPayload, *, statement_timeout_ms: int | None = None,
) -> None:
    _get_default().schedule(p, statement_timeout_ms=statement_timeout_ms)


async def wait_pending() -> None:
    await _get_default().wait_pending()


async def write_usage(
    p: UsageRowPayload, *, statement_timeout_ms: int | None = None,
) -> None:
    await _get_default().write(p, statement_timeout_ms=statement_timeout_ms)
