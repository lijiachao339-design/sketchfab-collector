"""Per-run summary — the file you open at 9am to find out what happened at 3am.

Kept deliberately flat and countable: every field is either a number or a short
string, so it can be diffed between runs and pasted into a status message.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(slots=True)
class RunStats:
    run_id: int
    mode: str
    started_at: str = field(default_factory=now_iso)

    targets_started: int = 0
    targets_completed: int = 0
    targets_skipped_done: int = 0
    resumed_targets_skipped: int = 0

    pages_this_run: int = 0
    items_this_run: int = 0
    new_items: int = 0
    duplicates: int = 0

    risk_events: int = 0
    error_events: int = 0
    stop_reason: str | None = None
    notes: str = ""

    def record(self, res) -> None:  # res: pipeline.TargetResult
        self.targets_started += 1
        if res.resumed:
            self.resumed_targets_skipped += 1
        if res.pages_this_run == 0 and res.done:
            self.targets_skipped_done += 1
        if res.done:
            self.targets_completed += 1
        self.pages_this_run += res.pages_this_run
        self.items_this_run += res.items_this_run
        self.new_items += res.new_items
        self.duplicates += res.duplicates
        self.error_events += res.errors

    def count_risk(self, reason: str) -> None:
        self.risk_events += 1
        self.stop_reason = reason

    def payload(
        self,
        *,
        finished_at: str,
        duration_seconds: float,
        calls: int,
        latency_p50_ms: float,
        latency_p95_ms: float,
        exit_code: int,
    ) -> dict:
        data = asdict(self)
        data.update(
            finished_at=finished_at,
            duration_seconds=round(duration_seconds, 2),
            calls=calls,
            latency_p50_ms=round(latency_p50_ms, 1),
            latency_p95_ms=round(latency_p95_ms, 1),
            exit_code=exit_code,
        )
        return data


def summary_path(settings: Settings, run_id: int) -> Path:
    return settings.summary_dir / f"run-{run_id:04d}.json"


def write(settings: Settings, payload: dict) -> Path:
    out = summary_path(settings, int(payload["run_id"]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def read_latest(settings: Settings) -> dict | None:
    if not settings.summary_dir.exists():
        return None
    files = sorted(settings.summary_dir.glob("run-*.json"))
    if not files:
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))
