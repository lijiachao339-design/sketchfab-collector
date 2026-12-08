"""Risk classification: stop-and-alert, never bypass."""

from __future__ import annotations

from skcollect.risk import (
    RiskControlDetected,
    RiskSignal,
    classify_status,
    detect,
    find_block_keyword,
    parse_retry_after,
)


def test_403_is_an_immediate_stop():
    signal = detect(403, {"content-type": "text/html"}, b"")
    assert signal is not None
    assert signal.kind == "HTTP_403"


def test_429_carries_retry_after():
    signal = detect(429, {"retry-after": "12"}, b"")
    assert signal is not None
    assert signal.kind == "HTTP_429"
    assert signal.retry_after == 12.0


def test_429_without_retry_after_has_none():
    signal = detect(429, {}, b"")
    assert signal is not None and signal.retry_after is None


def test_block_page_with_status_200_is_caught():
    """The nastiest case: every status-code rule says "fine"."""
    body = b"<html><body>Access Denied. Your request has been blocked.</body></html>"
    signal = detect(200, {"content-type": "text/html; charset=utf-8"}, body)
    assert signal is not None
    assert signal.kind == "BLOCK_PAGE_TEXT"
    assert "access denied" in signal.detail


def test_chinese_block_text_is_caught():
    body = "<html>访问过于频繁，请稍后再试</html>".encode()
    signal = detect(200, {"content-type": "text/html"}, body)
    assert signal is not None and signal.kind == "BLOCK_PAGE_TEXT"


def test_normal_json_is_not_risk():
    body = b'{"results": [{"uid": "a"}], "next": null}'
    assert detect(200, {"content-type": "application/json"}, body) is None


def test_json_body_is_not_scanned_for_html_keywords():
    # a model literally named "captcha" must not stop the run
    body = b'{"results": [{"name": "captcha demo"}]}'
    assert detect(200, {"content-type": "application/json"}, body) is None


def test_5xx_is_not_risk_it_is_retryable():
    assert detect(503, {}, b"") is None
    assert classify_status(503) is None


def test_retry_after_parsing_tolerates_garbage():
    assert parse_retry_after({"retry-after": "soon"}) is None
    assert parse_retry_after({"retry-after": "-5"}) == 0.0
    assert parse_retry_after({}) is None


def test_keyword_lookup_is_case_insensitive():
    assert find_block_keyword("Too Many Requests") == "too many requests"
    assert find_block_keyword("all good") is None


def test_exception_carries_the_signal():
    exc = RiskControlDetected(RiskSignal(kind="HTTP_403", detail="HTTP 403"))
    assert exc.signal.kind == "HTTP_403"
    assert "HTTP_403" in str(exc)
