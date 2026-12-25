"""Chunked transfer-coding decoder (RFC 9112 section 7.1)."""

from __future__ import annotations

from .errors import ParseError
from .reader import SocketReader

_MAX_CHUNK_LINE = 1024
_MAX_TRAILER_LINES = 64


def read_chunked_body(reader: SocketReader, max_bytes: int) -> bytes:
    """Decode a complete chunked body into memory, enforcing *max_bytes*."""
    chunks: list[bytes] = []
    total = 0
    while True:
        line = reader.readline(_MAX_CHUNK_LINE)
        if line is None:
            raise ParseError("unexpected EOF in chunked body")
        size_text = line.split(b";", 1)[0].strip()
        if not size_text:
            raise ParseError("empty chunk size line")
        try:
            size = int(size_text, 16)
        except ValueError as exc:
            raise ParseError(f"invalid chunk size {size_text!r}") from exc
        if size < 0:
            raise ParseError("negative chunk size")
        if size == 0:
            # Consume optional trailers up to the terminating empty line.
            for _ in range(_MAX_TRAILER_LINES):
                trailer = reader.readline(_MAX_CHUNK_LINE)
                if trailer is None:
                    raise ParseError("unexpected EOF in chunked trailers")
                if trailer == b"":
                    return b"".join(chunks)
            raise ParseError("too many chunked trailer lines")
        total += size
        if total > max_bytes:
            raise ParseError("request body too large", status=413, reason="Payload Too Large")
        data = reader.read_exact(size)
        crlf = reader.read_exact(2)
        if crlf != b"\r\n":
            raise ParseError("missing CRLF after chunk data")
        chunks.append(data)
