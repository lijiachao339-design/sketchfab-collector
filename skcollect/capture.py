"""Network capture with redaction.

We record *what the network did* — status, timings, size, a short JSON preview —
and deliberately not how we authenticated. Headers are never written, which means
``Cookie`` / ``Authorization`` cannot leak into a log even if someone edits this
file carelessly later. Query strings are scrubbed of token-ish parameters.

This is the evidence trail that answers "why did this run take 40 minutes and
produce 12,000 rows instead of 12,480".
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE_KEYS = frozenset(
    {
        "token",
        "access_token",
        "api_key",
        "apikey",
        "key",
        "sign",
        "signature",
        "secret",
        "password",
        "passwd",
        "auth",
        "session",
        "sessionid",
        "cookie",
    }
)

PREVIEW_CHARS = 200


def redact_url(url: str) -> str:
    """Mask the value of any token-ish query parameter, keep the rest."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable-url>"
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if not pairs:
        return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    masked = [(k, "***" if k.lower() in SENSITIVE_KEYS else v) for k, v in pairs]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(masked), ""))


def preview_json(body: bytes, limit: int = PREVIEW_CHARS) -> str:
    """Short, single-line, non-exploding preview of a JSON body."""
    if not body:
        return ""
    text = body[:4000].decode("utf-8", "ignore")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text[:limit].replace("\n", " ")
    if isinstance(data, dict):
        keys = ",".join(sorted(data)[:8])
        n = len(data.get("results") or []) if isinstance(data.get("results"), list) else ""
        summary = f"{{keys=[{keys}]{f' results={n}' if n != '' else ''}}}"
        return (summary + " " + text)[:limit]
    return text[:limit]


@dataclass(slots=True)
class Capture:
    ts: str
    label: str
    method: str
    url: str
    status: int | None
    bytes_in: int
    ttfb_ms: float
    total_ms: float
    attempt: int
    note: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


class NetworkRecorder:
    """Append-only JSONL writer, one file per run."""

    def __init__(self, path: Path, *, enabled: bool = True) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self.lines = 0
        if self.enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        label: str,
        method: str,
        url: str,
        status: int | None,
        bytes_in: int,
        ttfb_ms: float,
        total_ms: float,
        attempt: int,
        note: str = "",
    ) -> Capture | None:
        if not self.enabled:
            return None
        cap = Capture(
            ts=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            label=label,
            method=method,
            url=redact_url(url),
            status=status,
            bytes_in=bytes_in,
            ttfb_ms=round(ttfb_ms, 1),
            total_ms=round(total_ms, 1),
            attempt=attempt,
            note=note,
        )
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(cap.to_json() + "\n")
        self.lines += 1
        return cap

    def read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out
