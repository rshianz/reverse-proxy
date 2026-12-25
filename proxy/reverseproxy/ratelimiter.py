"""Per-client-IP Fixed Window rate limiter.

The window for a client starts at that client's first request and lasts
``window_seconds``.  When the window expires the counter resets on the next
request.  Expired entries are purged periodically so the state map cannot grow
without bound.  All state is protected by one lock.
"""

from __future__ import annotations

import threading
import time
from typing import Callable


class FixedWindowLimiter:
    def __init__(
        self,
        requests: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        max_entries: int = 10000,
    ) -> None:
        if requests <= 0:
            raise ValueError("requests must be positive")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        self._requests = requests
        self._window = window_seconds
        self._clock = clock
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._state: dict[str, tuple[float, int]] = {}
        self._calls = 0

    @property
    def requests(self) -> int:
        return self._requests

    @property
    def window_seconds(self) -> float:
        return self._window

    def allow(self, client_ip: str) -> tuple[bool, float]:
        """Check and consume one request; return ``(allowed, retry_after)``."""
        now = self._clock()
        with self._lock:
            self._calls += 1
            if self._calls % 256 == 0 or len(self._state) >= self._max_entries:
                self._purge(now)
            entry = self._state.get(client_ip)
            if entry is None or now - entry[0] >= self._window:
                self._state[client_ip] = (now, 1)
                return True, 0.0
            window_start, count = entry
            if count >= self._requests:
                retry_after = self._window - (now - window_start)
                return False, max(0.0, retry_after)
            self._state[client_ip] = (window_start, count + 1)
            return True, 0.0

    def _purge(self, now: float) -> None:
        expired = [
            ip for ip, (start, _count) in self._state.items() if now - start >= self._window
        ]
        for ip in expired:
            del self._state[ip]

    def active_clients(self) -> int:
        with self._lock:
            return len(self._state)
