# src/ai_gateway/upstream/client.py
import json
from contextlib import asynccontextmanager
import httpx
from ai_gateway.errors import UpstreamError
from ai_gateway.upstream.request_builder import UpstreamRequest

_client: httpx.AsyncClient | None = None


def _err_body(message: str) -> bytes:
    """Build a synthesized upstream-error body that's valid JSON, since
    `_error_response()` serves UpstreamError.body with `application/json`.
    Real upstream error bodies (4xx/5xx from upstream) flow through
    untouched; only failures we synthesize on connect/timeout/transport
    errors need this envelope.
    """
    return json.dumps({"error": {"type": "UpstreamError", "message": message}}).encode()


def init(connect_timeout_s: float = 5.0, read_timeout_s: float = 300.0) -> None:
    global _client
    _client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=connect_timeout_s, read=read_timeout_s, write=30.0, pool=30.0),
        http2=True,
    )

async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None

def _client_or_raise() -> httpx.AsyncClient:
    if _client is None:
        raise RuntimeError("upstream client not initialized")
    return _client

def _build_kwargs(req: UpstreamRequest) -> dict:
    """Return kwargs for httpx POST: either content= or json= depending on UpstreamRequest."""
    if req.raw_body is not None:
        headers = dict(req.headers)
        # Ensure Content-Type is set for raw passthrough if not already present
        ct_key = next((k for k in headers if k.lower() == "content-type"), None)
        if ct_key is None:
            headers["content-type"] = "application/json"
        return {"headers": headers, "content": req.raw_body}
    return {"headers": req.headers, "json": req.json_body}


# httpx exception mapping notes:
#   TimeoutException is a subclass of TransportError, so it must be caught
#   first.  TransportError covers ConnectError, ReadError, WriteError,
#   CloseError, LocalProtocolError, RemoteProtocolError, and PoolError —
#   all classified as 502 because they indicate the upstream connection
#   itself failed, not a programmer error in the gateway.

async def post(req: UpstreamRequest) -> httpx.Response:
    try:
        return await _client_or_raise().post(req.url, **_build_kwargs(req))
    except httpx.TimeoutException as e:
        raise UpstreamError(
            504, _err_body("upstream timeout"),
            error_code="upstream_unreachable",
        ) from e
    except httpx.TransportError as e:
        raise UpstreamError(
            502, _err_body(f"upstream transport error: {e!s}"),
            error_code="upstream_unreachable",
        ) from e

@asynccontextmanager
async def stream(req: UpstreamRequest):
    c = _client_or_raise()
    try:
        async with c.stream("POST", req.url, **_build_kwargs(req)) as resp:
            yield resp
    except httpx.TimeoutException as e:
        raise UpstreamError(
            504, _err_body("upstream timeout"),
            error_code="upstream_unreachable",
        ) from e
    except httpx.TransportError as e:
        raise UpstreamError(
            502, _err_body(f"upstream transport error: {e!s}"),
            error_code="upstream_unreachable",
        ) from e
