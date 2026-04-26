import pytest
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
    def flush(self): pass  # no-op for tests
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
        provider="anthropic", model_canonical="m", upstream_url="u",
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
    """Mid-stream upstream failure must keep the client-visible status
    (initial_status, e.g. 200) in the usage row and only record the
    truncation via error_code.  Rewriting status to 502 here would make
    usage_events disagree with what the client actually saw."""
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"hi"], raise_at=1)
    # Insert a real chunk then raise on the next iteration
    resp.chunks = [b"hi", b"x"]
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", upstream_url="u",
        started_monotonic=0.0, stream=True,
        initial_status=200,
    )
    collected = []
    with pytest.raises(Exception):
        async for c in gen:
            collected.append(c)
    assert writes[0].error_code == "upstream_stream_error"
    # Client received 200 in headers; usage row preserves that.  The
    # mid-stream failure is captured exclusively via error_code.
    assert writes[0].status == 200

@pytest.mark.asyncio
async def test_client_disconnect_recorded(monkeypatch):
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"a", b"b", b"c"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", upstream_url="u",
        started_monotonic=0.0, stream=True,
    )
    it = gen.__aiter__()
    await it.__anext__()
    # Simulate Starlette cancelling the generator
    await gen.aclose()
    # write still happened
    assert writes and writes[0].error_code == "client_disconnect"


# ---------------------------------------------------------------------------
# Issue 2: cleanup ordering — on_finish + write_usage must still run if
# upstream context teardown raises.
# ---------------------------------------------------------------------------

class FakeFlakyCtx:
    """Mimics the asynccontextmanager from upstream_client.stream() but raises
    on __aexit__ to simulate a teardown failure (broken connection on close,
    transport bug, etc)."""
    def __init__(self):
        self.aexit_called = False
    async def __aexit__(self, *a):
        self.aexit_called = True
        raise RuntimeError("simulated upstream teardown failure")


@pytest.mark.asyncio
async def test_on_finish_runs_when_upstream_close_raises(monkeypatch):
    """If upstream_ctx.__aexit__ raises, on_finish and write_usage must
    still execute — otherwise the slot leaks for the process lifetime."""
    writes = []
    async def fake_write(p, **kw):
        writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    on_finish_called = []
    async def on_finish():
        on_finish_called.append(True)

    ctx = FakeFlakyCtx()
    resp = FakeResp([b"hi", b"there"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        upstream_ctx=ctx,
        token_id=None, subject="s", session_id=None,
        provider="anthropic", model_canonical="m", upstream_url="u",
        started_monotonic=0.0, stream=True,
        on_finish=on_finish,
    )
    out = b"".join([c async for c in gen])
    assert out == b"hithere"
    assert ctx.aexit_called, "ctx __aexit__ should have been attempted"
    assert on_finish_called == [True], "on_finish must run despite upstream close failure"
    assert len(writes) == 1, "write_usage must run despite upstream close failure"
    assert writes[0].status == 200
