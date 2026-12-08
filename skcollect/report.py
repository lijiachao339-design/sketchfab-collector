"""Reconciliation report: the thing you show when someone asks "did it work?"."""

from __future__ import annotations

from .http import ApiClient
from .store import Store


def render(store: Store, client: ApiClient | None = None) -> str:
    counts = store.counts()
    totals = store.totals()
    p50, p95 = client.latency_percentiles() if client else (0.0, 0.0)
    lines = [
        "# Collection report",
        "",
        f"- runs: **{totals.get('runs', 0)}**  "
        f"(first {totals.get('first_run') or '-'} -> last {totals.get('last_run') or '-'})",
        f"- items in DB: **{counts['items']}** (new in last run: {counts['items_new_last_run']})",
        f"- targets: done **{counts['targets_done']}** / pending **{counts['targets_pending']}**",
        f"- thumbnails: ok **{counts['attachments_ok']}** / "
        f"pending **{counts['attachments_pending']}** / failed **{counts['attachments_failed']}**",
        f"- error events: **{counts['events_error']}**",
    ]
    if client:
        lines.append(
            f"- latency: p50 **{p50:.0f} ms**, p95 **{p95:.0f} ms** ({len(client.stats)} calls)"
        )

    reasons = list(store.failure_reasons())
    if reasons:
        lines += ["", "## Top failure reasons", ""]
        lines += [f"- `{r['kind']}` × {r['n']}" for r in reasons]

    unfinished = store.unfinished_runs()
    if unfinished:
        lines += [
            "",
            "## Runs left in 'running' state (resume with `python -m skcollect resume`)",
            "",
        ]
        lines += [
            f"- run #{r['id']} started {r['started_at']} note={r['note']!r}" for r in unfinished
        ]

    return "\n".join(lines) + "\n"


def render_summary(payload: dict) -> str:
    """One run, in the order you would actually ask the questions."""
    lines = [
        f"## Last run #{payload.get('run_id')} ({payload.get('mode')})",
        "",
        f"- status: **{payload.get('stop_reason') or 'ok'}**  exit={payload.get('exit_code')}  "
        f"duration **{payload.get('duration_seconds')}s**",
        f"- targets: {payload.get('targets_started')} started / "
        f"{payload.get('targets_completed')} completed / "
        f"{payload.get('targets_skipped_done')} already finished",
        f"- resumed from saved cursor: **{payload.get('resumed_targets_skipped')}** target(s)",
        f"- this run: pages **{payload.get('pages_this_run')}**, "
        f"items **{payload.get('items_this_run')}**, new **{payload.get('new_items')}**, "
        f"duplicates **{payload.get('duplicates')}**",
        f"- calls {payload.get('calls')}  p50 {payload.get('latency_p50_ms')} ms  "
        f"p95 {payload.get('latency_p95_ms')} ms",
        f"- risk events **{payload.get('risk_events')}** / error events "
        f"**{payload.get('error_events')}**",
    ]
    return "\n".join(lines) + "\n"
