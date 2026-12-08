"""Export and quality report: the part that turns rows into a deliverable."""

from __future__ import annotations

import csv
import json

from skcollect import export
from skcollect.store import Store


def make_item(uid: str, name: str | None, faces: int | None, licence: str | None) -> dict:
    return {
        "uid": uid,
        "name": name,
        "viewerUrl": f"https://sketchfab.com/3d-models/x-{uid}",
        "faceCount": faces,
        "publishedAt": "2021-05-05T00:00:00",
        "license": {"label": licence} if licence else None,
        "user": {"username": "someone"},
        "thumbnails": {"images": [{"width": 1024, "url": f"https://media/{uid}.jpg"}]}
        if name
        else {"images": []},
    }


def seed(tmp_path) -> Store:
    store = Store(tmp_path / "t.db")
    run = store.start_run("export test")
    store.upsert_item(make_item("a1", "Chair 椅子", 1200, "CC Attribution"), run)
    store.upsert_item(make_item("b2", "Table", 3400, "CC Attribution"), run)
    store.upsert_item(make_item("c3", None, None, None), run)
    return store


def test_fetch_items_returns_plain_dicts(tmp_path):
    store = seed(tmp_path)
    rows = export.fetch_items(store)
    assert len(rows) == 3
    assert set(rows[0]) == set(export.COLUMNS)
    assert export.fetch_items(store, limit=1)[0]["uid"] == "a1"
    store.close()


def test_csv_has_bom_header_and_every_row(tmp_path):
    store = seed(tmp_path)
    out = tmp_path / "out" / "items.csv"
    n = export.write_csv(export.fetch_items(store), out)
    store.close()

    assert n == 3
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "Excel on Windows needs the BOM"

    with out.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 3
    assert rows[0]["name"] == "Chair 椅子"  # 非 ASCII 完整保留
    assert rows[0]["face_count"] == "1200"
    assert list(rows[0]) == list(export.COLUMNS)


def test_jsonl_roundtrip(tmp_path):
    store = seed(tmp_path)
    out = tmp_path / "items.jsonl"
    assert export.write_jsonl(export.fetch_items(store), out) == 3
    store.close()

    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    first = json.loads(lines[0])
    assert first["uid"] == "a1"
    assert first["license_label"] == "CC Attribution"


def test_quality_counts_missing_fields(tmp_path):
    store = seed(tmp_path)
    q = export.quality(store)
    assert q["total"] == 3
    assert q["missing"]["name"] == 1
    assert q["missing"]["license_label"] == 1
    assert q["missing"]["face_count"] == 1
    assert q["faces"]["min"] == 1200
    assert q["faces"]["max"] == 3400
    assert q["authors"] == 1
    store.close()


def test_report_renders_and_warns_about_poor_coverage(tmp_path):
    store = seed(tmp_path)
    text = export.render_check(store)
    store.close()

    assert "# Data check" in text
    assert "items: **3**" in text
    assert "| `name` | 2 | 1 | 66.7% |" in text
    # 1/3 missing is above the 20% threshold, so it must be called out
    assert "## Warnings" in text
    assert "`license_label`" in text


def test_report_on_empty_database_is_explicit(tmp_path):
    store = Store(tmp_path / "empty.db")
    text = export.render_check(store)
    store.close()
    assert "nothing collected yet" in text
