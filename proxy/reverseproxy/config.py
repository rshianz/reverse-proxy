"""Configuration loading and validation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml


class ConfigError(Exception):
    """Raised when the configuration file is missing, malformed or invalid."""


@dataclass(frozen=True)
class ListenerConfig:
    address: str
    port: int


@dataclass(frozen=True)
class ServerConfig:
    address: str
    port: int

    @property
    def authority(self) -> str:
        return f"{self.address}:{self.port}"


@dataclass(frozen=True)
class UpstreamGroup:
    name: str
    policy: str
    servers: tuple[ServerConfig, ...]


@dataclass(frozen=True)
class Route:
    domain: str
    path: str
    upstream_group: str
    order: int = 0


@dataclass(frozen=True)
class SSHConfig:
    destination: ServerConfig


@dataclass(frozen=True)
class RateLimitConfig:
    algorithm: str
    requests: int
    window_seconds: float


@dataclass(frozen=True)
class LoggingConfig:
    file: str
    also_stdout: bool = False


@dataclass(frozen=True)
class Timeouts:
    connect: float = 5.0
    client_header: float = 15.0
    backend_header: float = 30.0
    idle: float = 60.0
    shutdown: float = 10.0


@dataclass(frozen=True)
class Limits:
    max_header_bytes: int = 65536
    max_body_bytes: int = 16777216
    max_connections: int = 512


@dataclass(frozen=True)
class Config:
    http_listener: ListenerConfig
    ssh_listener: ListenerConfig
    routes: tuple[Route, ...]
    upstreams: dict[str, UpstreamGroup]
    ssh: SSHConfig
    rate_limit: RateLimitConfig
    logging: LoggingConfig
    timeouts: Timeouts = field(default_factory=Timeouts)
    limits: Limits = field(default_factory=Limits)


_ADDRESS_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
_DOMAIN_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
_DURATION_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)(ms|s|m|h)$")


def parse_duration(value: Any, field_name: str) -> float:
    """Parse a duration such as ``"1m"``, ``"5s"``, ``"500ms"`` or a number."""
    if isinstance(value, bool):
        raise ConfigError(f"{field_name}: invalid duration {value!r}")
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str):
        text = value.strip()
        match = _DURATION_RE.match(text)
        if not match:
            raise ConfigError(
                f"{field_name}: invalid duration {value!r} (use e.g. '500ms', '5s', '1m', '1h')"
            )
        amount = float(match.group(1))
        unit = match.group(2)
        seconds = amount * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    else:
        raise ConfigError(f"{field_name}: invalid duration {value!r}")
    if seconds <= 0:
        raise ConfigError(f"{field_name}: duration must be positive, got {value!r}")
    return seconds


def _require_mapping(value: Any, field_name: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{field_name}: expected a mapping")
    return value


def _require_address(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{field_name}: address is required")
    text = value.strip()
    if not _ADDRESS_RE.match(text):
        raise ConfigError(f"{field_name}: invalid address {value!r}")
    return text


def _require_port(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field_name}: port must be an integer, got {value!r}")
    if not 1 <= value <= 65535:
        raise ConfigError(f"{field_name}: port must be between 1 and 65535, got {value}")
    return value


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field_name}: must be an integer, got {value!r}")
    if value <= 0:
        raise ConfigError(f"{field_name}: must be greater than zero, got {value}")
    return value


def _parse_listener(raw: Any, field_name: str) -> ListenerConfig:
    section = _require_mapping(raw, field_name)
    if "address" not in section:
        raise ConfigError(f"{field_name}.address: required")
    if "port" not in section:
        raise ConfigError(f"{field_name}.port: required")
    return ListenerConfig(
        address=_require_address(section["address"], f"{field_name}.address"),
        port=_require_port(section["port"], f"{field_name}.port"),
    )


def _parse_server(raw: Any, field_name: str) -> ServerConfig:
    section = _require_mapping(raw, field_name)
    if "address" not in section:
        raise ConfigError(f"{field_name}.address: required")
    if "port" not in section:
        raise ConfigError(f"{field_name}.port: required")
    return ServerConfig(
        address=_require_address(section["address"], f"{field_name}.address"),
        port=_require_port(section["port"], f"{field_name}.port"),
    )


def parse_config(data: Any) -> Config:
    """Validate a decoded YAML document and return a :class:`Config`."""
    root = _require_mapping(data, "config")

    listeners = _require_mapping(root.get("listeners"), "listeners")
    if "http" not in listeners:
        raise ConfigError("listeners.http: required")
    if "ssh" not in listeners:
        raise ConfigError("listeners.ssh: required")
    http_listener = _parse_listener(listeners["http"], "listeners.http")
    ssh_listener = _parse_listener(listeners["ssh"], "listeners.ssh")
    if http_listener.port == ssh_listener.port:
        raise ConfigError("listeners.http.port and listeners.ssh.port must differ")

    raw_upstreams = _require_mapping(root.get("upstreams"), "upstreams")
    if not raw_upstreams:
        raise ConfigError("upstreams: at least one upstream group is required")
    upstreams: dict[str, UpstreamGroup] = {}
    for name, raw_group in raw_upstreams.items():
        if not isinstance(name, str) or not name.strip():
            raise ConfigError("upstreams: group names must be non-empty strings")
        group = _require_mapping(raw_group, f"upstreams.{name}")
        policy = group.get("policy")
        if policy != "round_robin":
            raise ConfigError(
                f"upstreams.{name}.policy: unsupported policy {policy!r} "
                "(supported: 'round_robin')"
            )
        raw_servers = group.get("servers")
        if not isinstance(raw_servers, list) or not raw_servers:
            raise ConfigError(f"upstreams.{name}.servers: at least one server is required")
        servers = tuple(
            _parse_server(item, f"upstreams.{name}.servers[{idx}]")
            for idx, item in enumerate(raw_servers)
        )
        upstreams[name] = UpstreamGroup(name=name, policy=policy, servers=servers)

    http_section = _require_mapping(root.get("http"), "http")
    raw_routes = http_section.get("routes")
    if not isinstance(raw_routes, list) or not raw_routes:
        raise ConfigError("http.routes: at least one route is required")
    routes: list[Route] = []
    for idx, raw_route in enumerate(raw_routes):
        where = f"http.routes[{idx}]"
        route = _require_mapping(raw_route, where)
        domain = route.get("domain")
        if not isinstance(domain, str) or not domain.strip():
            raise ConfigError(f"{where}.domain: required")
        domain = domain.strip().lower()
        if not _DOMAIN_RE.match(domain):
            raise ConfigError(f"{where}.domain: invalid domain {domain!r}")
        path = route.get("path")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ConfigError(f"{where}.path: must start with '/', got {path!r}")
        group = route.get("upstream_group")
        if not isinstance(group, str) or group not in upstreams:
            raise ConfigError(
                f"{where}.upstream_group: {group!r} is not a defined upstream group"
            )
        routes.append(Route(domain=domain, path=path, upstream_group=group, order=idx))

    ssh_section = _require_mapping(root.get("ssh"), "ssh")
    if "destination" not in ssh_section:
        raise ConfigError("ssh.destination: required")
    ssh_destination = _parse_server(ssh_section["destination"], "ssh.destination")

    rl = _require_mapping(root.get("rate_limit"), "rate_limit")
    algorithm = rl.get("algorithm")
    if algorithm != "fixed_window":
        raise ConfigError(
            f"rate_limit.algorithm: unsupported algorithm {algorithm!r} "
            "(supported: 'fixed_window')"
        )
    if "requests" not in rl:
        raise ConfigError("rate_limit.requests: required")
    requests = _require_positive_int(rl["requests"], "rate_limit.requests")
    if "window" not in rl:
        raise ConfigError("rate_limit.window: required")
    window_seconds = parse_duration(rl["window"], "rate_limit.window")
    rate_limit = RateLimitConfig(
        algorithm=algorithm, requests=requests, window_seconds=window_seconds
    )

    log_section = _require_mapping(root.get("logging"), "logging")
    log_file = log_section.get("file")
    if not isinstance(log_file, str) or not log_file.strip():
        raise ConfigError("logging.file: required")
    logging_cfg = LoggingConfig(
        file=log_file.strip(), also_stdout=bool(log_section.get("also_stdout", False))
    )

    raw_timeouts = root.get("timeouts") or {}
    _require_mapping(raw_timeouts, "timeouts")
    timeouts = Timeouts(
        connect=parse_duration(raw_timeouts.get("connect", "5s"), "timeouts.connect"),
        client_header=parse_duration(
            raw_timeouts.get("client_header", "15s"), "timeouts.client_header"
        ),
        backend_header=parse_duration(
            raw_timeouts.get("backend_header", "30s"), "timeouts.backend_header"
        ),
        idle=parse_duration(raw_timeouts.get("idle", "60s"), "timeouts.idle"),
        shutdown=parse_duration(raw_timeouts.get("shutdown", "10s"), "timeouts.shutdown"),
    )

    raw_limits = root.get("limits") or {}
    _require_mapping(raw_limits, "limits")
    limits = Limits(
        max_header_bytes=_require_positive_int(
            raw_limits.get("max_header_bytes", 65536), "limits.max_header_bytes"
        ),
        max_body_bytes=_require_positive_int(
            raw_limits.get("max_body_bytes", 16777216), "limits.max_body_bytes"
        ),
        max_connections=_require_positive_int(
            raw_limits.get("max_connections", 512), "limits.max_connections"
        ),
    )

    return Config(
        http_listener=http_listener,
        ssh_listener=ssh_listener,
        routes=tuple(routes),
        upstreams=upstreams,
        ssh=SSHConfig(destination=ssh_destination),
        rate_limit=rate_limit,
        logging=logging_cfg,
        timeouts=timeouts,
        limits=limits,
    )


def load_config(path: str) -> Config:
    """Read, decode and validate the YAML configuration file at *path*."""
    if not path:
        raise ConfigError("configuration path is empty")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        raise ConfigError(f"cannot read configuration file {path!r}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {path!r}: {exc}") from exc
    if data is None:
        raise ConfigError(f"configuration file {path!r} is empty")
    return parse_config(data)
