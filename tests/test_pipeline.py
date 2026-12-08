"""End-to-end pipeline behaviour against a fake API.

The claim being tested: kill it after page 1, start it again, and you get the
remaining pages exactly once — no gap, no duplicate.
"""

from __future__ import annotations

import asyncio

import httpx

from skcollect.config import Settings
from skcollect.http import ApiClient
from skcollect.pipeline import Pipeline
from skcollect.store import Store


class NoSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def fake_api(pages: int = 3, per_page: int = 2) -> tuple[httpx.MockTransport, dict]:
    seen: dict[str, int] = {"hits": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["hits"] += 1
        params = request.url.params
        cursor = int(params.get("cursor") or 0)
        offset = cursor
        if offset >= pages:
            return httpx.Response(200, json={"results": [], "next": None})

        results = [
            {
                "uid": f"uid-{offset}-{i}",
                "name": f"Model {offset}-{i}",
                "faceCount": 100 + offset,
                "thumbnails": {
                    "images": [{"width": 1024, "url": f"https://media/{offset}-{i}.jpg"}]
                },
                "license": {"label": "CC Attribution"},
                "user": {"username": "u"},
                "publishedAt": "2024-01-01T00:00:00",
            }
            for i in range(per_page)
        ]
        nxt = offset + 1
        body = {
            "results": results,
            "next": f"https://api.example/v3/search?cursor={nxt}" if nxt < pages else None,
        }
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler), seen


def build(tmp_path, transport):
    settings = Settings(
        db=tmp_path / "t.db",
        state=tmp_path / "state.json",
        rate=10_000.0,
        thumb_dir=tmp_path / "thumbs",
        empty_page_limit=3,
    )
    store = Store(settings.db)
    run_id = store.start_run("test")
    client = ApiClient(
        settings,
        store=store,
        run_id=run_id,
        cookies={},
        client=httpx.AsyncClient(transport=transport, timeout=5),
        sleep=NoSleep(),
    )
    return settings, store, client, run_id


def test_pagination_collects_every_page(tmp_path):
    transport, _ = fake_api(pages=3, per_page=2)
    settings, store, client, run_id = build(tmp_path, transport)
    pipe = Pipeline(settings, store, client, run_id=run_id)

    res = asyncio.run(pipe.run_target("chair", max_pages=10))
    assert res.pages == 3
    assert res.items == 6
    assert res.new_items == 6
    assert res.duplicates == 0
    assert res.done is True
    assert store.counts()["items"] == 6
    store.close()


def test_kill_then_resume_has_no_gap_and_no_duplicates(tmp_path):
    transport, _ = fake_api(pages=3, per_page=2)
    settings, store, client, run_id = build(tmp_path, transport)
    pipe = Pipeline(settings, store, client, run_id=run_id)

    first = asyncio.run(pipe.run_target("chair", max_pages=1))
    assert first.done is False
    assert first.items == 2
    row = store.get_target("search:chair")
    assert row["next_cursor"] and row["done"] == 0

    second = asyncio.run(pipe.run_target("chair", max_pages=10))
    assert second.done is True
    # items/pages are cumulative per target; only 4 rows are *new* on the resume
    assert second.items == 6
    assert second.pages == 3
    assert second.new_items == 4
    assert store.counts()["items"] == 6

    third = asyncio.run(pipe.run_target("chair", max_pages=10))
    assert third.done is True
    assert third.pages == 3  # skipped, nothing re-fetched
    assert store.counts()["items"] == 6
    store.close()


def test_duplicate_uids_across_pages_do_not_double_insert(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        cursor = int(request.url.params.get("cursor") or 0)
        if cursor >= 2:
            return httpx.Response(200, json={"results": [], "next": None})
        # the same uid appears on both pages, as a shifting cursor would do
        body = {
            "results": [{"uid": "stable-uid", "name": "same"}],
            "next": f"https://api.example/v3/search?cursor={cursor + 1}" if cursor < 1 else None,
        }
        return httpx.Response(200, json=body)

    settings, store, client, run_id = build(tmp_path, httpx.MockTransport(handler))
    pipe = Pipeline(settings, store, client, run_id=run_id)
    res = asyncio.run(pipe.run_target("chair", max_pages=5))
    assert res.items == 2
    assert res.new_items == 1
    assert res.duplicates == 1
    assert store.counts()["items"] == 1
    store.close()


def test_empty_pages_abort_instead_of_reporting_success(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "next": "https://api.example/next"})

    settings, store, client, run_id = build(tmp_path, httpx.MockTransport(handler))
    pipe = Pipeline(settings, store, client, run_id=run_id)
    res = asyncio.run(pipe.run_target("chair", max_pages=10))
    assert res.aborted == "empty_page_alarm"
    assert res.done is False
    kinds = {r["kind"] for r in store.failure_reasons()}
    assert "abort_empty" in kinds
    store.close()


def test_first_page_with_no_matches_is_a_legitimate_answer(tmp_path):
    """An empty first page with no cursor is 'zero results', not a failure."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "next": None})

    settings, store, client, run_id = build(tmp_path, httpx.MockTransport(handler))
    pipe = Pipeline(settings, store, client, run_id=run_id)
    res = asyncio.run(pipe.run_target("qqqzzz", max_pages=3))
    assert res.done is True
    assert res.aborted is None
    assert res.items == 0
    assert store.get_target("search:qqqzzz")["done"] == 1
    assert store.counts()["events_error"] == 0
    store.close()


# -- risk stop -------------------------------------------------------------
def test_risk_signal_aborts_the_target_and_stops_the_run(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, headers={"content-type": "text/html"}, content=b"Access Denied")

    settings, store, client, run_id = build(tmp_path, httpx.MockTransport(handler))
    pipe = Pipeline(settings, store, client, run_id=run_id)
    res = asyncio.run(pipe.run_target("chair", max_pages=5))

    assert res.aborted == "risk_control:HTTP_403"
    assert res.pages_this_run == 0
    assert pipe.stopped == "risk_control:HTTP_403"
    kinds = {r["kind"] for r in store.failure_reasons()}
    assert "abort_risk" in kinds
    store.close()


def test_resume_flags_and_per_run_page_counters(tmp_path):
    transport, _ = fake_api(pages=3, per_page=2)
    settings, store, client, run_id = build(tmp_path, transport)
    pipe = Pipeline(settings, store, client, run_id=run_id)

    first = asyncio.run(pipe.run_target("chair", max_pages=1))
    assert first.pages_this_run == 1 and first.resumed is False

    second = asyncio.run(pipe.run_target("chair", max_pages=10))
    assert second.resumed is True
    assert second.pages_this_run == 2  # only the pages fetched this run
    assert second.pages == 3  # cumulative still reported
    store.close()
