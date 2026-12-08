"""SQLite-backed state machine.

The rule this module enforces: **writing the same record twice must not change
the database**. That is what makes a killed run resumable without duplicating
rows, and it is the whole reason the primary key is the model ``uid`` instead
of the URL (the API hands back cursors and query strings that vary between
runs, but the uid never does).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running',
    note        TEXT
);

CREATE TABLE IF NOT EXISTS targets (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    query       TEXT NOT NULL,
    pages_done  INTEGER NOT NULL DEFAULT 0,
    items_seen  INTEGER NOT NULL DEFAULT 0,
    next_cursor TEXT,
    done        INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
    uid           TEXT PRIMARY KEY,
    name          TEXT,
    viewer_url    TEXT,
    thumbnail_url TEXT,
    face_count    INTEGER,
    license_label TEXT,
    published_at  TEXT,
    author        TEXT,
    raw_json      TEXT NOT NULL,
    first_run_id  INTEGER,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    url       TEXT PRIMARY KEY,
    item_uid  TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'pending',
    attempts  INTEGER NOT NULL DEFAULT 0,
    error     TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    run_id INTEGER,
    level  TEXT NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT
);

CREATE INDEX IF NOT EXISTS idx_attachments_status ON attachments(status);
CREATE INDEX IF NOT EXISTS idx_items_first_run ON items(first_run_id);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    """Thin, synchronous wrapper. One writer, WAL on, no ORM."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start_run(self, note: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO runs(started_at, status, note) VALUES (?, 'running', ?)",
            (now(), note),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, note: str = "") -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, status=?, note=? WHERE id=?",
            (now(), status, note, run_id),
        )
        self.conn.commit()

    def event(self, run_id: int | None, level: str, kind: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO events(ts, run_id, level, kind, detail) VALUES (?, ?, ?, ?, ?)",
            (now(), run_id, level, kind, detail),
        )
        self.conn.commit()

    def unfinished_runs(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM runs WHERE status='running' ORDER BY id"))

    # -- targets -----------------------------------------------------------
    def upsert_target(self, target_id: str, kind: str, query: str) -> None:
        self.conn.execute(
            """
            INSERT INTO targets(id, kind, query, updated_at) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET updated_at=excluded.updated_at
            """,
            (target_id, kind, query, now()),
        )
        self.conn.commit()

    def get_target(self, target_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM targets WHERE id=?", (target_id,)).fetchone()

    def save_target_progress(
        self,
        target_id: str,
        *,
        next_cursor: str | None,
        pages_done: int,
        items_seen: int,
        done: bool,
    ) -> None:
        """Persist after every page, so a kill only costs one page of work."""
        self.conn.execute(
            """
            UPDATE targets
               SET next_cursor=?, pages_done=?, items_seen=?, done=?, updated_at=?
             WHERE id=?
            """,
            (next_cursor, pages_done, items_seen, int(done), now(), target_id),
        )
        self.conn.commit()

    def pending_targets(self, done: bool | int = 0) -> list[sqlite3.Row]:
        return list(
            self.conn.execute("SELECT * FROM targets WHERE done=? ORDER BY id", (int(done),))
        )

    # -- items -------------------------------------------------------------
    def upsert_item(self, item: dict[str, Any], run_id: int | None) -> tuple[str, bool]:
        """Return (uid, was_new).

        Idempotent by construction: uid is the primary key and the update branch
        writes the same values for the same input.
        """
        uid = str(item["uid"])
        exists = self.conn.execute("SELECT 1 FROM items WHERE uid=?", (uid,)).fetchone()
        thumbs = (item.get("thumbnails") or {}).get("images") or []
        best = max(
            (t for t in thumbs if isinstance(t, dict)),
            key=lambda t: t.get("width") or 0,
            default=None,
        )
        self.conn.execute(
            """
            INSERT INTO items(
                uid, name, viewer_url, thumbnail_url, face_count, license_label,
                published_at, author, raw_json, first_run_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uid) DO UPDATE SET
                name=excluded.name,
                viewer_url=excluded.viewer_url,
                thumbnail_url=excluded.thumbnail_url,
                face_count=excluded.face_count,
                license_label=excluded.license_label,
                published_at=excluded.published_at,
                author=excluded.author,
                raw_json=excluded.raw_json,
                updated_at=excluded.updated_at
            """,
            (
                uid,
                item.get("name"),
                item.get("viewerUrl"),
                (best or {}).get("url"),
                item.get("faceCount"),
                (item.get("license") or {}).get("label"),
                item.get("publishedAt"),
                (item.get("user") or {}).get("username"),
                json.dumps(item, ensure_ascii=False),
                run_id,
                now(),
            ),
        )
        self.conn.commit()
        return uid, exists is None

    def add_attachment(self, url: str, uid: str) -> bool:
        cur = self.conn.execute(
            """
            INSERT INTO attachments(url, item_uid, status, attempts, updated_at)
            VALUES (?, ?, 'pending', 0, ?)
            ON CONFLICT(url) DO NOTHING
            """,
            (url, uid, now()),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def mark_attachment(self, url: str, status: str, error: str | None = None) -> None:
        self.conn.execute(
            """
            UPDATE attachments
               SET status=?, error=?, attempts=attempts+1, updated_at=?
             WHERE url=?
            """,
            (status, error, now(), url),
        )
        self.conn.commit()

    def pending_attachments(self, limit: int = 100) -> list[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM attachments WHERE status='pending' ORDER BY url LIMIT ?",
                (limit,),
            )
        )

    # -- reporting ---------------------------------------------------------
    def counts(self) -> dict[str, int]:
        def one(sql: str) -> int:
            row = self.conn.execute(sql).fetchone()
            return int(row[0]) if row and row[0] is not None else 0

        return {
            "items": one("SELECT COUNT(*) FROM items"),
            "items_new_last_run": one(
                "SELECT COUNT(*) FROM items WHERE first_run_id=(SELECT MAX(id) FROM runs)"
            ),
            "targets_done": one("SELECT COUNT(*) FROM targets WHERE done=1"),
            "targets_pending": one("SELECT COUNT(*) FROM targets WHERE done=0"),
            "attachments_pending": one("SELECT COUNT(*) FROM attachments WHERE status='pending'"),
            "attachments_ok": one("SELECT COUNT(*) FROM attachments WHERE status='ok'"),
            "attachments_failed": one("SELECT COUNT(*) FROM attachments WHERE status='failed'"),
            "events_error": one("SELECT COUNT(*) FROM events WHERE level='error'"),
        }

    def failure_reasons(self, limit: int = 3) -> Iterable[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT kind, COUNT(*) AS n FROM events
             WHERE level='error'
             GROUP BY kind ORDER BY n DESC LIMIT ?
            """,
            (limit,),
        )

    def totals(self) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS runs, MIN(started_at) AS first_run, "
            "MAX(started_at) AS last_run FROM runs"
        ).fetchone()
        return dict(row) if row else {}
