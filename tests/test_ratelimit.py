from __future__ import annotations

import asyncio
import random

from skcollect.ratelimit import Backoff, TokenBucket


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds


def test_bucket_allows_burst_then_throttles_to_rate():
    clock = FakeClock()
    bucket = TokenBucket(rate=1.0, capacity=1, clock=clock.now, sleep=clock.sleep)

    waited_first = asyncio.run(bucket.acquire())
    assert waited_first == 0.0
    assert clock.slept == []

    waited_second = asyncio.run(bucket.acquire())
    assert waited_second == 1.0
    assert clock.slept == [1.0]


def test_bucket_refills_over_time():
    clock = FakeClock()
    bucket = TokenBucket(rate=2.0, capacity=2, clock=clock.now, sleep=clock.sleep)
    asyncio.run(bucket.acquire())
    asyncio.run(bucket.acquire())
    clock.t += 0.5  # one token accrued at 2/s
    assert asyncio.run(bucket.acquire()) == 0.0


def test_bucket_rejects_bad_params():
    for kwargs in ({"rate": 0}, {"rate": 1, "capacity": 0}):
        try:
            TokenBucket(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_backoff_is_exponential_and_capped():
    b = Backoff(base=1.0, factor=2.0, cap=8.0, jitter=False)
    assert b.schedule(5) == [1.0, 2.0, 4.0, 8.0, 8.0]


def test_backoff_jitter_stays_within_band():
    b = Backoff(base=2.0, factor=2.0, cap=60.0, jitter=True)
    delays = b.schedule(6, rng=random.Random(42))
    for attempt, d in enumerate(delays, start=1):
        raw = min(60.0, 2.0 * 2 ** (attempt - 1))
        assert raw / 2 <= d <= raw
