"""Raw TCP tunnel for SSH traffic."""

from __future__ import annotations

import socket
import threading
import time

from .config import ServerConfig, Timeouts
from .logger import Logger

_BLOCK = 32768


def _pipe(src: socket.socket, dst: socket.socket, counter: list[int]) -> None:
    try:
        while True:
            data = src.recv(_BLOCK)
            if not data:
                break
            dst.sendall(data)
            counter[0] += len(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def handle_tunnel(
    client_sock: socket.socket,
    client_addr: tuple[str, int],
    destination: ServerConfig,
    logger: Logger,
    timeouts: Timeouts,
    conn_id: str,
) -> None:
    """Connect to the configured TCP destination and relay bytes both ways."""
    client_ip = client_addr[0]
    started = time.monotonic()
    try:
        upstream = socket.create_connection(
            (destination.address, destination.port), timeout=timeouts.connect
        )
    except OSError as exc:
        logger.log(
            "tunnel_failed",
            conn_id=conn_id,
            client_ip=client_ip,
            destination=destination.authority,
            error=str(exc),
        )
        return

    try:
        upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    client_sock.settimeout(None)
    upstream.settimeout(None)
    logger.log(
        "tunnel_open",
        conn_id=conn_id,
        client_ip=client_ip,
        destination=destination.authority,
        connection_type="tcp",
    )

    to_server = [0]
    to_client = [0]
    first = threading.Thread(target=_pipe, args=(client_sock, upstream, to_server), daemon=True)
    second = threading.Thread(target=_pipe, args=(upstream, client_sock, to_client), daemon=True)
    first.start()
    second.start()
    first.join()
    second.join()

    try:
        upstream.close()
    except OSError:
        pass
    logger.log(
        "tunnel_closed",
        conn_id=conn_id,
        client_ip=client_ip,
        destination=destination.authority,
        bytes_client_to_server=to_server[0],
        bytes_server_to_client=to_client[0],
        duration_ms=int((time.monotonic() - started) * 1000),
    )
