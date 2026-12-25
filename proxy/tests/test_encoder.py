"""Unit tests for the encoder and RFC 9110 section 7.6.1 header rewriting."""

from __future__ import annotations

import unittest

from reverseproxy.config import ServerConfig
from reverseproxy.encoder import (
    connection_tokens,
    encode_request,
    encode_response_head,
    error_response,
    prepare_request,
    prepare_response_headers,
    strip_hop_by_hop,
)
from reverseproxy.parser import Headers, HTTPRequest, HTTPResponse

UPSTREAM = ServerConfig(address="frontend1", port=80)


def make_request(headers: list[tuple[str, str]], body: bytes = b"", method: str = "GET") -> HTTPRequest:
    return HTTPRequest(
        method=method,
        target="/test",
        version="HTTP/1.1",
        headers=Headers(headers),
        body=body,
    )


class EncoderTest(unittest.TestCase):
    def test_connection_tokens_are_case_insensitive(self) -> None:
        headers = Headers([("Connection", "X-Test, Keep-Alive"), ("connection", "X-Other")])
        self.assertEqual(connection_tokens(headers), {"x-test", "keep-alive", "x-other"})

    def test_strip_hop_by_hop_removes_connection_and_nominated(self) -> None:
        headers = Headers(
            [
                ("Host", "myapp.ir"),
                ("Connection", "X-Test"),
                ("X-Test", "request"),
                ("X-Keep", "yes"),
                ("Keep-Alive", "timeout=5"),
                ("Proxy-Connection", "keep-alive"),
                ("TE", "trailers"),
                ("Upgrade", "h2c"),
                ("Transfer-Encoding", "chunked"),
            ]
        )
        stripped = strip_hop_by_hop(headers)
        self.assertEqual(stripped.items(), [("Host", "myapp.ir"), ("X-Keep", "yes")])

    def test_strip_handles_mixed_case_nominated_header(self) -> None:
        headers = Headers([("CONNECTION", "x-test"), ("X-TEST", "1"), ("X-Other", "2")])
        stripped = strip_hop_by_hop(headers)
        self.assertEqual(stripped.items(), [("X-Other", "2")])

    def test_prepare_request_rewrites_host_and_forwarding_headers(self) -> None:
        req = make_request(
            [
                ("Host", "myapp.ir:8080"),
                ("User-Agent", "curl"),
                ("X-Forwarded-For", "10.0.0.1"),
                ("Connection", "X-Test"),
                ("X-Test", "request"),
            ]
        )
        prepared = prepare_request(req, UPSTREAM, "172.20.0.5", "abc123")
        self.assertEqual(prepared.headers.get("Host"), "frontend1:80")
        self.assertEqual(prepared.headers.get("X-Forwarded-Host"), "myapp.ir:8080")
        self.assertEqual(prepared.headers.get("X-Forwarded-For"), "10.0.0.1, 172.20.0.5")
        self.assertEqual(prepared.headers.get("X-Request-Id"), "abc123")
        self.assertEqual(prepared.headers.get("User-Agent"), "curl")
        self.assertFalse(prepared.headers.has("Connection"))
        self.assertFalse(prepared.headers.has("X-Test"))
        self.assertFalse(prepared.headers.has("Transfer-Encoding"))

    def test_prepare_request_sets_xff_when_absent(self) -> None:
        prepared = prepare_request(make_request([("Host", "myapp.ir")]), UPSTREAM, "172.20.0.2", "id1")
        self.assertEqual(prepared.headers.get("X-Forwarded-For"), "172.20.0.2")

    def test_prepare_request_body_framing(self) -> None:
        body = b"reverse-proxy-test-body"
        req = make_request(
            [("Host", "myapp.ir"), ("Content-Length", str(len(body)))],
            body=body,
            method="POST",
        )
        prepared = prepare_request(req, UPSTREAM, "1.2.3.4", "id2")
        self.assertEqual(prepared.headers.get("Content-Length"), "23")
        encoded = encode_request(prepared)
        head, _, sent_body = encoded.partition(b"\r\n\r\n")
        self.assertEqual(sent_body, body)
        self.assertIn(b"POST /test HTTP/1.1\r\n", head)
        self.assertIn(b"Host: frontend1:80\r\n", head)
        self.assertNotIn(b"Connection:", head)

    def test_prepare_request_empty_post_gets_zero_length(self) -> None:
        prepared = prepare_request(
            make_request([("Host", "myapp.ir")], method="POST"), UPSTREAM, "1.2.3.4", "id3"
        )
        self.assertEqual(prepared.headers.get("Content-Length"), "0")

    def test_prepare_request_get_without_body_has_no_content_length(self) -> None:
        prepared = prepare_request(make_request([("Host", "myapp.ir")]), UPSTREAM, "1.2.3.4", "id4")
        self.assertFalse(prepared.headers.has("Content-Length"))

    def test_encode_request_wire_format(self) -> None:
        req = make_request([("Host", "frontend1:80"), ("X-A", "1")], body=b"hi", method="POST")
        raw = encode_request(req)
        self.assertEqual(
            raw,
            b"POST /test HTTP/1.1\r\nHost: frontend1:80\r\nX-A: 1\r\n\r\nhi",
        )

    def test_response_headers_strip_hop_by_hop(self) -> None:
        resp = HTTPResponse(
            version="HTTP/1.1",
            status=200,
            reason="OK",
            headers=Headers(
                [
                    ("Connection", "X-Test"),
                    ("X-Test", "response"),
                    ("X-Keep-Me", "still-here"),
                    ("Content-Length", "5"),
                    ("Keep-Alive", "timeout=5"),
                ]
            ),
        )
        headers = prepare_response_headers(resp, keep_alive=True, framing="length")
        self.assertEqual(headers.get("X-Keep-Me"), "still-here")
        self.assertEqual(headers.get("Content-Length"), "5")
        self.assertEqual(headers.get("Connection"), "keep-alive")
        self.assertFalse(headers.has("X-Test"))
        self.assertFalse(headers.has("Keep-Alive"))

    def test_response_chunked_framing_removes_content_length(self) -> None:
        resp = HTTPResponse(
            version="HTTP/1.1",
            status=200,
            reason="OK",
            headers=Headers([("Content-Length", "5"), ("Transfer-Encoding", "chunked")]),
        )
        headers = prepare_response_headers(resp, keep_alive=True, framing="chunked")
        self.assertFalse(headers.has("Content-Length"))
        self.assertEqual(headers.get("Transfer-Encoding"), "chunked")
        self.assertEqual(headers.get("Connection"), "keep-alive")

    def test_response_close_framing_forces_close(self) -> None:
        resp = HTTPResponse(version="HTTP/1.1", status=200, reason="OK", headers=Headers())
        headers = prepare_response_headers(resp, keep_alive=True, framing="close")
        self.assertEqual(headers.get("Connection"), "close")

    def test_encode_response_head(self) -> None:
        resp = HTTPResponse(version="HTTP/1.1", status=404, reason="Not Found")
        raw = encode_response_head(resp, Headers([("Content-Length", "0")]))
        self.assertEqual(raw, b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")

    def test_error_response(self) -> None:
        raw = error_response(429, "Too Many Requests", "slow down\n", request_id="rid", keep_alive=False)
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 429 Too Many Requests\r\n"))
        self.assertIn(b"Content-Length: 10\r\n", head)
        self.assertIn(b"Connection: close\r\n", head)
        self.assertIn(b"X-Request-Id: rid", head)
        self.assertEqual(body, b"slow down\n")
        head_only = error_response(502, "Bad Gateway", "x", head_only=True)
        self.assertTrue(head_only.endswith(b"\r\n\r\n"))


if __name__ == "__main__":
    unittest.main()
