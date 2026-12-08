"""Runtime settings, all overridable by environment variable."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

USER_AGENTS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36",
)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


@dataclass(slots=True)
class Settings:
    """Everything that can differ between my laptop and a server."""

    db: Path = field(default_factory=lambda: ROOT / "var" / "collector.db")
    state: Path = field(default_factory=lambda: ROOT / "var" / "storage_state.json")
    thumb_dir: Path = field(default_factory=lambda: ROOT / "var" / "thumbs")

    # Politeness. 1 req/s is the default; the API tolerates more but there is
    # no reason to take it just because we can.
    rate: float = field(default_factory=lambda: _env_float("SKCOLLECT_RATE", 1.0))
    burst: int = field(default_factory=lambda: _env_int("SKCOLLECT_BURST", 1))
    page_size: int = field(default_factory=lambda: _env_int("SKCOLLECT_PAGE_SIZE", 24))

    max_attempts: int = field(default_factory=lambda: _env_int("SKCOLLECT_MAX_ATTEMPTS", 5))
    timeout: float = field(default_factory=lambda: _env_float("SKCOLLECT_TIMEOUT", 30.0))
    proxy: str | None = field(default_factory=lambda: os.environ.get("SKCOLLECT_PROXY") or None)

    # Three consecutive empty pages == the API is lying to us; stop the run.
    empty_page_limit: int = 3

    user_agents: tuple[str, ...] = USER_AGENTS

    def ensure_dirs(self) -> None:
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.thumb_dir.mkdir(parents=True, exist_ok=True)
