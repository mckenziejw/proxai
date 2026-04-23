import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock
from ai_gateway.metering.tee import tee_stream
from ai_gateway.metering.snapshot import UsageSnapshot

class FakeResp:
    def __init__(self, chunks, *, raise_at=None):
        self.chunks = chunks
        self.raise_at = raise_at
        self.closed = False
    async def aiter_raw(self):
        import httpx
        for i, c in enumerate(self.chunks):
            if self.raise_at == i:
                raise httpx.ReadError("boom")
            yield c
    async def aclose(self):
        self.closed = True

class FakeParser:
    def __init__(self): self.fed = []
    def feed(self, c): self.fed.append(c)
    def snapshot(self): return UsageSnapshot(input_tokens=1, output_tokens=2)

@pytest.mark.asyncio
async def test_forwards_and_parses_then_writes(monkeypatch):
    writes = []
    async def fake_write(p, **kw):
        writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"hello", b" world"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject="s", session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    out = b"".join([c async for c in gen])
    assert out == b"hello world"
    assert resp.closed
    assert len(writes) == 1
    assert writes[0].status == 200
    assert writes[0].usage.input_tokens == 1

@pytest.mark.asyncio
async def test_upstream_stream_error_recorded(monkeypatch):
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"hi"], raise_at=1)
    # Insert a real chunk then raise on the next iteration
    resp.chunks = [b"hi", b"x"]
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    collected = []
    with pytest.raises(Exception):
        async for c in gen:
            collected.append(c)
    assert writes[0].error_code == "upstream_stream_error"
    assert writes[0].status == 502

@pytest.mark.asyncio
async def test_client_disconnect_recorded(monkeypatch):
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"a", b"b", b"c"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    it = gen.__aiter__()
    await it.__anext__()
    # Simulate Starlette cancelling the generator
    await gen.aclose()
    # write still happened
    assert writes and writes[0].error_code == "client_disconnect"
