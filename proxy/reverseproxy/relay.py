"""Response relay: parses the backend response and streams it to the client."""

from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Callable

from .encoder import (
    encode_chunk,
    encode_last_chunk,
    encode_response_head,
    prepare_response_headers,
)
from .parser import (
    HTTPResponse,
    ParseError,
    SocketReader,
    parse_response_head,
)
from .parser.response import response_has_body

_COPY_BLOCK = 32768
_MAX_CHUNK_LINE = 1024
_MAX_TRAILER_LINES = 64


class RelayError(Exception):
    def __init__(self, message: str, headers_sent: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.headers_sent = headers_sent


@dataclass
class RelayResult:
    status: int
    reason: str
    bytes_sent: int
    keep_alive: bool


def _send(client_sock: socket.socket, data: bytes) -> None:
    try:
        client_sock.sendall(data)
    except OSError as exc:
        raise RelayError(f"client write failed: {exc}", headers_sent=True) from exc


def relay_response(
    backend_sock: socket.socket,
    client_sock: socket.socket,
    request_method: str,
    client_keep_alive: bool,
    max_header_bytes: int = 65536,
    on_head: Callable[[HTTPResponse], None] | None = None,
    request_id: str | None = None,
) -> RelayResult:
    """Relay one backend response to the client."""
    reader = SocketReader(backend_sock)

    # Skip informational responses (100 Continue, 102, 103) and relay the final one.
    while True:
        try:
            response = parse_response_head(reader, max_header_bytes)
        except ParseError as exc:
            raise RelayError(f"invalid backend response: {exc.message}") from exc
        if 100 <= response.status < 200 and response.status != 101:
            continue
        break

    if on_head is not None:
        on_head(response)

    has_body = response_has_body(request_method, response.status)
    if not has_body:
        framing = "none"
    elif response.chunked:
        framing = "chunked"
    elif response.content_length is not None:
        framing = "length"
    else:
        framing = "close"

    keep_alive = client_keep_alive and framing != "close"
    headers = prepare_response_headers(response, keep_alive, framing)
    if request_id:
        headers.set("X-Request-Id", request_id)
    head_bytes = encode_response_head(response, headers)
    _send(client_sock, head_bytes)
    bytes_sent = len(head_bytes)

    try:
        if framing == "length":
            remaining = response.content_length or 0
            while remaining > 0:
                data = reader.read_some(min(_COPY_BLOCK, remaining))
                if not data:
                    raise RelayError(
                        "backend closed before the full Content-Length body arrived",
                        headers_sent=True,
                    )
                _send(client_sock, data)
                bytes_sent += len(data)
                remaining -= len(data)
        elif framing == "chunked":
            while True:
                line = reader.readline(_MAX_CHUNK_LINE)
                if line is None:
                    raise RelayError("backend closed inside a chunked body", headers_sent=True)
                size_text = line.split(b";", 1)[0].strip()
                try:
                    size = int(size_text, 16)
                except ValueError as exc:
                    raise RelayError(
                        f"invalid chunk size from backend: {size_text!r}", headers_sent=True
                    ) from exc
                if size == 0:
                    for _ in range(_MAX_TRAILER_LINES):
                        trailer = reader.readline(_MAX_CHUNK_LINE)
                        if trailer is None:
                            raise RelayError(
                                "backend closed inside chunked trailers", headers_sent=True
                            )
                        if trailer == b"":
                            break
                    else:
                        raise RelayError("too many chunked trailers", headers_sent=True)
                    last = encode_last_chunk()
                    _send(client_sock, last)
                    bytes_sent += len(last)
                    break
                data = reader.read_exact(size)
                crlf = reader.read_exact(2)
                if crlf != b"\r\n":
                    raise RelayError("missing CRLF after chunk data", headers_sent=True)
                encoded = encode_chunk(data)
                _send(client_sock, encoded)
                bytes_sent += len(encoded)
        elif framing == "close":
            while True:
                data = reader.read_some(_COPY_BLOCK)
                if not data:
                    break
                _send(client_sock, data)
                bytes_sent += len(data)
    except ParseError as exc:
        raise RelayError(f"backend body error: {exc.message}", headers_sent=True) from exc
    except OSError as exc:
        raise RelayError(f"backend read failed: {exc}", headers_sent=True) from exc

    return RelayResult(
        status=response.status,
        reason=response.reason,
        bytes_sent=bytes_sent,
        keep_alive=keep_alive,
    )
