import asyncio
import time
from uuid import UUID
import httpx
from ai_gateway.metering.parsers import UsageParser
from ai_gateway.metering.writer import UsageRowPayload, write_usage

async def tee_stream(
    *, upstream_resp, parser: UsageParser,
    token_id: UUID | None, subject: str | None, session_id: str | None,
    provider: str, model_canonical: str, azure_deployment: str | None,
    started_monotonic: float, stream: bool,
):
    status = 200
    error_code: str | None = None
    try:
        async for raw in upstream_resp.aiter_raw():
            parser.feed(raw)
            yield raw
    except (httpx.StreamError, httpx.TransportError):
        status = 502
        error_code = "upstream_stream_error"
        raise
    except asyncio.CancelledError:
        error_code = "client_disconnect"
        raise
    except GeneratorExit:
        error_code = error_code or "client_disconnect"
        raise
    finally:
        await upstream_resp.aclose()
        await write_usage(UsageRowPayload(
            token_id=token_id, subject=subject, session_id=session_id,
            provider=provider, model_canonical=model_canonical,
            azure_deployment=azure_deployment, status=status, stream=stream,
            usage=parser.snapshot(),
            latency_ms=int((time.monotonic() - started_monotonic) * 1000),
            error_code=error_code,
        ))
