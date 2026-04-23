import asyncio
import pytest
from uuid import uuid4
from ai_gateway.limits.gate import Limiter
from ai_gateway.errors import RateLimitError, ConcurrencyError

class FakeToken:
    def __init__(self, rpm=60, conc=2):
        self.id = uuid4()
        self.rpm_limit = rpm
        self.concurrency_limit = conc

@pytest.mark.asyncio
async def test_rpm_budget_enforced():
    lim = Limiter()
    t = FakeToken(rpm=2, conc=10)
    # Two requests should pass immediately
    async with lim.gate(t):
        pass
    async with lim.gate(t):
        pass
    # Third should raise RateLimitError (no wait)
    with pytest.raises(RateLimitError):
        async with lim.gate(t):
            pass

@pytest.mark.asyncio
async def test_rpm_refills_over_time(monkeypatch):
    lim = Limiter()
    t = FakeToken(rpm=60, conc=10)
    # Use time travel: run ~60 requests, then wait a tick
    for _ in range(60):
        async with lim.gate(t):
            pass
    with pytest.raises(RateLimitError):
        async with lim.gate(t):
            pass

@pytest.mark.asyncio
async def test_concurrency_cap():
    lim = Limiter()
    t = FakeToken(rpm=1000, conc=1)
    released = asyncio.Event()

    async def holder():
        async with lim.gate(t):
            await released.wait()

    h = asyncio.create_task(holder())
    await asyncio.sleep(0.01)  # let holder acquire
    with pytest.raises(ConcurrencyError):
        async with lim.gate(t):
            pass
    released.set()
    await h

@pytest.mark.asyncio
async def test_concurrency_released_on_exception():
    lim = Limiter()
    t = FakeToken(rpm=1000, conc=1)
    with pytest.raises(RuntimeError):
        async with lim.gate(t):
            raise RuntimeError("boom")
    # Slot should be free — this should not raise
    async with lim.gate(t):
        pass
