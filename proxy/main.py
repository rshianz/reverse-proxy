#!/usr/bin/env python3
"""Entry point of the custom Python reverse proxy."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading

from reverseproxy.config import ConfigError, load_config
from reverseproxy.forwarder import Forwarder
from reverseproxy.gateway import Gateway
from reverseproxy.loadbalancer import RoundRobinBalancer
from reverseproxy.logger import Logger
from reverseproxy.ratelimiter import FixedWindowLimiter
from reverseproxy.receiver import Receiver
from reverseproxy.router import Router

DEFAULT_CONFIG = "/app/config/proxy.yaml"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Custom Python reverse proxy (Phase 1)")
    parser.add_argument(
        "-config",
        "--config",
        default=os.environ.get("CONFIG_PATH", DEFAULT_CONFIG),
        help="path to the YAML configuration file",
    )
    args = parser.parse_args(argv)
    config_path = args.config

    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        logger = Logger(config.logging.file, config.logging.also_stdout)
    except OSError as exc:
        print(f"cannot open log file {config.logging.file!r}: {exc}", file=sys.stderr)
        return 2

    router = Router(config.routes)
    balancer = RoundRobinBalancer(config.upstreams)
    limiter = FixedWindowLimiter(
        config.rate_limit.requests, config.rate_limit.window_seconds
    )
    forwarder = Forwarder(config.timeouts.connect)
    gateway = Gateway(config, logger, router, balancer, limiter, forwarder)
    receiver = Receiver(config, logger, gateway)

    try:
        receiver.start()
    except OSError as exc:
        print(f"cannot start listeners: {exc}", file=sys.stderr)
        logger.log("startup_failed", error=str(exc))
        logger.close()
        return 1

    stop_event = threading.Event()

    def _request_stop(signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)

    logger.log(
        "proxy_started",
        config=config_path,
        http_listen=f"{config.http_listener.address}:{config.http_listener.port}",
        ssh_listen=f"{config.ssh_listener.address}:{config.ssh_listener.port}",
        rate_limit=f"{config.rate_limit.requests}/{config.rate_limit.window_seconds:g}s",
        routes=len(config.routes),
        upstream_groups=len(config.upstreams),
    )
    print(
        f"reverse proxy listening: http={config.http_listener.address}:{config.http_listener.port} "
        f"ssh={config.ssh_listener.address}:{config.ssh_listener.port} "
        f"config={config_path}",
        flush=True,
    )

    while not stop_event.wait(0.5):
        pass

    logger.log("proxy_stopping")
    receiver.shutdown()
    logger.log("proxy_stopped")
    logger.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
