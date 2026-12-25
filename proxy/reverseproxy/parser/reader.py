"""Buffered reader over a raw TCP socket."""

from __future__ import annotations

import socket

from .errors import IncompleteMessage, ParseError


class SocketReader:
    def __init__(self, sock: socket.socket, chunk_size: int = 65536) -> None:
        self._sock = sock
        self._chunk_size = chunk_size
        self._buf = bytearray()
        self._eof = False

    def _fill(self) -> bool:
        """Read more bytes from the socket.  Return False on EOF."""
        if self._eof:
            return False
        try:
            data = self._sock.recv(self._chunk_size)
        except socket.timeout as exc:
            raise IncompleteMessage("timed out while reading from the peer") from exc
        except OSError as exc:
            raise IncompleteMessage(f"read error: {exc}") from exc
        if not data:
            self._eof = True
            return False
        self._buf.extend(data)
        return True

    def buffered(self) -> int:
        return len(self._buf)

    def readline(self, limit: int) -> bytes | None:
        """Read one line without its terminator; ``None`` on clean EOF."""
        while True:
            index = self._buf.find(b"\n")
            if index != -1:
                if index > limit:
                    raise ParseError("header line too long", status=431,
                                     reason="Request Header Fields Too Large")
                line = bytes(self._buf[:index])
                del self._buf[: index + 1]
                if line.endswith(b"\r"):
                    line = line[:-1]
                return line
            if len(self._buf) > limit:
                raise ParseError("header line too long", status=431,
                                 reason="Request Header Fields Too Large")
            if not self._fill():
                if not self._buf:
                    return None
                raise IncompleteMessage("connection closed in the middle of a line")

    def read_exact(self, count: int) -> bytes:
        """Read exactly *count* bytes or raise :class:`IncompleteMessage`."""
        if count < 0:
            raise ValueError("count must not be negative")
        while len(self._buf) < count:
            if not self._fill():
                raise IncompleteMessage(
                    f"connection closed after {len(self._buf)} of {count} body bytes"
                )
        data = bytes(self._buf[:count])
        del self._buf[:count]
        return data

    def read_some(self, max_bytes: int) -> bytes:
        """Return up to *max_bytes* bytes; empty bytes means EOF."""
        if max_bytes <= 0:
            return b""
        if not self._buf:
            if not self._fill():
                return b""
        take = min(max_bytes, len(self._buf))
        data = bytes(self._buf[:take])
        del self._buf[:take]
        return data

    def read_to_eof(self, max_bytes: int | None = None) -> bytes:
        """Read until EOF (used for close-delimited bodies and tests)."""
        chunks: list[bytes] = []
        total = 0
        while True:
            data = self.read_some(65536)
            if not data:
                break
            chunks.append(data)
            total += len(data)
            if max_bytes is not None and total > max_bytes:
                raise ParseError("body too large", status=413, reason="Payload Too Large")
        return b"".join(chunks)
