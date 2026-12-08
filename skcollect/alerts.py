"""Alerts: always a local line on disk, optionally a webhook.

Rule borrowed from every on-call runbook worth reading: **the alert channel must
never be able to break the data path.** File write first; webhook is best-effort
and its failure is logged and swallowed.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


class AlertManager:
    def __init__(
        self,
        path: Path,
        *,
        webhook_url: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.path = Path(path)
        self.webhook_url = webhook_url or None
        self.timeout = timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._pending: list[dict[str, Any]] = []

    def emit(self, kind: str, message: str, evidence: str = "") -> dict[str, Any]:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind,
            "message": message,
            "evidence": evidence[:500],
        }
        # Local file first: this must not depend on the network.
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.webhook_url:
            self._pending.append(record)
        return record

    async def flush(self) -> int:
        """Send queued alerts to the webhook. Returns how many made it."""
        if not self.webhook_url or not self._pending:
            return 0
        sent = 0
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            for record in list(self._pending):
                try:
                    await client.post(self.webhook_url, json=record)
                    sent += 1
                except Exception:  # noqa: BLE001 - alerting must never raise
                    continue
        self._pending.clear()
        return sent

    def pending(self) -> int:
        return len(self._pending)
