"""Capture redaction and run summary — the two things that make a run auditable."""

from __future__ import annotations

import json

from skcollect.capture import Capture, NetworkRecorder, preview_json, redact_url
from skcollect.config import Settings
from skcollect.summary import RunStats, read_latest, write


# -- redaction -------------------------------------------------------------
def test_token_style_params_are_masked():
    url = "https://api.example/v3/search?q=chair&token=SECRET123&page=2"
    out = redact_url(url)
    assert "SECRET123" not in out
    assert "token=%2A%2A%2A" in out or "token=***" in out
    assert "q=chair" in out and "page=2" in out


def test_all_known_secret_keys_are_masked():
    for key in ("api_key", "sign", "signature", "password", "sessionid", "access_token"):
        out = redact_url(f"https://x.example/p?{key}=TOP_SECRET&cursor=9")
        assert "TOP_SECRET" not in out, key
        assert "cursor=9" in out


def test_url_without_query_is_untouched():
    url = "https://api.example/v3/models/abc"
    assert redact_url(url) == url


def test_fragment_is_dropped():
    assert "#frag" not in redact_url("https://x.example/p?a=1#frag")


# -- preview ---------------------------------------------------------------
def test_preview_of_json_is_short_and_single_line():
    body = json.dumps({"results": [{"uid": "a"}] * 50}).encode()
    out = preview_json(body)
    assert "\n" not in out
    assert len(out) <= 200
    assert "results=50" in out


def test_preview_of_non_json_falls_back_to_text():
    assert preview_json(b"<html>nope</html>").startswith("<html>")


def test_preview_of_empty_body_is_empty():
    assert preview_json(b"") == ""


# -- recorder --------------------------------------------------------------
def test_recorder_writes_one_line_per_record(tmp_path):
    rec = NetworkRecorder(tmp_path / "net" / "run-0001.jsonl")
    rec.record(
        label="search:chair",
        method="GET",
        url="https://api.example/v3/search?token=X&q=a",
        status=200,
        bytes_in=42,
        ttfb_ms=12.5,
        total_ms=30.0,
        attempt=1,
    )
    rec.record(
        label="search:chair",
        method="GET",
        url="https://api.example/v3/search?cursor=2",
        status=503,
        bytes_in=0,
        ttfb_ms=0.0,
        total_ms=100.0,
        attempt=2,
        note="retry",
    )
    assert rec.lines == 2
    rows = rec.read_all()
    assert len(rows) == 2
    assert rows[0]["status"] == 200
    assert rows[1]["note"] == "retry"


def test_capture_never_records_cookies_or_headers(tmp_path):
    rec = NetworkRecorder(tmp_path / "run-0002.jsonl")
    rec.record(
        label="x",
        method="GET",
        url="https://api.example/p?session=COOKIEVALUE",
        status=200,
        bytes_in=1,
        ttfb_ms=1.0,
        total_ms=1.0,
        attempt=1,
    )
    raw = (tmp_path / "run-0002.jsonl").read_text(encoding="utf-8")
    assert "COOKIEVALUE" not in raw
    assert "set-cookie" not in raw.lower()
    assert "authorization" not in raw.lower()


def test_disabled_recorder_writes_nothing(tmp_path):
    rec = NetworkRecorder(tmp_path / "off.jsonl", enabled=False)
    assert (
        rec.record(
            label="x",
            method="GET",
            url="https://e.example",
            status=200,
            bytes_in=0,
            ttfb_ms=0.0,
            total_ms=0.0,
            attempt=1,
        )
        is None
    )
    assert not (tmp_path / "off.jsonl").exists()


def test_capture_payload_shape():
    cap = Capture(
        ts="t",
        label="l",
        method="GET",
        url="u",
        status=200,
        bytes_in=1,
        ttfb_ms=1.0,
        total_ms=2.0,
        attempt=1,
    )
    data = json.loads(cap.to_json())
    assert set(data) == {
        "ts",
        "label",
        "method",
        "url",
        "status",
        "bytes_in",
        "ttfb_ms",
        "total_ms",
        "attempt",
        "note",
    }


# -- summary ---------------------------------------------------------------
class FakeResult:
    def __init__(self, **kw):
        self.pages = 0
        self.pages_this_run = 0
        self.items = 0
        self.items_this_run = 0
        self.new_items = 0
        self.duplicates = 0
        self.errors = 0
        self.done = False
        self.resumed = False
        for k, v in kw.items():
            setattr(self, k, v)


def test_run_stats_aggregate():
    stats = RunStats(run_id=1, mode="collect")
    stats.record(
        FakeResult(pages_this_run=3, items_this_run=72, new_items=70, duplicates=2, done=True)
    )
    stats.record(FakeResult(pages_this_run=2, items_this_run=48, new_items=48, resumed=True))
    stats.record(FakeResult(done=True))
    assert stats.pages_this_run == 5
    assert stats.new_items == 118
    assert stats.duplicates == 2
    assert stats.resumed_targets_skipped == 1
    assert stats.targets_completed == 2
    assert stats.targets_skipped_done == 1


def test_run_stats_risk_sets_stop_reason():
    stats = RunStats(run_id=2, mode="resume")
    stats.count_risk("risk_control:HTTP_403")
    assert stats.risk_events == 1
    assert stats.stop_reason == "risk_control:HTTP_403"


def test_summary_payload_has_the_expected_fields():
    stats = RunStats(run_id=3, mode="collect")
    stats.record(FakeResult(pages_this_run=1, items_this_run=24, new_items=24, done=True))
    payload = stats.payload(
        finished_at="now",
        duration_seconds=1.234,
        calls=1,
        latency_p50_ms=10.04,
        latency_p95_ms=20.06,
        exit_code=0,
    )
    for key in (
        "run_id",
        "mode",
        "started_at",
        "finished_at",
        "duration_seconds",
        "pages_this_run",
        "items_this_run",
        "new_items",
        "duplicates",
        "resumed_targets_skipped",
        "risk_events",
        "stop_reason",
        "calls",
        "latency_p50_ms",
        "latency_p95_ms",
        "exit_code",
    ):
        assert key in payload, key
    assert payload["duration_seconds"] == 1.23
    assert payload["latency_p95_ms"] == 20.1


def test_summary_roundtrip_on_disk(tmp_path):
    settings = Settings(db=tmp_path / "t.db", summary_dir=tmp_path / "runs")
    stats = RunStats(run_id=7, mode="collect")
    stats.record(FakeResult(pages_this_run=2, items_this_run=48, new_items=48, done=True))
    payload = stats.payload(
        finished_at="now",
        duration_seconds=2.0,
        calls=2,
        latency_p50_ms=1.0,
        latency_p95_ms=2.0,
        exit_code=0,
    )
    path = write(settings, payload)
    assert path.exists() and path.name == "run-0007.json"
    latest = read_latest(settings)
    assert latest is not None and latest["run_id"] == 7
    assert latest["items_this_run"] == 48
