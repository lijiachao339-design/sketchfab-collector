"""WAF / bot-challenge handling.

Observed on this endpoint (2026-12-08, datacenter egress IP):

    HTTP/2 202
    content-length: 0
    x-amzn-waf-action: challenge
    x-cache: Error from cloudfront

A bare ``httpx`` client therefore "succeeds" with an empty body. ``raise_for_status``
is happy, ``.json()`` explodes later, and a naive collector reports a clean run
while having stored zero rows. That is the bug this module exists to refuse.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CHALLENGE_HEADER = "x-amzn-waf-action"
CHALLENGE_VALUE = "challenge"
HOME = "https://sketchfab.com/"
SEARCH = "https://sketchfab.com/search?q={query}&type=models"


def looks_like_challenge(
    status: int,
    headers: dict[str, str] | Any,
    body: bytes = b"",
) -> bool:
    """True when the edge served a bot challenge instead of content."""
    action = ""
    for key, value in dict(headers).items():
        if key.lower() == CHALLENGE_HEADER:
            action = str(value).lower()
            break
    if action == CHALLENGE_VALUE:
        return True
    # Belt and braces: an empty 202 from CloudFront is never a real payload.
    return status == 202 and not body


def load_cookies(state_path: Path | str) -> dict[str, str]:
    """Read cookies out of a Playwright ``storage_state`` file."""
    path = Path(state_path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {c["name"]: c["value"] for c in data.get("cookies", []) if "name" in c}


def parse_storage_state(state_path: Path | str) -> list[dict[str, Any]]:
    path = Path(state_path)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("cookies", []))


async def bootstrap(
    state_path: Path | str,
    *,
    query: str = "chair",
    headless: bool = True,
    timeout_ms: int = 60_000,
) -> dict[str, str]:
    """Open a real browser, let the challenge run, persist the cookie jar.

    The browser is what actually executes the WAF's JS proof-of-work; once that
    is done the edge hands out ``aws-waf-token`` and plain HTTP clients are let
    through from the same egress IP for a while.
    """
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise RuntimeError(
            "bootstrap needs Playwright, which is an optional dependency:\n"
            "  pip install playwright\n"
            "  python -m playwright install chromium   # if you have no Chrome/Edge\n"
            "Everything else (collect / resume / export / check / report) works "
            "without it."
        ) from exc

    out = Path(state_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        last_err: Exception | None = None
        browser = None
        for launch in (
            {"channel": "chrome"},
            {"channel": "msedge"},
            {},
        ):
            try:
                browser = await p.chromium.launch(
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                    **launch,
                )
                break
            except Exception as exc:  # noqa: BLE001 - try the next installed channel
                last_err = exc
        if browser is None:
            raise RuntimeError(f"no usable browser: {last_err}")

        try:
            ctx = await browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="en-US",
            )
            page = await ctx.new_page()
            await page.goto(HOME, wait_until="domcontentloaded", timeout=timeout_ms)
            await page.wait_for_timeout(2500)
            # A second, "human-like" hop makes the edge more cooperative than
            # hammering the API straight after a cold start.
            await page.goto(
                SEARCH.format(query=query), wait_until="domcontentloaded", timeout=timeout_ms
            )
            await page.wait_for_timeout(2000)
            await ctx.storage_state(path=str(out))
            cookies = await ctx.cookies()
        finally:
            await browser.close()

    jar = {c["name"]: c["value"] for c in cookies}
    if not jar:
        raise RuntimeError("browser produced no cookies; nothing to resume with")
    return jar
