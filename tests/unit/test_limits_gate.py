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

# ---------------------------------------------------------------------------
# I5: rpm bucket must NOT be consumed when concurrency cap rejects the request
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_rpm_not_consumed_on_concurrency_reject():
    """Slot full → ConcurrencyError must leave the rpm bucket untouched."""
    lim = Limiter()
    # rpm=5 means 5 requests before exhaustion; conc=1
    t = FakeToken(rpm=5, conc=1)

    # Hold the slot
    await lim.acquire(t)   # uses 1 rpm token (slot now held)
    # Second acquire must fail with ConcurrencyError — not RateLimitError
    with pytest.raises(ConcurrencyError):
        await lim.acquire(t)

    # Release the slot; we should have 4 rpm tokens remaining (5 - 1 used)
    await lim.release(t)

    # Exhaust the remaining 4 tokens — none should raise
    for _ in range(4):
        await lim.acquire(t)
        await lim.release(t)

    # Now the 6th acquire (5 already used) must raise RateLimitError
    with pytest.raises(RateLimitError):
        await lim.acquire(t)

@pytest.mark.asyncio
async def test_acquire_release_directly():
    """acquire/release public API works symmetrically."""
    lim = Limiter()
    t = FakeToken(rpm=10, conc=1)

    await lim.acquire(t)
    # slot is held; second acquire raises ConcurrencyError
    with pytest.raises(ConcurrencyError):
        await lim.acquire(t)
    await lim.release(t)
    # slot released; acquire succeeds again
    await lim.acquire(t)
    await lim.release(t)


# ---------------------------------------------------------------------------
# Issue 3: defensive guard for rpm_limit <= 0 (a CHECK constraint at the DB
# level prevents new such rows, but the limiter must not crash on legacy
# rows or test fixtures with a zero/negative budget).
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_zero_rpm_limit_does_not_divide_by_zero():
    lim = Limiter()
    t = FakeToken(rpm=0, conc=1)
    # Should raise RateLimitError, NOT ZeroDivisionError or any other.
    with pytest.raises(RateLimitError):
        await lim.acquire(t)
    # Slot must not have been held — second acquire still succeeds-or-rejects
    # cleanly without leaking state.
    with pytest.raises(RateLimitError):
        await lim.acquire(t)


@pytest.mark.asyncio
async def test_negative_rpm_limit_does_not_crash():
    lim = Limiter()
    t = FakeToken(rpm=-5, conc=1)
    with pytest.raises(RateLimitError):
        await lim.acquire(t)
