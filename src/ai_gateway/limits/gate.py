import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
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

    @asynccontextmanager
    async def gate(self, token):
        async with self._lock:
            self._take(token)
            self._acquire_slot(token)
        try:
            yield
        finally:
            async with self._lock:
                self._release_slot(token)
