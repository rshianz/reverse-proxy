"""End-to-end pipeline tests over real loopback sockets."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from reverseproxy.config import parse_config
from reverseproxy.forwarder import Forwarder
from reverseproxy.gateway import Gateway
from reverseproxy.loadbalancer import RoundRobinBalancer
from reverseproxy.logger import Logger
from reverseproxy.parser import SocketReader, parse_response
from reverseproxy.ratelimiter import FixedWindowLimiter
from reverseproxy.receiver import Receiver
from reverseproxy.router import Router


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait_port(port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.02)
    raise RuntimeError(f"port {port} did not open")


class FakeBackendHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _server_name(self) -> str:
        return getattr(self.server, "identity", "backend")

    def _send(self, status: int, body: bytes, content_type: str = "application/json", extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra or []:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._route()

    def do_POST(self):
        self._route()

    def do_HEAD(self):
        self._route()

    def _route(self):
        path = self.path.partition("?")[0]
        if path == "/hop":
            body = b"hop body"
            self.send_response(200)
            self.send_header("Connection", "X-Test")
            self.send_header("X-Test", "response")
            self.send_header("X-Keep-Me", "still-here")
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/large":
            total = 1 << 20
            body = b"STREAM-BEGIN" + b"x" * (total - 22) + b"STREAM-END"
            self._send(200, body, "text/plain")
            return
        if path == "/chunked":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for piece in (b"one\n", b"two\n", b"three\n"):
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        if path == "/close":
            body = b"close-delimited-body"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            self.close_connection = True
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        headers: dict[str, list[str]] = {}
        for name, value in self.headers.items():
            headers.setdefault(name, []).append(value)
        payload = {
            "server": self._server_name(),
            "method": self.command,
            "path": path,
            "body": body.decode("utf-8", errors="replace"),
            "headers": headers,
        }
        self._send(200, json.dumps(payload).encode())


class FakeBackend:
    def __init__(self, identity: str) -> None:
        self.port = free_port()
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), FakeBackendHandler)
        self.server.daemon_threads = True
        self.server.identity = identity  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class EchoTcpServer:
    """Byte-exact TCP echo server used as the SSH destination stand-in."""

    def __init__(self) -> None:
        self.port = free_port()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", self.port))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                conn.sendall(data)
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass


def make_config(http_port: int, ssh_port: int, backend_port: int, lb_ports: list[int],
                ssh_port_dest: int, log_file: str, rate_requests: int = 1000) -> dict:
    return {
        "listeners": {
            "http": {"address": "127.0.0.1", "port": http_port},
            "ssh": {"address": "127.0.0.1", "port": ssh_port},
        },
        "http": {
            "routes": [
                {"domain": "myapp.ir", "path": "/test", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/api", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/hop", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/large", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/chunked", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/close", "upstream_group": "one"},
                {"domain": "myapp.ir", "path": "/lb", "upstream_group": "two"},
                {"domain": "myapp.ir", "path": "/dead", "upstream_group": "dead"},
            ]
        },
        "upstreams": {
            "one": {
                "policy": "round_robin",
                "servers": [{"address": "127.0.0.1", "port": backend_port}],
            },
            "two": {
                "policy": "round_robin",
                "servers": [{"address": "127.0.0.1", "port": p} for p in lb_ports],
            },
            "dead": {
                "policy": "round_robin",
                "servers": [{"address": "127.0.0.1", "port": free_port()}],
            },
        },
        "ssh": {"destination": {"address": "127.0.0.1", "port": ssh_port_dest}},
        "rate_limit": {"algorithm": "fixed_window", "requests": rate_requests, "window": "1m"},
        "logging": {"file": log_file},
        "timeouts": {"connect": "2s", "client_header": "5s", "backend_header": "5s",
                     "idle": "5s", "shutdown": "2s"},
        "limits": {"max_header_bytes": 65536, "max_body_bytes": 16777216, "max_connections": 64},
    }


class ProxyStack:
    def __init__(self, rate_requests: int = 1000) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.log_file = os.path.join(self.tmp.name, "proxy.log")
        self.backend = FakeBackend("backend")
        self.lb1 = FakeBackend("frontend1")
        self.lb2 = FakeBackend("frontend2")
        self.echo = EchoTcpServer()
        self.http_port = free_port()
        self.ssh_port = free_port()
        doc = make_config(
            self.http_port,
            self.ssh_port,
            self.backend.port,
            [self.lb1.port, self.lb2.port],
            self.echo.port,
            self.log_file,
            rate_requests=rate_requests,
        )
        self.config = parse_config(doc)
        self.logger = Logger(self.log_file)
        self.gateway = Gateway(
            self.config,
            self.logger,
            Router(self.config.routes),
            RoundRobinBalancer(self.config.upstreams),
            FixedWindowLimiter(self.config.rate_limit.requests, self.config.rate_limit.window_seconds),
            Forwarder(self.config.timeouts.connect),
        )
        self.receiver = Receiver(self.config, self.logger, self.gateway)
        self.receiver.start()
        wait_port(self.http_port)
        wait_port(self.ssh_port)

    def close(self) -> None:
        self.receiver.shutdown()
        self.logger.close()
        self.backend.close()
        self.lb1.close()
        self.lb2.close()
        self.echo.close()
        self.tmp.cleanup()


def send_raw(port: int, raw: bytes, source_ip: str = "127.0.0.1", timeout: float = 5.0) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    if source_ip != "127.0.0.1":
        sock.bind((source_ip, 0))
    sock.connect(("127.0.0.1", port))
    sock.sendall(raw)
    return sock


def read_response(sock: socket.socket, method: str = "GET"):
    reader = SocketReader(sock)
    return parse_response(reader, request_method=method)


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.stack = ProxyStack()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stack.close()

    def request(self, raw: bytes, method: str = "GET", source_ip: str = "127.0.0.1"):
        sock = send_raw(self.stack.http_port, raw, source_ip=source_ip)
        try:
            return read_response(sock, method=method)
        finally:
            sock.close()

    def test_routing_and_404(self) -> None:
        resp = self.request(b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertEqual(payload["server"], "backend")
        self.assertEqual(payload["path"], "/test")

        resp = self.request(b"GET /nope HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 404)
        resp = self.request(b"GET /test HTTP/1.1\r\nHost: unknown.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 404)

    def test_post_body_forwarded_completely(self) -> None:
        body = b"reverse-proxy-test-body"
        raw = (
            b"POST /api HTTP/1.1\r\nHost: myapp.ir\r\nContent-Type: text/plain\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
        )
        resp = self.request(raw, method="POST")
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertEqual(payload["body"], body.decode())
        self.assertEqual(payload["method"], "POST")

    def test_chunked_request_body_is_decoded_and_forwarded(self) -> None:
        raw = (
            b"POST /api HTTP/1.1\r\nHost: myapp.ir\r\nTransfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        )
        resp = self.request(raw, method="POST")
        self.assertEqual(resp.status, 200)
        payload = json.loads(resp.body)
        self.assertEqual(payload["body"], "hello world")
        self.assertEqual(payload["headers"].get("Content-Length"), ["11"])

    def test_request_header_rewriting(self) -> None:
        raw = (
            b"GET /test HTTP/1.1\r\nHost: myapp.ir:8080\r\n"
            b"Connection: X-Test\r\nX-Test: request\r\nX-Keep: yes\r\n"
            b"X-Forwarded-For: 10.0.0.1\r\n\r\n"
        )
        resp = self.request(raw)
        payload = json.loads(resp.body)
        headers = {k.lower(): v for k, v in payload["headers"].items()}
        self.assertNotIn("x-test", headers)
        self.assertNotIn("connection", headers)
        self.assertEqual(headers["x-keep"], ["yes"])
        self.assertEqual(headers["host"], [f"127.0.0.1:{self.stack.backend.port}"])
        self.assertEqual(headers["x-forwarded-host"], ["myapp.ir:8080"])
        self.assertEqual(headers["x-forwarded-for"], ["10.0.0.1, 127.0.0.1"])
        self.assertTrue(headers.get("x-request-id"))
        self.assertEqual(resp.headers.get("X-Request-Id"), headers["x-request-id"][0])

    def test_response_hop_by_hop_headers_are_stripped(self) -> None:
        resp = self.request(b"GET /hop HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"hop body")
        self.assertFalse(resp.headers.has("X-Test"))
        self.assertEqual(resp.headers.get("X-Keep-Me"), "still-here")
        self.assertNotIn("X-Test", resp.headers.get("Connection", ""))

    def test_round_robin(self) -> None:
        stack = ProxyStack()
        try:
            sequence = []
            for _ in range(4):
                sock = send_raw(
                    stack.http_port,
                    b"GET /lb HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n",
                )
                try:
                    resp = read_response(sock)
                finally:
                    sock.close()
                sequence.append(json.loads(resp.body)["server"])
            self.assertEqual(sequence, ["frontend1", "frontend2", "frontend1", "frontend2"])
        finally:
            stack.close()

    def test_persistent_connection_two_requests(self) -> None:
        sock = send_raw(
            self.stack.http_port,
            b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\n\r\n"
            b"GET /lb HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n",
        )
        try:
            reader = SocketReader(sock)
            first = parse_response(reader)
            second = parse_response(reader)
            self.assertEqual(first.status, 200)
            self.assertEqual(second.status, 200)
            self.assertEqual(json.loads(first.body)["path"], "/test")
            self.assertEqual(json.loads(second.body)["path"], "/lb")
        finally:
            sock.close()

    def test_chunked_response_is_relayed(self) -> None:
        resp = self.request(b"GET /chunked HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 200)
        self.assertTrue(resp.chunked)
        self.assertEqual(resp.body, b"one\ntwo\nthree\n")

    def test_large_response_streams_completely(self) -> None:
        resp = self.request(b"GET /large HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 200)
        self.assertEqual(len(resp.body), 1 << 20)
        self.assertTrue(resp.body.startswith(b"STREAM-BEGIN"))
        self.assertTrue(resp.body.endswith(b"STREAM-END"))

    def test_close_delimited_response_forces_connection_close(self) -> None:
        resp = self.request(b"GET /close HTTP/1.1\r\nHost: myapp.ir\r\n\r\n")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"close-delimited-body")
        self.assertEqual(resp.headers.get("Connection"), "close")

    def test_head_has_no_body_but_keeps_content_length(self) -> None:
        sock = send_raw(
            self.stack.http_port,
            b"HEAD /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n",
        )
        try:
            reader = SocketReader(sock)
            resp = parse_response(reader, request_method="HEAD")
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.body, b"")
            self.assertIsNotNone(resp.content_length)
            self.assertGreater(resp.content_length, 0)
        finally:
            sock.close()

    def test_backend_failure_returns_502_and_other_routes_work(self) -> None:
        resp = self.request(b"GET /dead HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 502)
        self.assertIn(b"502 Bad Gateway", resp.body)
        resp = self.request(b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        self.assertEqual(resp.status, 200)

    def test_malformed_request_returns_400(self) -> None:
        sock = send_raw(self.stack.http_port, b"BROKEN\r\n\r\n")
        try:
            resp = parse_response(SocketReader(sock))
            self.assertEqual(resp.status, 400)
        finally:
            sock.close()

    def test_log_trace_for_one_request(self) -> None:
        resp = self.request(b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
        request_id = resp.headers.get("X-Request-Id")
        self.assertTrue(request_id)
        with open(self.stack.log_file, "r", encoding="utf-8") as handle:
            lines = [line for line in handle if f"request_id={request_id}" in line]
        text = "\n".join(lines)
        for event in (
            "request_received",
            "route_selected",
            "upstream_selected",
            "forwarded",
            "response_received",
            "completed",
        ):
            self.assertIn(f"event={event}", text)

    def test_tcp_tunnel_is_bidirectional_and_does_not_block_http(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.stack.ssh_port), timeout=5)
        try:
            sock.sendall(b"ssh-banner-line\n")
            self.assertEqual(sock.recv(1024), b"ssh-banner-line\n")
            resp = self.request(b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n")
            self.assertEqual(resp.status, 200)
            # Half-close: the client finishes writing, the echo still answers.
            sock.sendall(b"second-line\n")
            sock.shutdown(socket.SHUT_WR)
            received = b""
            while True:
                data = sock.recv(1024)
                if not data:
                    break
                received += data
            self.assertEqual(received, b"second-line\n")
        finally:
            sock.close()


class RateLimitPipelineTest(unittest.TestCase):
    def test_fixed_window_per_ip(self) -> None:
        stack = ProxyStack(rate_requests=3)
        try:
            def status(source_ip: str) -> tuple[int, str | None]:
                sock = send_raw(
                    stack.http_port,
                    b"GET /test HTTP/1.1\r\nHost: myapp.ir\r\nConnection: close\r\n\r\n",
                    source_ip=source_ip,
                )
                try:
                    resp = read_response(sock)
                    return resp.status, resp.headers.get("Retry-After")
                finally:
                    sock.close()

            codes = [status("127.0.0.1")[0] for _ in range(4)]
            self.assertEqual(codes, [200, 200, 200, 429])
            code, retry_after = status("127.0.0.1")
            self.assertEqual(code, 429)
            self.assertIsNotNone(retry_after)
            self.assertGreaterEqual(int(retry_after), 1)
            self.assertEqual(status("127.0.0.2")[0], 200)
        finally:
            stack.close()


if __name__ == "__main__":
    unittest.main()
