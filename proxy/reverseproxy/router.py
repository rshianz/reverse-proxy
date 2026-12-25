"""Domain and path routing engine."""

from __future__ import annotations

from .config import Route


def normalize_host(host: str) -> str:
    """Lower-case the host and remove an optional port and trailing dot."""
    text = (host or "").strip().lower()
    if text.startswith("["):  # IPv6 literal, e.g. [::1]:8080
        end = text.find("]")
        if end != -1:
            return text[: end + 1]
    if ":" in text:
        name, _, port = text.rpartition(":")
        if port.isdigit():
            text = name
    return text.rstrip(".")


def _domain_rank(route_domain: str, host: str) -> int | None:
    """Return 0 for an exact match, 1 for a wildcard match, None otherwise."""
    if route_domain == host:
        return 0
    if route_domain.startswith("*."):
        suffix = route_domain[1:]  # ".example"
        if host.endswith(suffix) and len(host) > len(suffix):
            return 1
    return None


def _path_matches(route_path: str, path: str) -> bool:
    if route_path == "/":
        return True
    base = route_path.rstrip("/")
    return path == base or path.startswith(base + "/")


class Router:
    def __init__(self, routes: tuple[Route, ...] | list[Route]) -> None:
        self._routes = list(routes)

    def match(self, host: str, path: str) -> Route | None:
        normalized_host = normalize_host(host)
        if not normalized_host:
            return None
        request_path = path or "/"
        if not request_path.startswith("/"):
            request_path = "/" + request_path
        best: Route | None = None
        best_key: tuple[int, int, int] | None = None
        for route in self._routes:
            rank = _domain_rank(route.domain, normalized_host)
            if rank is None:
                continue
            if not _path_matches(route.path, request_path):
                continue
            key = (rank, -len(route.path.rstrip("/")) if route.path != "/" else 0, route.order)
            if best_key is None or key < best_key:
                best_key = key
                best = route
        return best
