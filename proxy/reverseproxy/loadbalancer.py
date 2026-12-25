"""Round-Robin load balancer."""

from __future__ import annotations

import threading

from .config import ServerConfig, UpstreamGroup


class UnknownGroupError(KeyError):
    pass


class RoundRobinBalancer:
    def __init__(self, upstreams: dict[str, UpstreamGroup]) -> None:
        self._servers: dict[str, tuple[ServerConfig, ...]] = {}
        self._counters: dict[str, int] = {}
        self._locks: dict[str, threading.Lock] = {}
        for name, group in upstreams.items():
            if group.policy != "round_robin":
                raise ValueError(f"unsupported load-balancing policy {group.policy!r}")
            if not group.servers:
                raise ValueError(f"upstream group {name!r} has no servers")
            self._servers[name] = tuple(group.servers)
            self._counters[name] = 0
            self._locks[name] = threading.Lock()

    def groups(self) -> list[str]:
        return list(self._servers)

    def pick(self, group_name: str) -> ServerConfig:
        """Select the next server of *group_name* in round-robin order."""
        if group_name not in self._servers:
            raise UnknownGroupError(group_name)
        servers = self._servers[group_name]
        with self._locks[group_name]:
            index = self._counters[group_name]
            self._counters[group_name] = (index + 1) % len(servers)
            return servers[index]
