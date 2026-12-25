"""Raw TCP listener."""

from __future__ import annotations

import socket


class Listener:
    def __init__(self, name: str, address: str, port: int, backlog: int = 512) -> None:
        self.name = name
        self.address = address
        self.port = port
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._sock.bind((address, port))
            self._sock.listen(backlog)
        except OSError:
            self._sock.close()
            raise
        self._sock.settimeout(0.5)
        self._closed = False

    def accept(self) -> socket.socket | None:
        """Accept one connection; return ``None`` on timeout or after close."""
        try:
            conn, _addr = self._sock.accept()
            return conn
        except socket.timeout:
            return None
        except OSError:
            return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass
