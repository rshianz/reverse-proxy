#!/usr/bin/env python3
"""Shared backend service used by both frontends."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STARTED_AT = datetime.datetime.now(datetime.timezone.utc).isoformat()
COUNTER_LOCK = threading.Lock()
REQUEST_COUNT = 0
MAX_BODY = 8 << 20


def next_count() -> int:
    global REQUEST_COUNT
    with COUNTER_LOCK:
        REQUEST_COUNT += 1
        return REQUEST_COUNT


class BackendHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Phase1Backend/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        self._route()

    def do_POST(self):
        self._route()

    def do_PUT(self):
        self._route()

    def do_DELETE(self):
        self._route()

    def _path(self) -> str:
        return self.path.partition("?")[0] or "/"

    def _headers_dict(self) -> dict[str, list[str]]:
        collected: dict[str, list[str]] = {}
        for name, value in self.headers.items():
            collected.setdefault(name, []).append(value)
        return {name: collected[name] for name in sorted(collected)}

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _route(self) -> None:
        path = self._path()
        if path == "/healthz":
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/echo":
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(length, MAX_BODY)) if length > 0 else b""
            self._send_json(
                {
                    "service": "shared-backend",
                    "hostname": os.uname().nodename,
                    "method": self.command,
                    "path": path,
                    "content_length": length,
                    "received_bytes": len(body),
                    "body": body.decode("utf-8", errors="replace"),
                    "body_sha256": hashlib.sha256(body).hexdigest(),
                    "headers": self._headers_dict(),
                }
            )
            return
        count = next_count()
        self._send_json(
            {
                "service": "shared-backend",
                "hostname": os.uname().nodename,
                "requests_seen": count,
                "started_at": STARTED_AT,
                "path": path,
                "method": self.command,
            }
        )


def main() -> int:
    port = int(os.environ.get("PORT", "9000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), BackendHandler)
    server.daemon_threads = True

    def _stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f"shared backend listening on :{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
