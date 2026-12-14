"""Loopback-only HTTP proxy for emulator tests: forwards to the real API unchanged, except that it can drop the
connection for chosen request paths (simulating a network interruption mid-download) per a JSON control file:

    {"drop_path_contains": "/offline-package/parts/places", "remaining": 1}

`remaining` is decremented on each drop; the rule stops applying at 0. Never listens beyond 127.0.0.1.
Optional keys in the same file (WP-OFFLINE-GAPS-FINAL, test-only):
    "upstream": "http://127.0.0.1:8014"     forward to another isolated server (the app keeps the same URL)
    "rules": [{"path": "/v1/session", "match": "prefix", "delay": 20, "status": 401, "body": {...}}, ...]
        the first rule whose path matches ("exact", "prefix" or "contains"; the query string is ignored) applies:
        `delay` seconds first, then the given `status`/`body` instead of the upstream (no status: forward).
Every request is logged on arrival ("proxy ARRIVE HH:MM:SS.mmm METHOD PATH") and when answered ("proxy ANSWERED
HH:MM:SS.mmm STATUS METHOD PATH"), so request order around an injected rejection can be read from the log.

    python fault_proxy.py --listen 8000 --upstream http://127.0.0.1:8002 --control control.json
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

LOCK = threading.Lock()
PRINT_LOCK = threading.Lock()


def log(line: str) -> None:
    """One write per line under a lock: concurrent request threads must not interleave log lines."""
    with PRINT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def loopback(url: str) -> bool:
    """Only isolated test servers on this machine, and never the owner's API port 8000."""
    u = urllib.parse.urlsplit(url)
    return u.hostname in ("127.0.0.1", "localhost") and u.port not in (None, 8000)


class Handler(BaseHTTPRequestHandler):
    upstream = ""
    control = Path()

    def log_message(self, fmt: str, *args: object) -> None:
        log(f"proxy {self.command} {self.path} {fmt % args}")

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

    def _control(self) -> dict:
        with LOCK:
            try:
                rule = json.loads(self.control.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return rule if isinstance(rule, dict) else {}

    def _matching_rule(self, rules: list) -> dict | None:
        path = self.path.split("?", 1)[0]
        for r in rules:
            want, how = r.get("path", ""), r.get("match", "exact")
            if r.get("method") and r["method"] != self.command:
                continue
            if (how == "exact" and path == want) or (how == "prefix" and path.startswith(want)) or (how == "contains" and want in path):
                return r
        return None

    @staticmethod
    def _ts() -> str:
        t = time.time()
        return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"

    def send_response(self, code: int, message: str | None = None) -> None:
        # WP-OFFLINE-FINAL-CLOSURE: a timestamped line per answer, so the evidence can order every request the app
        # sent against the moment a rejection was answered (the default log line has no time).
        log(f"proxy ANSWERED {self._ts()} {code} {self.command} {self.path}")
        super().send_response(code, message)

    def _forward(self) -> None:
        log(f"proxy ARRIVE {self._ts()} {self.command} {self.path}")
        control = self._control()
        rule = self._matching_rule(control.get("rules") or [])
        if rule and rule.get("delay"):
            log(f"proxy DELAY {rule['delay']}s {self.command} {self.path}")
            time.sleep(float(rule["delay"]))
        if rule and "status" in rule:
            data = json.dumps(rule.get("body", {})).encode()
            log(f"proxy RULE {rule['status']} {self.command} {self.path}")
            self.send_response(int(rule["status"]))
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        upstream = control.get("upstream") or self.upstream
        if not loopback(upstream):
            log(f"proxy REFUSED non-loopback upstream {upstream!r}")
            self.close_connection = True
            self.connection.close()
            return
        if self._should_drop():
            log(f"proxy DROP {self.path}")
            self.close_connection = True
            self.connection.close()  # the client sees a network failure, not an HTTP error
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection", "content-length")}
        req = urllib.request.Request(upstream + self.path, data=body, method=self.command, headers=headers)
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
    if not loopback(a.upstream):
        raise SystemExit("the upstream must be a loopback test server (not :8000)")
    Handler.upstream, Handler.control = a.upstream, Path(a.control)
    ThreadingHTTPServer(("127.0.0.1", a.listen), Handler).serve_forever()


if __name__ == "__main__":
    main()
