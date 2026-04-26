import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from uuid import UUID
import httpx
from ai_gateway.metering.parsers import UsageParser
from ai_gateway.metering.writer import MeteringWriter, UsageRowPayload, write_usage

log = logging.getLogger(__name__)

async def tee_stream(
    *, upstream_resp, parser: UsageParser,
    token_id: UUID | None, subject: str | None, session_id: str | None,
    provider: str, model_canonical: str, upstream_url: str | None,
    started_monotonic: float, stream: bool,
    upstream_ctx=None,
    on_finish: Callable[[], Awaitable[None]] | None = None,
    metering: MeteringWriter | None = None,
    initial_status: int = 200,
):
    """Async generator that forwards raw bytes from *upstream_resp* to the
    caller while feeding them to *parser* and writing a usage row on exit.

    Parameters
    ----------
    upstream_ctx:
        The ``_AsyncGeneratorContextManager`` returned by
        ``upstream_client.stream(req)``.  When supplied, its ``__aexit__`` is
        called in the ``finally`` block instead of ``upstream_resp.aclose()``,
        which also closes the underlying connection-pool slot.  Pass ``None``
        in unit tests that provide a ``FakeResp`` directly.
    on_finish:
        Optional async callback invoked *after* the connection is closed but
        *before* ``write_usage``.  If it raises, the exception is logged and
        swallowed so that the usage row is still written.
    initial_status:
        The HTTP status the client already saw in the response headers.
        Recorded in the usage row regardless of how the stream ends —
        mid-stream failures get tagged via `error_code` instead of
        rewriting `status`, so analytics can never disagree with what
        the client observed.
    """
    status = initial_status
    error_code: str | None = None
    try:
        async for raw in upstream_resp.aiter_raw():
            parser.feed(raw)
            yield raw
    except (httpx.StreamError, httpx.TransportError):
        # Don't overwrite `status` — the client already received headers
        # with `initial_status` and is now seeing a truncated body.  The
        # error_code captures the truncation; a separate analytics field
        # could surface it in the future without re-purposing `status`.
        error_code = "upstream_stream_error"
        raise
    except asyncio.CancelledError:
        error_code = "client_disconnect"
        raise
    except GeneratorExit:
        # Starlette may close the generator on client disconnect; label the usage row.
        error_code = error_code or "client_disconnect"
        raise
    finally:
        # Each cleanup step is independently best-effort.  If upstream close
        # raises, on_finish (slot release + INFLIGHT.dec) and write_usage
        # MUST still run — otherwise a flaky upstream teardown silently leaks
        # concurrency slots for the lifetime of the process.
        try:
            if upstream_ctx is not None:
                await upstream_ctx.__aexit__(None, None, None)
            else:
                await upstream_resp.aclose()
        except Exception:
            log.exception("tee_stream upstream close raised; ignoring")

        if on_finish is not None:
            try:
                await on_finish()
            except Exception:
                log.exception("tee_stream on_finish raised; ignoring")

        # End-of-stream flush: resolves any pending CR or trailing
        # event the chunk loop didn't get a `\n\n` boundary for.
        parser.flush()

        # The write swallows its own DB errors and never raises.
        # Use the per-app writer when supplied (server path); otherwise
        # fall back to the legacy module-level shim for unit tests that
        # don't construct a MeteringWriter.
        payload = UsageRowPayload(
            token_id=token_id, subject=subject, session_id=session_id,
            provider=provider, model_canonical=model_canonical,
            upstream_url=upstream_url, status=status, stream=stream,
            usage=parser.snapshot(),
            latency_ms=int((time.monotonic() - started_monotonic) * 1000),
            error_code=error_code,
        )
        if metering is not None:
            await metering.write(payload)
        else:
            await write_usage(payload)
