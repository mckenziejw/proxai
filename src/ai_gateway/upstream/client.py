# src/ai_gateway/upstream/client.py
from contextlib import asynccontextmanager
import httpx
from ai_gateway.errors import UpstreamError
from ai_gateway.upstream.request_builder import UpstreamRequest

_client: httpx.AsyncClient | None = None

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

async def post(req: UpstreamRequest) -> httpx.Response:
    try:
        return await _client_or_raise().post(req.url, headers=req.headers, json=req.json_body)
    except httpx.ConnectError as e:
        raise UpstreamError(502, str(e).encode(), error_code="upstream_unreachable") from e
    except httpx.TimeoutException as e:
        raise UpstreamError(504, b"upstream timeout", error_code="upstream_unreachable") from e

@asynccontextmanager
async def stream(req: UpstreamRequest):
    c = _client_or_raise()
    try:
        async with c.stream("POST", req.url, headers=req.headers, json=req.json_body) as resp:
            yield resp
    except httpx.ConnectError as e:
        raise UpstreamError(502, str(e).encode(), error_code="upstream_unreachable") from e
    except httpx.TimeoutException as e:
        raise UpstreamError(504, b"upstream timeout", error_code="upstream_unreachable") from e
