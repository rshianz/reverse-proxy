"""HTTP/1.1 response parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .chunked import read_chunked_body
from .errors import IncompleteMessage, ParseError
from .message import Headers
from .reader import SocketReader

_STATUS_RE = re.compile(r"^HTTP/([0-9])\.([0-9]) ([0-9]{3})(?: (.*))?$")
_MAX_HEADER_LINES = 256


@dataclass
class HTTPResponse:
    version: str
    status: int
    reason: str
    headers: Headers = field(default_factory=Headers)
    body: bytes = b""

    @property
    def chunked(self) -> bool:
        codings = [
            token.strip().lower()
            for value in self.headers.get_all("Transfer-Encoding")
            for token in value.split(",")
            if token.strip()
        ]
        return bool(codings) and codings[-1] == "chunked"

    @property
    def content_length(self) -> int | None:
        values = self.headers.get_all("Content-Length")
        if not values:
            return None
        parsed: set[int] = set()
        for raw in values:
            for piece in raw.split(","):
                piece = piece.strip()
                if not piece or not piece.isdigit():
                    raise ParseError(f"invalid response Content-Length: {raw!r}")
                parsed.add(int(piece))
        if len(parsed) != 1:
            raise ParseError("conflicting response Content-Length values")
        return parsed.pop()


def _read_headers(reader: SocketReader, max_header_bytes: int) -> Headers:
    headers = Headers()
    consumed = 0
    for _ in range(_MAX_HEADER_LINES + 1):
        line = reader.readline(max_header_bytes)
        if line is None:
            raise IncompleteMessage("connection closed inside the response headers")
        consumed += len(line) + 2
        if consumed > max_header_bytes:
            raise ParseError(
                "response header block too large",
                status=502,
                reason="Bad Gateway",
            )
        if line == b"":
            return headers
        if line[:1] in (b" ", b"\t"):
            raise ParseError("obsolete response header folding is not accepted", status=502,
                             reason="Bad Gateway")
        colon = line.find(b":")
        if colon <= 0:
            raise ParseError(f"malformed response header line: {line[:80]!r}", status=502,
                             reason="Bad Gateway")
        name = line[:colon].decode("latin-1")
        value = line[colon + 1 :].decode("latin-1").strip(" \t")
        headers.add(name, value)
    raise ParseError("too many response header lines", status=502, reason="Bad Gateway")


def parse_response_head(reader: SocketReader, max_header_bytes: int = 65536) -> HTTPResponse:
    """Parse the status line and headers of one response."""
    line = reader.readline(max_header_bytes)
    if line is None:
        raise IncompleteMessage("backend closed the connection before sending a response")
    try:
        text = line.decode("latin-1")
    except UnicodeDecodeError as exc:
        raise ParseError("status line is not valid text", status=502, reason="Bad Gateway") from exc
    match = _STATUS_RE.match(text)
    if not match:
        raise ParseError(f"malformed status line: {text!r}", status=502, reason="Bad Gateway")
    major, minor = int(match.group(1)), int(match.group(2))
    if major != 1:
        raise ParseError(f"unsupported response version: {text!r}", status=502, reason="Bad Gateway")
    status = int(match.group(3))
    reason = match.group(4) or ""
    headers = _read_headers(reader, max_header_bytes)
    return HTTPResponse(version=f"HTTP/{major}.{minor}", status=status, reason=reason, headers=headers)


def response_has_body(request_method: str, status: int) -> bool:
    """RFC 9112 section 6.3: HEAD, 1xx, 204 and 304 responses carry no body."""
    if request_method.upper() == "HEAD":
        return False
    if 100 <= status < 200 or status in (204, 304):
        return False
    return True


def parse_response(
    reader: SocketReader,
    request_method: str = "GET",
    max_header_bytes: int = 65536,
    max_body_bytes: int = 16777216,
) -> HTTPResponse:
    """Parse a complete response, including its body (for tests and tools)."""
    response = parse_response_head(reader, max_header_bytes)
    if not response_has_body(request_method, response.status):
        return response
    if response.chunked:
        response.body = read_chunked_body(reader, max_body_bytes)
    elif response.content_length is not None:
        length = response.content_length
        if length > max_body_bytes:
            raise ParseError("response body too large", status=502, reason="Bad Gateway")
        response.body = reader.read_exact(length)
    else:
        response.body = reader.read_to_eof(max_body_bytes)
    return response
