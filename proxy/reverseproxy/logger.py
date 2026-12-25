"""Persistent, thread-safe, request-correlated logging."""

from __future__ import annotations

import datetime
import secrets
import sys
import threading
from typing import Any


def new_id() -> str:
    """Return a short random identifier (16 hex characters)."""
    return secrets.token_hex(8)


def _quote(value: Any) -> str:
    text = str(value)
    if text == "" or any(ch.isspace() or ch in '"=' for ch in text):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return text


class Logger:
    """Append-only line logger protected by a lock."""

    def __init__(self, path: str, also_stdout: bool = False) -> None:
        self._path = path
        self._also_stdout = also_stdout
        self._lock = threading.Lock()
        self._closed = False
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if parent:
            import os

            os.makedirs(parent, exist_ok=True)
        self._handle = open(path, "a", encoding="utf-8", buffering=1)

    @property
    def path(self) -> str:
        return self._path

    def log(self, event: str, **fields: Any) -> None:
        timestamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        parts = [f"ts={timestamp}", f"event={event}"]
        for key, value in fields.items():
            if value is None:
                continue
            parts.append(f"{key}={_quote(value)}")
        line = " ".join(parts)
        with self._lock:
            if self._closed:
                return
            self._handle.write(line + "\n")
            self._handle.flush()
            if self._also_stdout:
                try:
                    sys.stdout.write(line + "\n")
                    sys.stdout.flush()
                except (OSError, ValueError):
                    pass

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    self._handle.close()
                except OSError:
                    pass
