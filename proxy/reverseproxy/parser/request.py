"""HTTP/1.1 request parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .chunked import read_chunked_body
from .errors import IncompleteMessage, ParseError
from .message import Headers
from .reader import SocketReader

_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_VERSION_RE = re.compile(r"^HTTP/([0-9])\.([0-9])$")
_MAX_HEADER_LINES = 256
_MAX_LEADING_EMPTY_LINES = 4


@dataclass
class HTTPRequest:
    method: str
    target: str
    version: str
    headers: Headers = field(default_factory=Headers)
    body: bytes = b""

    @property
    def path(self) -> str:
        """Request path without the query string (absolute-form targets handled)."""
        target = self.target
        if target.startswith("http://") or target.startswith("https://"):
            rest = target.split("://", 1)[1]
            slash = rest.find("/")
            target = rest[slash:] if slash != -1 else "/"
        return target.split("?", 1)[0] or "/"

    @property
    def query(self) -> str:
        target = self.target
        if target.startswith("http://") or target.startswith("https://"):
            rest = target.split("://", 1)[1]
            slash = rest.find("/")
            target = rest[slash:] if slash != -1 else "/"
        return target.split("?", 1)[1] if "?" in target else ""

    @property
    def host(self) -> str:
        return self.headers.get("Host", "") or ""

    @property
    def keep_alive(self) -> bool:
        tokens = {
            token.strip().lower()
            for value in self.headers.get_all("Connection")
            for token in value.split(",")
            if token.strip()
        }
        if self.version == "HTTP/1.1":
            return "close" not in tokens
        return "keep-alive" in tokens


def _parse_request_line(line: bytes) -> tuple[str, str, str]:
    try:
        text = line.decode("latin-1")
    except UnicodeDecodeError as exc:
        raise ParseError("request line is not valid text") from exc
    parts = text.split(" ")
    if len(parts) != 3:
        raise ParseError(f"malformed request line: {text!r}")
    method, target, version = parts
    if not method or not _TOKEN_RE.match(method):
        raise ParseError(f"invalid method: {method!r}")
    if not target or any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in target):
        raise ParseError(f"invalid request target: {target!r}")
    match = _VERSION_RE.match(version)
    if not match:
        raise ParseError(f"malformed HTTP version: {version!r}")
    major, minor = int(match.group(1)), int(match.group(2))
    if major != 1 or minor not in (0, 1):
        raise ParseError(
            f"unsupported HTTP version {version}",
            status=505,
            reason="HTTP Version Not Supported",
        )
    return method, target, version


def _read_headers(reader: SocketReader, max_header_bytes: int) -> Headers:
    headers = Headers()
    consumed = 0
    for _ in range(_MAX_HEADER_LINES + 1):
        line = reader.readline(max_header_bytes)
        if line is None:
            raise IncompleteMessage("connection closed inside the header block")
        consumed += len(line) + 2
        if consumed > max_header_bytes:
            raise ParseError(
                "header block too large",
                status=431,
                reason="Request Header Fields Too Large",
            )
        if line == b"":
            return headers
        if line[:1] in (b" ", b"\t"):
            raise ParseError("obsolete header line folding is not accepted")
        colon = line.find(b":")
        if colon <= 0:
            raise ParseError(f"malformed header line: {line[:80]!r}")
        name = line[:colon].decode("latin-1")
        if not _TOKEN_RE.match(name):
            raise ParseError(f"invalid header name: {name!r}")
        raw_value = line[colon + 1 :]
        if any(byte < 0x20 and byte != 0x09 for byte in raw_value) or 0x7F in raw_value:
            raise ParseError(f"invalid control character in header {name!r}")
        value = raw_value.decode("latin-1").strip(" \t")
        headers.add(name, value)
    raise ParseError(
        "too many header lines", status=431, reason="Request Header Fields Too Large"
    )


def _content_length(headers: Headers) -> int | None:
    values = headers.get_all("Content-Length")
    if not values:
        return None
    parsed: set[int] = set()
    for raw in values:
        for piece in raw.split(","):
            piece = piece.strip()
            if not piece or not piece.isdigit():
                raise ParseError(f"invalid Content-Length: {raw!r}")
            parsed.add(int(piece))
    if len(parsed) != 1:
        raise ParseError("conflicting Content-Length values")
    return parsed.pop()


def parse_request(
    reader: SocketReader,
    max_header_bytes: int = 65536,
    max_body_bytes: int = 16777216,
    on_continue: Callable[[], None] | None = None,
) -> HTTPRequest | None:
    """Parse one request; return ``None`` on clean EOF between requests."""
    line: bytes | None = None
    for _ in range(_MAX_LEADING_EMPTY_LINES + 1):
        line = reader.readline(max_header_bytes)
        if line is None:
            return None
        if line != b"":
            break
    else:
        raise ParseError("too many empty lines before the request line")
    if line == b"":
        raise ParseError("empty request line")

    method, target, version = _parse_request_line(line)
    headers = _read_headers(reader, max_header_bytes)

    if version == "HTTP/1.1" and not headers.get("Host"):
        raise ParseError("HTTP/1.1 request is missing the Host header")

    transfer_encoding = headers.get_all("Transfer-Encoding")
    content_length = _content_length(headers)
    if transfer_encoding and content_length is not None:
        raise ParseError("both Transfer-Encoding and Content-Length are present")

    expect = (headers.get("Expect") or "").lower()
    if "100-continue" in expect and on_continue is not None:
        on_continue()

    body = b""
    if transfer_encoding:
        codings = [
            token.strip().lower()
            for value in transfer_encoding
            for token in value.split(",")
            if token.strip()
        ]
        if not codings or codings[-1] != "chunked":
            raise ParseError(
                "unsupported Transfer-Encoding",
                status=501,
                reason="Not Implemented",
            )
        body = read_chunked_body(reader, max_body_bytes)
    elif content_length is not None:
        if content_length > max_body_bytes:
            raise ParseError(
                "request body too large", status=413, reason="Payload Too Large"
            )
        if content_length:
            body = reader.read_exact(content_length)

    return HTTPRequest(
        method=method, target=target, version=version, headers=headers, body=body
    )
