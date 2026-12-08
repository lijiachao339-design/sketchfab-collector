"""The failure modes that make a collector lie to you."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from skcollect.config import Settings
from skcollect.http import ApiClient, ChallengeError, SilentFailure
from skcollect.waf import looks_like_challenge


class NoSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def settings(tmp_path) -> Settings:
    s = Settings(db=tmp_path / "t.db", state=tmp_path / "state.json", rate=10_000.0)
    return s


def make_client(tmp_path, handler) -> tuple[ApiClient, NoSleep]:
    s = settings(tmp_path)
    transport = httpx.MockTransport(handler)
    hc = httpx.AsyncClient(transport=transport, timeout=5)
    sleeper = NoSleep()
    return ApiClient(s, cookies={}, client=hc, sleep=sleeper), sleeper


def test_challenge_detected_by_header():
    assert looks_like_challenge(202, {"x-amzn-waf-action": "challenge"}, b"")
    assert looks_like_challenge(202, {"X-Amzn-Waf-Action": "Challenge"}, b"")


def test_challenge_detected_by_empty_202():
    assert looks_like_challenge(202, {}, b"")


def test_normal_payload_is_not_a_challenge():
    assert not looks_like_challenge(200, {"content-type": "application/json"}, b'{"results": [1]}')


def test_client_raises_challenge_instead_of_retrying(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, headers={"x-amzn-waf-action": "challenge"}, content=b"")

    client, sleeper = make_client(tmp_path, handler)
    with pytest.raises(ChallengeError):
        asyncio.run(client.get_json("https://api.example/v3/search", label="t"))
    assert sleeper.calls == []  # a challenge is not retryable with the same cookie


def test_html_200_is_a_silent_failure_not_an_empty_page(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>")

    client, _ = make_client(tmp_path, handler)
    with pytest.raises(SilentFailure):
        asyncio.run(client.get_json("https://api.example/v3/search", label="t"))


def test_empty_result_set_is_a_silent_failure(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "next": None})

    client, _ = make_client(tmp_path, handler)
    with pytest.raises(SilentFailure):
        asyncio.run(client.get_json("https://api.example/v3/search", label="t"))


def test_retryable_status_then_success(tmp_path):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"})
        return httpx.Response(200, json={"results": [{"uid": "a"}], "next": None})

    client, sleeper = make_client(tmp_path, handler)
    body = asyncio.run(client.get_json("https://api.example/v3/search", label="t"))
    assert len(body["results"]) == 1
    # ignore token-bucket micro-sleeps, keep only real backoff waits
    assert len([c for c in sleeper.calls if c > 0.05]) == 1


def test_gives_up_after_max_attempts(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client, sleeper = make_client(tmp_path, handler)
    with pytest.raises(RuntimeError):
        asyncio.run(client.get_json("https://api.example/v3/search", label="t"))
    assert len([c for c in sleeper.calls if c > 0.05]) == client.settings.max_attempts - 1


def test_latency_percentiles(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"uid": "a"}], "next": None})

    client, _ = make_client(tmp_path, handler)
    asyncio.run(client.get_json("https://api.example/v3/search"))
    p50, p95 = client.latency_percentiles()
    assert p50 >= 0 and p95 >= p50
