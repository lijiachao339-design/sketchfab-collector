"""Command line entry point.

python -m skcollect bootstrap
python -m skcollect collect --queries chair,lamp,car --max-pages 20
python -m skcollect resume
python -m skcollect report
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import traceback
from pathlib import Path

from . import console
from . import export as export_mod
from . import report as report_mod
from . import summary as summary_mod
from .alerts import AlertManager
from .capture import NetworkRecorder
from .config import Settings
from .http import ApiClient
from .pipeline import Pipeline
from .store import Store
from .summary import RunStats, now_iso
from .waf import bootstrap as waf_bootstrap

EXIT_OK = 0
EXIT_ALARM = 2
EXIT_ERROR = 3
EXIT_INTERRUPTED = 130


def _settings(args: argparse.Namespace) -> Settings:
    s = Settings()
    if getattr(args, "rate", None) is not None:
        s.rate = args.rate
    if getattr(args, "proxy", None):
        s.proxy = args.proxy
    if getattr(args, "api_base", None):
        s.api_base = args.api_base.rstrip("/")
    s.ensure_dirs()
    return s


def _status_to_exit(status: str) -> int:
    if status == "ok":
        return EXIT_OK
    if status == "interrupted":
        return EXIT_INTERRUPTED
    if status == "error":
        return EXIT_ERROR
    return EXIT_ALARM


async def _collect(
    settings: Settings,
    queries: list[str],
    max_pages: int,
    thumbs: int,
    note: str,
    *,
    mode: str = "collect",
) -> int:
    store = Store(settings.db)
    run_id = store.start_run(note)
    recorder = NetworkRecorder(
        settings.capture_dir / f"run-{run_id:04d}.jsonl", enabled=settings.capture_enabled
    )
    alerts = AlertManager(settings.alerts_path, webhook_url=settings.webhook_url)
    client = ApiClient(settings, store=store, run_id=run_id, recorder=recorder, alerts=alerts)
    pipe = Pipeline(settings, store, client, run_id=run_id)
    stats = RunStats(run_id=run_id, mode=mode, notes=note)

    status = "ok"
    t_start = time.perf_counter()
    try:
        for query in queries:
            res = await pipe.run_target(query, max_pages=max_pages)
            stats.record(res)
            print(
                f"[{res.target_id}] pages={res.pages}(+{res.pages_this_run}) "
                f"items={res.items}(+{res.items_this_run}) new={res.new_items} "
                f"dup={res.duplicates} errors={res.errors} "
                f"done={res.done} resumed={res.resumed} aborted={res.aborted}"
            )
            if res.aborted:
                status = "alarm"
                if pipe.stopped:
                    stats.count_risk(res.aborted)
                    alerts.emit(
                        "run_stopped", f"运行在 {res.target_id} 被风控信号停止", res.aborted
                    )
                    print(f"[stop] {res.aborted} - risk signal: stopping the whole run")
                    break

        if thumbs and not pipe.stopped:
            ok, failed = await pipe.download_pending(limit=thumbs)
            print(f"[thumbs] ok={ok} failed={failed}")
            if pipe.stopped:
                status = "stopped"
                stats.count_risk(pipe.stopped)
    except KeyboardInterrupt:
        status = "interrupted"
        store.event(run_id, "warn", "interrupted", "ctrl-c")
        print("\ninterrupted - progress saved, resume with `python -m skcollect resume`")
    except Exception as exc:  # noqa: BLE001
        # An unexpected crash still has to leave an honest summary behind,
        # otherwise the run looks like it exited 0.
        status = "error"
        store.event(run_id, "error", "unexpected_error", f"{type(exc).__name__}: {exc}")
        alerts.emit(
            "run_error", "run exited with an unexpected error", f"{type(exc).__name__}: {exc}"
        )
        traceback.print_exc()
    finally:
        exit_code = _status_to_exit(status)
        duration = time.perf_counter() - t_start
        p50, p95 = client.latency_percentiles()
        store.finish_run(run_id, status)
        payload = stats.payload(
            finished_at=now_iso(),
            duration_seconds=duration,
            calls=len(client.stats),
            latency_p50_ms=p50,
            latency_p95_ms=p95,
            exit_code=exit_code,
        )
        try:
            path = summary_mod.write(settings, payload)
        except OSError as exc:  # a broken disk must not hide the report
            path = None
            print(f"[warn] could not write the run summary: {exc}")
        sent = await alerts.flush()
        print()
        print(report_mod.render(store, client))
        if path:
            print(f"summary: {path}   (alerts sent: {sent}, alerts file: {settings.alerts_path})")
        await client.aclose()
        store.close()
    return exit_code


async def _resume(settings: Settings, max_pages: int, thumbs: int) -> int:
    store = Store(settings.db)
    # A killed run never wrote its own epitaph; close it out here so the report
    # stops showing a phantom "running" run forever.
    for orphan in store.unfinished_runs():
        store.finish_run(orphan["id"], "aborted", "orphaned, superseded by resume")
    pending = store.pending_targets()
    if not pending:
        print("nothing to resume")
        store.close()
        return EXIT_OK
    queries = [r["query"] for r in pending]
    store.close()
    print(f"resuming {len(queries)} target(s): {', '.join(queries)}")
    return await _collect(settings, queries, max_pages, thumbs, note="resume", mode="resume")


def main(argv: list[str] | None = None) -> int:
    console.setup()  # cp936 / cp1252 terminals must not crash on our own output
    parser = argparse.ArgumentParser(prog="skcollect", description=__doc__)
    parser.add_argument("--rate", type=float, help="requests per second (default 1.0)")
    parser.add_argument("--proxy", help="HTTP proxy, e.g. http://127.0.0.1:7897")
    parser.add_argument(
        "--api-base",
        help="override the API root (with tools/stub_server.py, for offline demos)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_boot = sub.add_parser("bootstrap", help="open a real browser and save the cookie jar")
    p_boot.add_argument("--query", default="chair")
    p_boot.add_argument("--headful", action="store_true")

    p_collect = sub.add_parser("collect", help="collect one or more search targets")
    p_collect.add_argument("--queries", required=True, help="comma separated, e.g. chair,lamp")
    p_collect.add_argument("--max-pages", type=int, default=10)
    p_collect.add_argument(
        "--thumbs", type=int, default=0, help="download up to N pending thumbnails"
    )
    p_collect.add_argument("--note", default="")

    p_resume = sub.add_parser("resume", help="continue every unfinished target")
    p_resume.add_argument("--max-pages", type=int, default=1000)
    p_resume.add_argument("--thumbs", type=int, default=0)

    sub.add_parser("report", help="print the reconciliation report")
    sub.add_parser("status", help="one-line health check")

    p_export = sub.add_parser("export", help="write the collected items to CSV or JSONL")
    p_export.add_argument(
        "--out", default=None, help="output path (default: var/exports/items-<ts>.csv)"
    )
    p_export.add_argument("--format", choices=["csv", "jsonl"], default="csv")
    p_export.add_argument("--limit", type=int, default=0, help="export at most N rows")

    p_check = sub.add_parser("check", help="data quality report (coverage, licences, mesh size)")
    p_check.add_argument("--out", default=None, help="also write the report to this .md path")

    args = parser.parse_args(argv)
    settings = _settings(args)

    if args.cmd == "bootstrap":
        jar = asyncio.run(
            waf_bootstrap(settings.state, query=args.query, headless=not args.headful)
        )
        print(f"cookies saved to {settings.state}: {sorted(jar)}")
        return 0

    if args.cmd == "collect":
        queries = [q.strip() for q in args.queries.split(",") if q.strip()]
        return asyncio.run(_collect(settings, queries, args.max_pages, args.thumbs, args.note))

    if args.cmd == "resume":
        return asyncio.run(_resume(settings, args.max_pages, args.thumbs))

    if args.cmd == "report":
        store = Store(settings.db)
        print(report_mod.render(store))
        latest = summary_mod.read_latest(settings)
        if latest:
            print(report_mod.render_summary(latest))
        store.close()
        return EXIT_OK

    if args.cmd == "status":
        store = Store(settings.db)
        c = store.counts()
        print(
            f"items={c['items']} targets_pending={c['targets_pending']} "
            f"thumbs_pending={c['attachments_pending']} errors={c['events_error']}"
        )
        store.close()
        return EXIT_OK

    if args.cmd == "export":
        store = Store(settings.db)
        rows = export_mod.fetch_items(store, limit=args.limit)
        store.close()
        if not rows:
            print("nothing to export - run `collect` first")
            return EXIT_ALARM
        out = (
            Path(args.out)
            if args.out
            else (
                settings.db.parent
                / "exports"
                / f"items-{time.strftime('%Y%m%d-%H%M%S')}.{args.format}"
            )
        )
        written = (
            export_mod.write_jsonl(rows, out)
            if args.format == "jsonl"
            else export_mod.write_csv(rows, out)
        )
        print(f"exported {written} row(s) -> {out}")
        return EXIT_OK

    if args.cmd == "check":
        store = Store(settings.db)
        text = export_mod.render_check(store)
        store.close()
        print(text)
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            print(f"\n报告已写入 {out}")
        return EXIT_OK

    return 1


if __name__ == "__main__":
    sys.exit(main())
