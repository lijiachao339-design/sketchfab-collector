"""Risk / block detection.

The stance this module encodes: **detect, stop, tell a human — never fight the
wall.** Captcha solving, fingerprint spoofing and retry-until-it-works are out of
scope by design, not by oversight. A collector that keeps hammering a site which
has just said "stop" is a liability, not a feature.

Statuses are not all equal:

===========  ==========================================  =====================
signal       meaning                                     reaction
===========  ==========================================  =====================
403          access denied / blocked                     stop the run now
407          proxy authentication required               stop the run now
429          rate limited                                honour ``Retry-After``,
                                                         retry; if it keeps
                                                         coming back, stop
block text   a 200 page that says "access denied"        stop the run now
===========  ==========================================  =====================
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

# Deliberately conservative: a false stop costs one run, a false continue can
# get an IP or an account banned.
BLOCK_KEYWORDS: tuple[str, ...] = (
    "captcha",
    "verify you are human",
    "unusual traffic",
    "too many requests",
    "access denied",
    "request blocked",
    "人机验证",
    "访问过于频繁",
    "请求过于频繁",
    "访问受限",
)

RISK_STATUS: dict[int, str] = {
    403: "HTTP_403",
    407: "PROXY_AUTH_REQUIRED",
    429: "HTTP_429",
}

# How much of a body we are willing to scan for block text. A 10 MB HTML page
# is not worth decoding further.
SCAN_LIMIT = 20_000


@dataclass(frozen=True, slots=True)
class RiskSignal:
    kind: str
    detail: str
    retry_after: float | None = None

    def __str__(self) -> str:
        return f"{self.kind}: {self.detail}"


class RiskControlDetected(RuntimeError):
    """Raised when the site has clearly told us to stop."""

    def __init__(self, signal: RiskSignal) -> None:
        self.signal = signal
        super().__init__(str(signal))


def classify_status(status: int) -> str | None:
    return RISK_STATUS.get(status)


def find_block_keyword(text: str) -> str | None:
    lowered = (text or "").lower()
    for keyword in BLOCK_KEYWORDS:
        if keyword in lowered:
            return keyword
    return None


def parse_retry_after(headers: Mapping[str, str] | object) -> float | None:
    """``Retry-After`` is either seconds or an HTTP date; we only honour seconds."""
    value = None
    for key, raw in dict(headers).items():  # type: ignore[arg-type]
        if key.lower() == "retry-after":
            value = raw
            break
    if value is None:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def detect(status: int, headers: Mapping[str, str] | object, body: bytes) -> RiskSignal | None:
    """Return a signal when the response means "stop", otherwise None."""
    kind = classify_status(status)
    if kind:
        return RiskSignal(
            kind=kind,
            detail=f"HTTP {status}",
            retry_after=parse_retry_after(headers),
        )

    content_type = ""
    for key, value in dict(headers).items():  # type: ignore[arg-type]
        if key.lower() == "content-type":
            content_type = str(value).lower()
            break

    # A 200 that renders a block page is the worst case: every status-code
    # based rule says "fine".
    if body and ("html" in content_type or content_type == ""):
        keyword = find_block_keyword(body[:SCAN_LIMIT].decode("utf-8", "ignore"))
        if keyword:
            return RiskSignal(kind="BLOCK_PAGE_TEXT", detail=f"keyword={keyword!r}")
    return None
