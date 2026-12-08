"""HTTP layer that refuses to trust a bare 200."""

from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass
from typing import Any

import httpx

from .alerts import AlertManager
from .capture import NetworkRecorder
from .config import Settings
from .ratelimit import Backoff, TokenBucket
from .risk import RiskControlDetected
from .risk import detect as detect_risk
from .store import Store
from .waf import load_cookies, looks_like_challenge


class ChallengeError(RuntimeError):
    """The edge served a bot challenge; retrying with the same cookies is pointless."""


class SilentFailure(RuntimeError):
    """2xx with a body that is not the JSON we asked for.

    This is the dangerous one: nothing in the HTTP semantics says "failed".
    """


class NotFound(RuntimeError):
    pass


@dataclass(slots=True)
class CallStat:
    url: str
    status: int | None
    elapsed_ms: float
    attempt: int


class ApiClient:
    def __init__(
        self,
        settings: Settings,
        *,
        store: Store | None = None,
        run_id: int | None = None,
        cookies: dict[str, str] | None = None,
        client: httpx.AsyncClient | None = None,
        sleep=asyncio.sleep,
        rng: random.Random | None = None,
        recorder: NetworkRecorder | None = None,
        alerts: AlertManager | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.run_id = run_id
        self.rng = rng or random.Random()
        self.sleep = sleep
        self.bucket = TokenBucket(settings.rate, settings.burst, sleep=sleep)
        self.backoff = Backoff(base=1.0, factor=2.0, cap=30.0)
        self.cookies = cookies if cookies is not None else load_cookies(settings.state)
        self.client = client or httpx.AsyncClient(
            timeout=settings.timeout,
            follow_redirects=True,
            proxy=settings.proxy,
            http2=False,
            # Never inherit HTTP_PROXY / system proxies implicitly. An inherited
            # proxy silently routed a loopback demo through Clash and turned a
            # 403 into a 502 — the collector must state its proxy policy.
            trust_env=False,
        )
        self.recorder = recorder
        self.alerts = alerts
        self.stats: list[CallStat] = []
        self._ua_index = 0
        self._sync_cookies()

    # -- plumbing ----------------------------------------------------------
    def _sync_cookies(self) -> None:
        self.client.cookies.clear()
        for name, value in self.cookies.items():
            self.client.cookies.set(name, value, domain=".sketchfab.com")

    def _headers(self, referer: str = "https://sketchfab.com/") -> dict[str, str]:
        ua = self.settings.user_agents[self._ua_index % len(self.settings.user_agents)]
        self._ua_index += 1
        return {
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer,
        }

    def reload_cookies(self) -> dict[str, str]:
        self.cookies = load_cookies(self.settings.state)
        self._sync_cookies()
        return self.cookies

    def _log(self, level: str, kind: str, detail: str) -> None:
        if self.store:
            self.store.event(self.run_id, level, kind, detail)

    def _capture(
        self,
        *,
        label: str,
        url: str,
        resp: httpx.Response | None,
        total_ms: float,
        attempt: int,
        status: int | None,
        note: str = "",
    ) -> None:
        if not self.recorder:
            return
        ttfb_ms = 0.0
        if resp is not None:
            try:
                # httpx only exposes .elapsed once the body has been read/closed;
                # a mocked transport never sets it at all.
                elapsed = resp.elapsed
                ttfb_ms = elapsed.total_seconds() * 1000 if elapsed else 0.0
            except RuntimeError:
                ttfb_ms = 0.0
        bytes_in = len(resp.content) if resp is not None else 0
        self.recorder.record(
            label=label,
            method="GET",
            url=url,
            status=status,
            bytes_in=bytes_in,
            ttfb_ms=ttfb_ms,
            total_ms=total_ms,
            attempt=attempt,
            note=note,
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    # -- the only call anyone should use -----------------------------------
    async def get_json(
        self, url: str, *, label: str = "", acceptable_empty: bool = False
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(1, self.settings.max_attempts + 1):
            await self.bucket.acquire()
            t0 = time.perf_counter()
            status: int | None = None
            resp: httpx.Response | None = None
            try:
                resp = await self.client.get(url, headers=self._headers())
                status = resp.status_code
                elapsed = (time.perf_counter() - t0) * 1000
                self.stats.append(
                    CallStat(url=url, status=status, elapsed_ms=elapsed, attempt=attempt)
                )
                note = f"redirects={len(resp.history)}" if resp.history else ""
                self._capture(
                    label=label or "<unnamed>",
                    url=str(resp.request.url),
                    resp=resp,
                    total_ms=elapsed,
                    attempt=attempt,
                    status=status,
                    note=note,
                )

                if looks_like_challenge(status, resp.headers, resp.content):
                    self._log("error", "waf_challenge", f"{label} status={status}")
                    raise ChallengeError(f"bot challenge on {label or url} (status={status})")

                # Before anything else can call this a success: has the site
                # told us to stop?
                signal = detect_risk(status, resp.headers, resp.content)
                if signal is not None:
                    retryable_429 = (
                        signal.kind == "HTTP_429"
                        and attempt < self.settings.risk_429_attempts
                        and attempt < self.settings.max_attempts
                    )
                    if retryable_429:
                        wait = signal.retry_after or self.backoff.delay(attempt, rng=self.rng)
                        wait = min(wait, self.settings.retry_after_cap)
                        self._log(
                            "warn",
                            "rate_limited",
                            f"{label} status=429 attempt={attempt} wait={wait:.1f}s",
                        )
                        await self.sleep(wait)
                        continue

                    self._log("error", "risk_control", f"{label} {signal}")
                    if self.alerts:
                        self.alerts.emit(
                            "risk_control",
                            f"采集被判定为风控信号，已停止：{label}",
                            evidence=str(signal),
                        )
                    raise RiskControlDetected(signal)

                if status == 404:
                    raise NotFound(url)

                if 500 <= status < 600:
                    self._log(
                        "warn", "retryable_status", f"{label} status={status} attempt={attempt}"
                    )
                    last_error = httpx.HTTPStatusError(
                        f"{status}", request=resp.request, response=resp
                    )
                    if attempt < self.settings.max_attempts:
                        await self.sleep(self.backoff.delay(attempt, rng=self.rng))
                    continue

                resp.raise_for_status()

                try:
                    body = resp.json()
                except (json.JSONDecodeError, ValueError):
                    # 2xx + HTML/empty body: treat as a failure, never as "zero results".
                    self._log(
                        "error", "non_json_2xx", f"{label} status={status} len={len(resp.content)}"
                    )
                    raise SilentFailure(f"2xx without JSON on {label or url}") from None

                if not acceptable_empty and isinstance(body, dict) and body.get("results") == []:
                    self._log("error", "empty_results", f"{label} status={status}")
                    raise SilentFailure(f"empty result set on {label or url}")

                return body

            except (ChallengeError, SilentFailure, NotFound, RiskControlDetected):
                raise
            except (httpx.TransportError, httpx.HTTPStatusError, httpx.TimeoutException) as exc:
                last_error = exc
                self._log(
                    "warn", "transport_error", f"{label} {type(exc).__name__} attempt={attempt}"
                )
                if attempt < self.settings.max_attempts:
                    await self.sleep(self.backoff.delay(attempt, rng=self.rng))

        raise RuntimeError(f"giving up on {label or url}: {last_error}")

    # -- diagnostics -------------------------------------------------------
    def latency_percentiles(self) -> tuple[float, float]:
        lat = sorted(s.elapsed_ms for s in self.stats)
        if not lat:
            return 0.0, 0.0

        def pct(p: float) -> float:
            idx = min(len(lat) - 1, max(0, round(p / 100 * (len(lat) - 1))))
            return lat[idx]

        return pct(50), pct(95)
