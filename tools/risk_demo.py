"""Prove, in one command, that the collector stops when a site says "stop".

Spins the stub endpoint in a background thread, points the real CLI at it, and
prints what the collector recorded: the abort reason, the alert line, the run
summary, and the exit code.

    python tools/risk_demo.py            # 403 -> hard stop
    python tools/risk_demo.py --mode 429 # rate limited -> retried, then stopped
    python tools/risk_demo.py --mode ok  # control group: normal run, exit 0

Nothing here touches the real API or the real database: it runs against a
throw-away root under ``.work/``.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.stub_server import make_handler  # noqa: E402


def _latest(directory: Path, pattern: str) -> Path | None:
    files = sorted(directory.glob(pattern))
    return files[-1] if files else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="403", choices=["ok", "403", "429", "blockpage"])
    parser.add_argument("--port", type=int, default=8101)
    parser.add_argument("--keep", action="store_true", help="keep the temp root for inspection")
    parser.add_argument(
        "--expect",
        choices=["stop", "ok"],
        default=None,
        help="assert the outcome and exit 0/1 accordingly (used by CI)",
    )
    args = parser.parse_args()

    from skcollect import console

    console.setup()  # alert lines contain non-ASCII; cp1252 terminals must not crash

    # A private root: the demo must not pollute var/ or the real DB.
    root = Path(__file__).resolve().parent.parent / ".work" / f"risk-demo-{uuid.uuid4().hex[:6]}"
    os.makedirs(root, exist_ok=True)
    os.environ["SKCOLLECT_ROOT"] = str(root)

    # Bind, but never trust a fixed port: something else on the machine may own
    # it. Falling back to an OS-assigned port keeps the one-command demo working
    # on a stranger's laptop.
    handler = make_handler(args.mode)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError as exc:
        print(f"[demo] port {args.port} unavailable ({exc}); letting the OS pick one")
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v3"
    print(f"[demo] stub mode={args.mode} at {base}\n[demo] root={root}\n")

    from skcollect.cli import main as cli_main

    code = cli_main(
        [
            "--rate",
            "50",
            "--api-base",
            base,
            "collect",
            "--queries",
            "demo-a,demo-b",
            "--max-pages",
            "2",
            "--note",
            f"risk demo ({args.mode})",
        ]
    )
    server.shutdown()

    print("\n===== what got recorded =====")
    alerts = _latest(root / "var", "alerts.jsonl")
    if alerts and alerts.exists():
        for line in alerts.read_text(encoding="utf-8").splitlines():
            print("alert:", line)
    else:
        print("alert: (none)")

    summary_file = _latest(root / "var" / "runs", "run-*.json")
    if summary_file:
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        keys = (
            "run_id",
            "stop_reason",
            "risk_events",
            "error_events",
            "targets_started",
            "pages_this_run",
            "exit_code",
        )
        print("summary:", json.dumps({k: data.get(k) for k in keys}, ensure_ascii=False))

    net = _latest(root / "var" / "net", "run-*.jsonl")
    if net and net.exists():
        rows = [json.loads(x) for x in net.read_text(encoding="utf-8").splitlines() if x.strip()]
        print(f"capture: {len(rows)} call(s), statuses={[r['status'] for r in rows]}")

    print(f"\nexit code = {code}  (0 = ok, 2 = stopped/alarm, 3 = unexpected error)")
    if not args.keep:
        shutil.rmtree(root, ignore_errors=True)

    if args.expect:
        want = 0 if args.expect == "ok" else 2
        passed = code == want
        print(f"expect {args.expect} -> exit {want}: {'PASS' if passed else 'FAIL'} (got {code})")
        return 0 if passed else 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
