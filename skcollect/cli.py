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

from . import report as report_mod
from .config import Settings
from .http import ApiClient
from .pipeline import Pipeline
from .store import Store
from .waf import bootstrap as waf_bootstrap


def _settings(args: argparse.Namespace) -> Settings:
    s = Settings()
    if getattr(args, "rate", None) is not None:
        s.rate = args.rate
    if getattr(args, "proxy", None):
        s.proxy = args.proxy
    s.ensure_dirs()
    return s


async def _collect(
    settings: Settings, queries: list[str], max_pages: int, thumbs: int, note: str
) -> int:
    store = Store(settings.db)
    run_id = store.start_run(note)
    client = ApiClient(settings, store=store, run_id=run_id)
    pipe = Pipeline(settings, store, client, run_id=run_id)
    status = "ok"
    try:
        for query in queries:
            res = await pipe.run_target(query, max_pages=max_pages)
            print(
                f"[{res.target_id}] pages={res.pages} items={res.items} "
                f"new={res.new_items} dup={res.duplicates} errors={res.errors} "
                f"done={res.done} aborted={res.aborted}"
            )
            if res.aborted:
                status = "alarm"
        if thumbs:
            ok, failed = await pipe.download_pending(limit=thumbs)
            print(f"[thumbs] ok={ok} failed={failed}")
    except KeyboardInterrupt:
        status = "interrupted"
        store.event(run_id, "warn", "interrupted", "ctrl-c")
        print("\ninterrupted - progress saved, resume with `python -m skcollect resume`")
    finally:
        store.finish_run(run_id, status)
        print()
        print(report_mod.render(store, client))
        await client.aclose()
        store.close()
    return 0 if status == "ok" else 2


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
        return 0
    queries = [r["query"] for r in pending]
    store.close()
    print(f"resuming {len(queries)} target(s): {', '.join(queries)}")
    return await _collect(settings, queries, max_pages, thumbs, note="resume")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="skcollect", description=__doc__)
    parser.add_argument("--rate", type=float, help="requests per second (default 1.0)")
    parser.add_argument("--proxy", help="HTTP proxy, e.g. http://127.0.0.1:7897")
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
        store.close()
        return 0

    if args.cmd == "status":
        store = Store(settings.db)
        c = store.counts()
        print(
            f"items={c['items']} targets_pending={c['targets_pending']} "
            f"thumbs_pending={c['attachments_pending']} errors={c['events_error']}"
        )
        store.close()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
