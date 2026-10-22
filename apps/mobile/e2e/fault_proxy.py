"""Loopback-only HTTP proxy for emulator tests: forwards to the real API unchanged, except that it can drop the
connection for chosen request paths (simulating a network interruption mid-download) per a JSON control file:

    {"drop_path_contains": "/offline-package/parts/places", "remaining": 1}

`remaining` is decremented on each drop; the rule stops applying at 0. Never listens beyond 127.0.0.1.

    python fault_proxy.py --listen 8000 --upstream http://127.0.0.1:8002 --control control.json
"""

from __future__ import annotations

import argparse
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    upstream = ""
    control = Path()

    def log_message(self, fmt: str, *args: object) -> None:
        print(f"proxy {self.command} {self.path} {fmt % args}", flush=True)

    def _should_drop(self) -> bool:
        with LOCK:
            try:
                rule = json.loads(self.control.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False
            needle = rule.get("drop_path_contains")
            if not needle or rule.get("remaining", 0) <= 0 or needle not in self.path:
                return False
            rule["remaining"] -= 1
            self.control.write_text(json.dumps(rule), encoding="utf-8")
            return True

    def _forward(self) -> None:
        if self._should_drop():
            print(f"proxy DROP {self.path}", flush=True)
            self.close_connection = True
            self.connection.close()  # the client sees a network failure, not an HTTP error
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "content-length")}
        req = urllib.request.Request(self.upstream + self.path, data=body, method=self.command, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                status, rheaders, data = r.status, r.headers.items(), r.read()
        except urllib.error.HTTPError as e:
            status, rheaders, data = e.code, e.headers.items(), e.read()
        self.send_response(status)
        for k, v in rheaders:
            if k.lower() not in ("transfer-encoding", "connection", "content-length", "server", "date"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_DELETE = _forward


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=8000)
    ap.add_argument("--upstream", default="http://127.0.0.1:8002")
    ap.add_argument("--control", default="proxy-control.json")
    a = ap.parse_args()
    Handler.upstream, Handler.control = a.upstream, Path(a.control)
    ThreadingHTTPServer(("127.0.0.1", a.listen), Handler).serve_forever()


if __name__ == "__main__":
    main()
