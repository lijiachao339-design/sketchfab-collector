"""Local stub of the search endpoint, for exercising the failure paths offline.

The risk-stop path is the one thing you cannot reliably demonstrate against a
real site on demand — you would be waiting for something to block you. This
serves the same shape the collector expects and lets you choose how it misbehaves.

    python tools/stub_server.py --mode 403          # hard block
    python tools/stub_server.py --mode 429          # rate limited, honours Retry-After
    python tools/stub_server.py --mode blockpage    # HTTP 200 + "Access Denied"
    python tools/stub_server.py --mode ok           # normal pages, 2 per run

Then, in another shell:

    python -m skcollect --api-base http://127.0.0.1:8099/v3 collect --queries chair
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PAGE_SIZE = 24


def _items(page: int) -> list[dict]:
    return [
        {
            "uid": f"stub-{page}-{i}",
            "name": f"Stub Model {page}-{i}",
            "faceCount": 1000 + i,
            "publishedAt": "2024-01-01T00:00:00",
            "license": {"label": "CC Attribution"},
            "user": {"username": "stub"},
            "thumbnails": {"images": [{"width": 64, "url": "http://127.0.0.1/thumb.jpg"}]},
        }
        for i in range(PAGE_SIZE)
    ]


def make_handler(mode: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:  # keep the console readable
            print(f"[stub] {fmt % args}")

        def do_GET(self) -> None:  # noqa: N802
            parts = urlsplit(self.path)
            qs = parse_qs(parts.query)
            page = int((qs.get("cursor") or ["0"])[0]) // PAGE_SIZE

            if mode == "403":
                body = b"<html><body>Access Denied</body></html>"
                self._send(403, body, "text/html")
                return
            if mode == "429":
                self._send(429, b"", "text/plain", extra={"Retry-After": "1"})
                return
            if mode == "blockpage":
                body = b"<html><body>Verify you are human</body></html>"
                self._send(200, body, "text/html")
                return

            # mode == "ok": two pages then a null cursor
            body = json.dumps(
                {
                    "results": _items(page),
                    "next": (
                        f"http://127.0.0.1:{self.server.server_port}/v3/search"
                        f"?cursor={(page + 1) * PAGE_SIZE}"
                        if page < 1
                        else None
                    ),
                }
            ).encode()
            self._send(200, body, "application/json")

        def _send(self, status: int, body: bytes, ctype: str, extra=None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="ok", choices=["ok", "403", "429", "blockpage"])
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(args.mode))
    print(f"stub listening on http://127.0.0.1:{args.port}/v3  mode={args.mode}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstub stopped")


if __name__ == "__main__":
    main()
