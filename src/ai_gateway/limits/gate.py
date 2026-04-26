import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID
from ai_gateway.errors import RateLimitError, ConcurrencyError

@dataclass
class _Bucket:
    tokens: float
    last: float

@dataclass
class _Slot:
    inflight: int = 0

class Limiter:
    def __init__(self) -> None:
        self._buckets: dict[UUID, _Bucket] = {}
        self._slots: dict[UUID, _Slot] = {}
        self._lock = asyncio.Lock()

    def _take(self, token) -> None:
        # Defense in depth: the DB CHECK constraint rejects rpm_limit <= 0
        # rows, but a hand-edited or pre-migration row could still slip
        # through.  Without this guard we'd hit ZeroDivisionError below.
        if token.rpm_limit <= 0:
            raise RateLimitError("token has no rpm budget", retry_after=60)
        now = time.monotonic()
        b = self._buckets.get(token.id)
        if b is None:
            b = _Bucket(tokens=float(token.rpm_limit), last=now)
            self._buckets[token.id] = b
        # refill
        elapsed = now - b.last
        b.tokens = min(token.rpm_limit, b.tokens + elapsed * (token.rpm_limit / 60.0))
        b.last = now
        if b.tokens < 1.0:
            # seconds until one token accrues
            need = 1.0 - b.tokens
            retry_after = max(1, int(need * 60.0 / token.rpm_limit) + 1)
            raise RateLimitError("rpm limit exceeded", retry_after=retry_after)
        b.tokens -= 1.0

    def _acquire_slot(self, token) -> None:
        s = self._slots.get(token.id)
        if s is None:
            s = _Slot()
            self._slots[token.id] = s
        if s.inflight >= token.concurrency_limit:
            raise ConcurrencyError("concurrency cap reached")
        s.inflight += 1

    def _release_slot(self, token) -> None:
        s = self._slots.get(token.id)
        if s is not None and s.inflight > 0:
            s.inflight -= 1

    async def acquire(self, token) -> None:
        """Acquire concurrency slot first (no rpm cost), then take rpm token.

        Order matters: if the concurrency slot is full we must not burn an rpm
        token for a request that will never run.  If rpm is exhausted after the
        slot is acquired, release the slot before re-raising RateLimitError.
        """
        async with self._lock:
            self._acquire_slot(token)  # raises ConcurrencyError — no side-effects yet
            try:
                self._take(token)      # raises RateLimitError — slot already held
            except RateLimitError:
                self._release_slot(token)
                raise

    async def release(self, token) -> None:
        """Release the concurrency slot held by acquire()."""
        async with self._lock:
            self._release_slot(token)

    @asynccontextmanager
    async def gate(self, token):
        """Convenience context-manager for the non-streaming path."""
        await self.acquire(token)
        try:
            yield
        finally:
            await self.release(token)
