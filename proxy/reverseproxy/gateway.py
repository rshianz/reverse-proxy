"""Gateway: per-connection HTTP pipeline and TCP tunnel entry point."""

from __future__ import annotations

import math
import socket
import time

from .config import Config
from .encoder import encode_request, error_response, prepare_request
from .forwarder import ForwardError, Forwarder
from .loadbalancer import RoundRobinBalancer
from .logger import Logger, new_id
from .parser import ParseError, SocketReader, parse_request
from .ratelimiter import FixedWindowLimiter
from .relay import RelayError, relay_response
from .router import Router
from .tunnel import handle_tunnel


class Gateway:
    def __init__(
        self,
        config: Config,
        logger: Logger,
        router: Router,
        balancer: RoundRobinBalancer,
        limiter: FixedWindowLimiter,
        forwarder: Forwarder,
    ) -> None:
        self._config = config
        self._logger = logger
        self._router = router
        self._balancer = balancer
        self._limiter = limiter
        self._forwarder = forwarder

    def handle_http_connection(self, client_sock: socket.socket, client_addr: tuple[str, int]) -> None:
        client_ip = client_addr[0]
        reader = SocketReader(client_sock)
        requests_served = 0
        timeouts = self._config.timeouts
        limits = self._config.limits

        while True:
            try:
                client_sock.settimeout(timeouts.client_header)
                request = parse_request(
                    reader,
                    max_header_bytes=limits.max_header_bytes,
                    max_body_bytes=limits.max_body_bytes,
                    on_continue=lambda: client_sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n"),
                )
            except ParseError as exc:
                request_id = new_id()
                self._logger.log(
                    "client_error",
                    request_id=request_id,
                    client_ip=client_ip,
                    status=exc.status,
                    error=exc.message,
                )
                self._safe_send(
                    client_sock,
                    error_response(
                        exc.status,
                        exc.reason,
                        f"{exc.status} {exc.reason}\n{exc.message}\n",
                        request_id=request_id,
                        keep_alive=False,
                    ),
                )
                break
            except OSError:
                break

            if request is None:
                break

            request_id = new_id()
            started = time.monotonic()
            keep_alive = request.keep_alive
            self._logger.log(
                "request_received",
                request_id=request_id,
                client_ip=client_ip,
                method=request.method,
                target=request.target,
                host=request.host,
                version=request.version,
                connection_type="http",
            )

            allowed, retry_after = self._limiter.allow(client_ip)
            if not allowed:
                self._logger.log(
                    "rate_limited",
                    request_id=request_id,
                    client_ip=client_ip,
                    method=request.method,
                    target=request.target,
                    retry_after_s=round(retry_after, 3),
                )
                self._safe_send(
                    client_sock,
                    error_response(
                        429,
                        "Too Many Requests",
                        "429 Too Many Requests: rate limit exceeded, try again later\n",
                        request_id=request_id,
                        keep_alive=keep_alive,
                        extra_headers=[("Retry-After", str(max(1, math.ceil(retry_after))))],
                        head_only=request.method.upper() == "HEAD",
                    ),
                )
                if not keep_alive:
                    break
                continue

            route = self._router.match(request.host, request.path)
            if route is None:
                self._logger.log(
                    "route_not_found",
                    request_id=request_id,
                    client_ip=client_ip,
                    host=request.host,
                    path=request.path,
                )
                self._safe_send(
                    client_sock,
                    error_response(
                        404,
                        "Not Found",
                        f"404 Not Found: no route for host {request.host!r} path {request.path!r}\n",
                        request_id=request_id,
                        keep_alive=keep_alive,
                        head_only=request.method.upper() == "HEAD",
                    ),
                )
                if not keep_alive:
                    break
                continue

            self._logger.log(
                "route_selected",
                request_id=request_id,
                domain=route.domain,
                path=route.path,
                upstream_group=route.upstream_group,
            )

            server = self._balancer.pick(route.upstream_group)
            self._logger.log(
                "upstream_selected",
                request_id=request_id,
                upstream_group=route.upstream_group,
                upstream=server.authority,
            )

            prepared = prepare_request(request, server, client_ip, request_id)
            payload = encode_request(prepared)
            self._logger.log(
                "forwarded",
                request_id=request_id,
                upstream=server.authority,
                bytes_out=len(payload),
            )

            try:
                backend_sock = self._forwarder.forward(
                    server, payload, timeouts.backend_header
                )
            except ForwardError as exc:
                self._logger.log(
                    "forward_failed",
                    request_id=request_id,
                    upstream=server.authority,
                    error=str(exc),
                )
                self._safe_send(
                    client_sock,
                    error_response(
                        502,
                        "Bad Gateway",
                        "502 Bad Gateway: the destination server is unavailable\n",
                        request_id=request_id,
                        keep_alive=keep_alive,
                        head_only=request.method.upper() == "HEAD",
                    ),
                )
                if not keep_alive:
                    break
                continue

            try:
                def on_head(response) -> None:
                    self._logger.log(
                        "response_received",
                        request_id=request_id,
                        status=response.status,
                        upstream=server.authority,
                    )

                result = relay_response(
                    backend_sock,
                    client_sock,
                    request_method=request.method,
                    client_keep_alive=keep_alive,
                    max_header_bytes=limits.max_header_bytes,
                    on_head=on_head,
                    request_id=request_id,
                )
                requests_served += 1
                keep_alive = result.keep_alive
                self._logger.log(
                    "completed",
                    request_id=request_id,
                    client_ip=client_ip,
                    method=request.method,
                    target=request.target,
                    status=result.status,
                    upstream=server.authority,
                    bytes_out=result.bytes_sent,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    keep_alive=keep_alive,
                )
            except RelayError as exc:
                self._logger.log(
                    "relay_failed",
                    request_id=request_id,
                    upstream=server.authority,
                    error=exc.message,
                    headers_sent=exc.headers_sent,
                )
                if not exc.headers_sent:
                    self._safe_send(
                        client_sock,
                        error_response(
                            502,
                            "Bad Gateway",
                            "502 Bad Gateway: invalid response from the destination server\n",
                            request_id=request_id,
                            keep_alive=keep_alive,
                            head_only=request.method.upper() == "HEAD",
                        ),
                    )
                    if not keep_alive:
                        break
                    continue
                break
            finally:
                try:
                    backend_sock.close()
                except OSError:
                    pass

            if not keep_alive:
                break

        self._logger.log(
            "connection_closed",
            client_ip=client_ip,
            connection_type="http",
            requests=requests_served,
        )

    def handle_tcp_connection(self, client_sock: socket.socket, client_addr: tuple[str, int]) -> None:
        conn_id = new_id()
        handle_tunnel(
            client_sock,
            client_addr,
            self._config.ssh.destination,
            self._logger,
            self._config.timeouts,
            conn_id,
        )

    @staticmethod
    def _safe_send(sock: socket.socket, data: bytes) -> None:
        try:
            sock.sendall(data)
        except OSError:
            pass
