"""Receiver: owns the listeners and dispatches accepted connections."""

from __future__ import annotations

import socket
import threading

from .config import Config
from .gateway import Gateway
from .listener import Listener
from .logger import Logger


class Receiver:
    def __init__(self, config: Config, logger: Logger, gateway: Gateway) -> None:
        self._config = config
        self._logger = logger
        self._gateway = gateway
        self._semaphore = threading.BoundedSemaphore(config.limits.max_connections)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._threads: set[threading.Thread] = set()
        self._accept_threads: list[threading.Thread] = []
        self._listeners: list[tuple[Listener, object]] = []
        self._started = False

    def start(self) -> None:
        """Bind both listeners and start accepting connections."""
        if self._started:
            return
        http_listener = Listener(
            "http", self._config.http_listener.address, self._config.http_listener.port
        )
        try:
            ssh_listener = Listener(
                "ssh", self._config.ssh_listener.address, self._config.ssh_listener.port
            )
        except OSError:
            http_listener.close()
            raise
        self._listeners = [
            (http_listener, self._gateway.handle_http_connection),
            (ssh_listener, self._gateway.handle_tcp_connection),
        ]
        for listener, handler in self._listeners:
            thread = threading.Thread(
                target=self._accept_loop,
                args=(listener, handler),
                name=f"accept-{listener.name}",
                daemon=True,
            )
            self._accept_threads.append(thread)
            thread.start()
        self._started = True

    def _accept_loop(self, listener: Listener, handler) -> None:
        while not self._stop.is_set():
            conn = listener.accept()
            if conn is None:
                continue
            if not self._semaphore.acquire(blocking=False):
                self._logger.log(
                    "connection_rejected",
                    listener=listener.name,
                    reason="max_connections reached",
                )
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            thread = threading.Thread(
                target=self._run_connection,
                args=(handler, conn),
                daemon=True,
            )
            with self._lock:
                self._threads.add(thread)
            thread.start()

    def _run_connection(self, handler, conn: socket.socket) -> None:
        try:
            try:
                peer = conn.getpeername()
                addr = (peer[0], peer[1])
            except OSError:
                addr = ("unknown", 0)
            handler(conn, addr)
        except Exception as exc:  # never let one connection kill the proxy
            self._logger.log(
                "handler_error",
                client_ip=addr[0] if isinstance(addr, tuple) else "unknown",
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            try:
                conn.close()
            except OSError:
                pass
            self._semaphore.release()
            with self._lock:
                self._threads.discard(threading.current_thread())

    def active_connections(self) -> int:
        with self._lock:
            return len(self._threads)

    def shutdown(self) -> None:
        """Stop accepting and wait for active connections to finish."""
        self._stop.set()
        for listener, _handler in self._listeners:
            listener.close()
        for thread in self._accept_threads:
            thread.join(timeout=2.0)
        deadline = self._config.timeouts.shutdown
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            remaining = max(0.0, deadline)
            thread.join(timeout=remaining)
        self._listeners = []
        self._accept_threads = []
        self._started = False
