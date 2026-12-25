"""Forwarder: opens the outbound TCP connection and sends the encoded request."""

from __future__ import annotations

import socket

from .config import ServerConfig


class ForwardError(Exception):
    """The destination could not be reached or the request could not be sent."""


class Forwarder:
    def __init__(self, connect_timeout: float = 5.0) -> None:
        self._connect_timeout = connect_timeout

    def connect(self, server: ServerConfig, timeout: float | None = None) -> socket.socket:
        try:
            sock = socket.create_connection(
                (server.address, server.port),
                timeout=timeout if timeout is not None else self._connect_timeout,
            )
        except OSError as exc:
            raise ForwardError(f"connect to {server.authority} failed: {exc}") from exc
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        return sock

    def forward(
        self,
        server: ServerConfig,
        payload: bytes,
        backend_header_timeout: float = 30.0,
    ) -> socket.socket:
        """Connect to *server*, send *payload* and return the socket for the response."""
        sock = self.connect(server)
        try:
            sock.settimeout(self._connect_timeout)
            sock.sendall(payload)
            sock.settimeout(backend_header_timeout)
        except OSError as exc:
            try:
                sock.close()
            except OSError:
                pass
            raise ForwardError(f"send to {server.authority} failed: {exc}") from exc
        return sock
