"""A run that was killed must be visible and closable."""

from __future__ import annotations

from skcollect.store import Store


def test_killed_run_stays_running_until_closed(tmp_path):
    with Store(tmp_path / "t.db") as store:
        run_id = store.start_run("kill test")
        assert [r["id"] for r in store.unfinished_runs()] == [run_id]

        store.finish_run(run_id, "aborted", "no epitaph")
        assert store.unfinished_runs() == []
        assert store.totals()["runs"] == 1


def test_failed_events_are_grouped_for_the_report(tmp_path):
    with Store(tmp_path / "t.db") as store:
        run_id = store.start_run("t")
        for _ in range(3):
            store.event(run_id, "error", "waf_challenge", "search:chair")
        store.event(run_id, "error", "silent_failure", "search:chair")
        reasons = [(r["kind"], r["n"]) for r in store.failure_reasons()]
        assert reasons[0] == ("waf_challenge", 3)
        assert dict(reasons)["silent_failure"] == 1
