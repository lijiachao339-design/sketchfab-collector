"""Delivery layer: turn the database into something you can hand to a human.

Two commands live here:

* ``export`` — a CSV/JSONL of the items, openable in Excel/pandas.
* ``check``  — a one-page quality report: how many rows, what is missing, what
  the licence/mesh-size distribution looks like. The point is to make "the data
  is clean" a checkable claim rather than a feeling.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .store import Store

COLUMNS = (
    "uid",
    "name",
    "author",
    "face_count",
    "license_label",
    "published_at",
    "viewer_url",
    "thumbnail_url",
    "first_run_id",
    "updated_at",
)


def fetch_items(store: Store, limit: int = 0) -> list[dict[str, Any]]:
    sql = (
        "SELECT uid, name, author, face_count, license_label, published_at, "
        "viewer_url, thumbnail_url, first_run_id, updated_at FROM items "
        "ORDER BY first_run_id, uid"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    return [dict(r) for r in store.conn.execute(sql)]


def write_csv(rows: Iterable[dict[str, Any]], path: Path) -> int:
    """UTF-8 with BOM: Excel on Windows opens it without mangling non-ASCII."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(COLUMNS), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            n += 1
    return n


def write_jsonl(rows: Iterable[dict[str, Any]], path: Path) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def _scalar(store: Store, sql: str, *args: Any) -> Any:
    row = store.conn.execute(sql, args).fetchone()
    return row[0] if row else None


def quality(store: Store) -> dict[str, Any]:
    """Everything the report needs, as plain numbers."""
    total = _scalar(store, "SELECT COUNT(*) FROM items") or 0
    missing = {
        col: _scalar(store, f"SELECT COUNT(*) FROM items WHERE {col} IS NULL OR {col} = ''")
        for col in (
            "name",
            "author",
            "face_count",
            "license_label",
            "published_at",
            "thumbnail_url",
        )
    }
    faces = {
        "min": _scalar(store, "SELECT MIN(face_count) FROM items WHERE face_count > 0"),
        "avg": _scalar(store, "SELECT AVG(face_count) FROM items WHERE face_count > 0"),
        "max": _scalar(store, "SELECT MAX(face_count) FROM items WHERE face_count > 0"),
    }
    licences = [
        (r[0] or "<missing>", r[1])
        for r in store.conn.execute(
            "SELECT license_label, COUNT(*) n FROM items "
            "GROUP BY license_label ORDER BY n DESC LIMIT 5"
        )
    ]
    dates = {
        "earliest": _scalar(store, "SELECT MIN(published_at) FROM items"),
        "latest": _scalar(store, "SELECT MAX(published_at) FROM items"),
    }
    authors = _scalar(store, "SELECT COUNT(DISTINCT author) FROM items") or 0
    thumbs = {
        r[0]: r[1]
        for r in store.conn.execute("SELECT status, COUNT(*) FROM attachments GROUP BY status")
    }
    return {
        "total": total,
        "missing": missing,
        "faces": faces,
        "licences": licences,
        "dates": dates,
        "authors": authors,
        "thumbs": thumbs,
    }


def render_check(store: Store) -> str:
    q = quality(store)
    total = q["total"]
    if total == 0:
        return "# Data check\n\n- items: **0** — nothing collected yet.\n"

    miss = q["missing"]
    present = {k: total - v for k, v in miss.items()}
    coverage = {k: (present[k] / total * 100) for k in present}

    faces = q["faces"]
    lines = [
        "# Data check",
        "",
        f"- items: **{total}**",
        f"- distinct authors: **{q['authors']}**",
        f"- published between **{q['dates']['earliest'] or '-'}** "
        f"and **{q['dates']['latest'] or '-'}**",
        "",
        "## Field coverage",
        "",
        "| field | present | missing | coverage |",
        "| --- | --- | --- | --- |",
    ]
    for col in miss:
        lines.append(f"| `{col}` | {present[col]} | {miss[col]} | {coverage[col]:.1f}% |")

    lines += [
        "",
        "## Mesh size (face_count > 0)",
        "",
        f"- min **{faces['min']}** / avg **{faces['avg']:.0f}** / max **{faces['max']}**"
        if faces["min"] is not None
        else "- no face_count values",
        "",
        "## Licences (top 5)",
        "",
    ]
    if q["licences"]:
        lines += [f"- {name}: **{n}**" for name, n in q["licences"]]
    else:
        lines.append("- (none)")

    if q["thumbs"]:
        lines += ["", "## Thumbnails", ""]
        lines += [f"- {status}: **{n}**" for status, n in sorted(q["thumbs"].items())]

    warnings = []
    for col, n in miss.items():
        if n and n / total > 0.2:
            warnings.append(f"`{col}` 缺失 {n} 条（{n / total * 100:.0f}%），超过 20%")
    if q["total"] and not q["licences"]:
        warnings.append("没有任何许可证信息——这份数据可能不适合作为训练数据")
    if warnings:
        lines += ["", "## Warnings", ""]
        lines += [f"- {w}" for w in warnings]

    return "\n".join(lines) + "\n"
