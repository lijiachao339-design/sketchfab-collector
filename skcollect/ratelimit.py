"""Politeness primitives: a token bucket and a backoff schedule.

Both are deliberately injectable (``clock`` / ``sleep`` / ``rng``) so the tests
can assert on the exact wait sequence instead of sleeping for real.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass


class TokenBucket:
    """Classic token bucket: ``rate`` tokens per second, at most ``capacity`` burst."""

    def __init__(
        self,
        rate: float,
        capacity: int = 1,
        *,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be > 0")
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        self.rate = float(rate)
        self.capacity = float(capacity)
        self._tokens = float(capacity)
        self._clock = clock or _monotonic
        self._sleep = sleep or asyncio.sleep
        self._last = self._clock()

    async def acquire(self, tokens: float = 1.0) -> float:
        """Block until ``tokens`` are available. Returns how long we waited."""
        if tokens > self.capacity:
            raise ValueError("cannot acquire more than capacity")
        waited = 0.0
        while True:
            now = self._clock()
            elapsed = now - self._last
            self._last = now
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            if self._tokens >= tokens:
                self._tokens -= tokens
                return waited
            deficit = tokens - self._tokens
            delay = deficit / self.rate
            waited += delay
            await self._sleep(delay)


def _monotonic() -> float:
    import time

    return time.monotonic()


@dataclass(slots=True)
class Backoff:
    """Exponential backoff with full jitter."""

    base: float = 1.0
    factor: float = 2.0
    cap: float = 30.0
    jitter: bool = True

    def delay(self, attempt: int, *, rng: random.Random | None = None) -> float:
        """``attempt`` is 1-based."""
        if attempt < 1:
            raise ValueError("attempt must be >= 1")
        raw = min(self.cap, self.base * (self.factor ** (attempt - 1)))
        if not self.jitter:
            return raw
        r = rng or random
        return r.uniform(raw / 2, raw)

    def schedule(self, attempts: int, *, rng: random.Random | None = None) -> list[float]:
        return [self.delay(i, rng=rng) for i in range(1, attempts + 1)]
