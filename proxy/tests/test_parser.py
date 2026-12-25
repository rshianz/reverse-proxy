"""Unit tests for the hand-written HTTP/1.1 request and response parsers."""

from __future__ import annotations

import socket
import unittest

from reverseproxy.parser import (
    IncompleteMessage,
    ParseError,
    SocketReader,
    parse_request,
    parse_response,
    parse_response_head,
)


class FakeSocket:
    """Delivers bytes in small pieces so partial reads are exercised."""

    def __init__(self, data: bytes, piece: int = 7) -> None:
        self._data = data
        self._pos = 0
        self._piece = piece

    def recv(self, _n: int) -> bytes:
        if self._pos >= len(self._data):
            return b""
        end = min(len(self._data), self._pos + self._piece)
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk


def reader_for(data: bytes, piece: int = 7) -> SocketReader:
    return SocketReader(FakeSocket(data, piece))  # type: ignore[arg-type]


class RequestParserTest(unittest.TestCase):
    def test_valid_get(self) -> None:
        raw = b"GET /test?x=1 HTTP/1.1\r\nHost: myapp.ir\r\nUser-Agent: curl\r\n\r\n"
        req = parse_request(reader_for(raw))
        self.assertIsNotNone(req)
        self.assertEqual(req.method, "GET")
        self.assertEqual(req.target, "/test?x=1")
        self.assertEqual(req.path, "/test")
        self.assertEqual(req.query, "x=1")
        self.assertEqual(req.version, "HTTP/1.1")
        self.assertEqual(req.host, "myapp.ir")
        self.assertEqual(req.body, b"")
        self.assertTrue(req.keep_alive)

    def test_valid_post_with_body(self) -> None:
        body = b"reverse-proxy-test-body"
        raw = (
            b"POST /api/test HTTP/1.1\r\nHost: myapp.ir\r\n"
            b"Content-Type: text/plain\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        )
        req = parse_request(reader_for(raw, piece=3))
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.body, body)
        self.assertEqual(req.headers.get("Content-Type"), "text/plain")

    def test_multiple_and_repeated_headers(self) -> None:
        raw = (
            b"GET / HTTP/1.1\r\nHost: myapp.ir\r\n"
            b"X-Multi: one\r\nX-Multi: two\r\nAccept: */*\r\n\r\n"
        )
        req = parse_request(reader_for(raw))
        self.assertEqual(req.headers.get_all("X-Multi"), ["one", "two"])
        self.assertEqual(req.headers.get("x-multi"), "one")
        self.assertEqual(req.headers.get("Accept"), "*/*")

    def test_empty_body_with_zero_content_length(self) -> None:
        raw = b"POST /x HTTP/1.1\r\nHost: a\r\nContent-Length: 0\r\n\r\n"
        req = parse_request(reader_for(raw))
        self.assertEqual(req.body, b"")

    def test_chunked_request_body(self) -> None:
        raw = (
            b"POST /x HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        )
        req = parse_request(reader_for(raw, piece=4))
        self.assertEqual(req.body, b"hello world")

    def test_chunked_with_extensions_and_trailers(self) -> None:
        raw = (
            b"POST /x HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"4;ext=1\r\nabcd\r\n0\r\nX-Trailer: yes\r\n\r\n"
        )
        req = parse_request(reader_for(raw))
        self.assertEqual(req.body, b"abcd")

    def test_persistent_connection_two_requests(self) -> None:
        raw = (
            b"GET /one HTTP/1.1\r\nHost: a\r\n\r\n"
            b"GET /two HTTP/1.1\r\nHost: a\r\n\r\n"
        )
        reader = reader_for(raw, piece=5)
        first = parse_request(reader)
        second = parse_request(reader)
        third = parse_request(reader)
        self.assertEqual(first.path, "/one")
        self.assertEqual(second.path, "/two")
        self.assertIsNone(third)

    def test_http10_keep_alive_rules(self) -> None:
        req = parse_request(reader_for(b"GET / HTTP/1.0\r\nHost: a\r\n\r\n"))
        self.assertFalse(req.keep_alive)
        req = parse_request(
            reader_for(b"GET / HTTP/1.0\r\nHost: a\r\nConnection: keep-alive\r\n\r\n")
        )
        self.assertTrue(req.keep_alive)
        req = parse_request(
            reader_for(b"GET / HTTP/1.1\r\nHost: a\r\nConnection: close\r\n\r\n")
        )
        self.assertFalse(req.keep_alive)

    def test_malformed_request_line(self) -> None:
        for raw in (
            b"GET\r\n\r\n",
            b"GET / HTTP/1.1 extra\r\nHost: a\r\n\r\n",
            b"G@T / HTTP/1.1\r\nHost: a\r\n\r\n",
            b"GET / HTTP/9.9\r\nHost: a\r\n\r\n",
        ):
            with self.assertRaises(ParseError):
                parse_request(reader_for(raw))

    def test_unsupported_version_returns_505(self) -> None:
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(b"GET / HTTP/2.0\r\nHost: a\r\n\r\n"))
        self.assertEqual(ctx.exception.status, 505)

    def test_invalid_headers(self) -> None:
        for raw in (
            b"GET / HTTP/1.1\r\nHost: a\r\nBadHeader\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\nBad Name: x\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\n folded\r\n\r\n",
            b"GET / HTTP/1.1\r\nHost: a\r\nX-Bin: a\x01b\r\n\r\n",
        ):
            with self.assertRaises(ParseError):
                parse_request(reader_for(raw))

    def test_missing_host_on_http11(self) -> None:
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(b"GET / HTTP/1.1\r\n\r\n"))
        self.assertEqual(ctx.exception.status, 400)

    def test_incomplete_headers(self) -> None:
        with self.assertRaises(IncompleteMessage):
            parse_request(reader_for(b"GET / HTTP/1.1\r\nHost: a\r\n"))

    def test_incomplete_body(self) -> None:
        raw = b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 10\r\n\r\nabc"
        with self.assertRaises(IncompleteMessage):
            parse_request(reader_for(raw))

    def test_invalid_content_length(self) -> None:
        for raw in (
            b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: abc\r\n\r\n",
            b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nhello",
            b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: -1\r\n\r\n",
        ):
            with self.assertRaises(ParseError):
                parse_request(reader_for(raw))

    def test_transfer_encoding_and_content_length_together_rejected(self) -> None:
        raw = (
            b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
        )
        with self.assertRaises(ParseError):
            parse_request(reader_for(raw))

    def test_unsupported_transfer_encoding(self) -> None:
        raw = b"POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: gzip\r\n\r\n"
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(raw))
        self.assertEqual(ctx.exception.status, 501)

    def test_header_size_limit(self) -> None:
        raw = b"GET / HTTP/1.1\r\nHost: a\r\nX-Big: " + b"x" * 500 + b"\r\n\r\n"
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(raw), max_header_bytes=200)
        self.assertEqual(ctx.exception.status, 431)

    def test_body_size_limit(self) -> None:
        raw = b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 100\r\n\r\n" + b"x" * 100
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(raw), max_body_bytes=10)
        self.assertEqual(ctx.exception.status, 413)

    def test_chunked_body_size_limit(self) -> None:
        raw = (
            b"POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"a\r\n0123456789\r\n0\r\n\r\n"
        )
        with self.assertRaises(ParseError) as ctx:
            parse_request(reader_for(raw), max_body_bytes=5)
        self.assertEqual(ctx.exception.status, 413)

    def test_expect_100_continue_callback(self) -> None:
        called = []
        raw = (
            b"POST / HTTP/1.1\r\nHost: a\r\nExpect: 100-continue\r\n"
            b"Content-Length: 3\r\n\r\nabc"
        )
        req = parse_request(reader_for(raw), on_continue=lambda: called.append(True))
        self.assertEqual(called, [True])
        self.assertEqual(req.body, b"abc")

    def test_absolute_form_target(self) -> None:
        raw = b"GET http://myapp.ir/test?q=1 HTTP/1.1\r\nHost: myapp.ir\r\n\r\n"
        req = parse_request(reader_for(raw))
        self.assertEqual(req.path, "/test")
        self.assertEqual(req.query, "q=1")


class ResponseParserTest(unittest.TestCase):
    def test_response_with_content_length(self) -> None:
        raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 5\r\n\r\nhello"
        resp = parse_response(reader_for(raw))
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.reason, "OK")
        self.assertEqual(resp.body, b"hello")
        self.assertFalse(resp.chunked)

    def test_chunked_response(self) -> None:
        raw = (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        )
        resp = parse_response(reader_for(raw, piece=3))
        self.assertTrue(resp.chunked)
        self.assertEqual(resp.body, b"hello world")

    def test_close_delimited_response(self) -> None:
        raw = b"HTTP/1.0 200 OK\r\nContent-Type: text/plain\r\n\r\nuntil close"
        resp = parse_response(reader_for(raw))
        self.assertEqual(resp.body, b"until close")

    def test_no_body_responses(self) -> None:
        raw = b"HTTP/1.1 204 No Content\r\n\r\n"
        self.assertEqual(parse_response(reader_for(raw)).body, b"")
        raw = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n"
        self.assertEqual(parse_response(reader_for(raw), request_method="HEAD").body, b"")

    def test_malformed_status_line(self) -> None:
        for raw in (b"NOT HTTP\r\n\r\n", b"HTTP/1.1 abc OK\r\n\r\n", b"HTTP/2.0 200 OK\r\n\r\n"):
            with self.assertRaises(ParseError):
                parse_response_head(reader_for(raw))

    def test_incomplete_response(self) -> None:
        with self.assertRaises(IncompleteMessage):
            parse_response_head(reader_for(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n"))
        with self.assertRaises(IncompleteMessage):
            parse_response(reader_for(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nab"))

    def test_reader_handles_real_socket(self) -> None:
        left, right = socket.socketpair()
        try:
            right.sendall(b"GET / HTTP/1.1\r\nHost: a\r\n\r\n")
            req = parse_request(SocketReader(left))
            self.assertEqual(req.path, "/")
        finally:
            left.close()
            right.close()


if __name__ == "__main__":
    unittest.main()
