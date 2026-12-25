"""HTTP encoder and header rewriter (RFC 9110 section 7.6.1)."""

from __future__ import annotations

from .config import ServerConfig
from .parser import Headers, HTTPRequest, HTTPResponse

# Standard hop-by-hop fields (RFC 9110 section 7.6.1 and RFC 2616 section 13.5.1).
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def connection_tokens(headers: Headers) -> set[str]:
    """Return the lower-cased field names nominated by all Connection headers."""
    tokens: set[str] = set()
    for value in headers.get_all("Connection"):
        for token in value.split(","):
            name = token.strip().lower()
            if name:
                tokens.add(name)
    return tokens


def strip_hop_by_hop(headers: Headers) -> Headers:
    """Return a copy of *headers* without hop-by-hop and Connection-nominated fields."""
    nominated = connection_tokens(headers)
    result = Headers()
    for name, value in headers.items():
        lowered = name.lower()
        if lowered in HOP_BY_HOP or lowered in nominated:
            continue
        result.add(name, value)
    return result


def prepare_request(
    request: HTTPRequest,
    upstream: ServerConfig,
    client_ip: str,
    request_id: str,
) -> HTTPRequest:
    """Build the request that is sent to *upstream*."""
    headers = strip_hop_by_hop(request.headers)

    # Host is rewritten to the upstream; the original is kept in X-Forwarded-Host.
    original_host = request.host
    headers.set("Host", upstream.authority)
    if original_host:
        headers.set("X-Forwarded-Host", original_host)
    headers.set("X-Forwarded-Proto", "http")

    # Append the real connection IP to any existing forwarding chain.
    existing = [
        value.strip()
        for value in headers.get_all("X-Forwarded-For")
        if value.strip()
    ]
    existing.append(client_ip)
    headers.set("X-Forwarded-For", ", ".join(existing))

    headers.set("X-Request-Id", request_id)

    # No Connection header is added: RFC 9110 section 7.6.1 strips all connection-specific fields.

    # Body framing: the body is already decoded, so send an exact length.
    body = request.body
    if body or request.headers.has("Content-Length") or request.method.upper() in (
        "POST",
        "PUT",
        "PATCH",
    ):
        headers.set("Content-Length", str(len(body)))
    else:
        headers.remove("Content-Length")

    return HTTPRequest(
        method=request.method,
        target=request.target,
        version="HTTP/1.1",
        headers=headers,
        body=body,
    )


def encode_request(request: HTTPRequest) -> bytes:
    """Serialize a request to HTTP/1.1 wire bytes."""
    lines = [f"{request.method} {request.target} HTTP/1.1"]
    for name, value in request.headers.items():
        lines.append(f"{name}: {value}")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    return head + request.body


def prepare_response_headers(
    response: HTTPResponse,
    keep_alive: bool,
    framing: str,
) -> Headers:
    """Rewrite response headers for the client.

    *framing* is one of ``none``, ``length``, ``chunked`` or ``close``.
    """
    headers = strip_hop_by_hop(response.headers)
    if framing == "close":
        keep_alive = False
    if framing == "chunked":
        headers.remove("Content-Length")
        headers.set("Transfer-Encoding", "chunked")
    elif framing == "close":
        headers.remove("Content-Length")
    headers.set("Connection", "keep-alive" if keep_alive else "close")
    return headers


def encode_response_head(response: HTTPResponse, headers: Headers) -> bytes:
    """Serialize the status line and headers of a response."""
    reason = response.reason or ""
    status_line = f"HTTP/1.1 {response.status} {reason}".rstrip()
    lines = [status_line]
    for name, value in headers.items():
        lines.append(f"{name}: {value}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def encode_chunk(data: bytes) -> bytes:
    """Encode one chunk of a chunked body."""
    return f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"


def encode_last_chunk() -> bytes:
    return b"0\r\n\r\n"


def error_response(
    status: int,
    reason: str,
    body: str,
    request_id: str | None = None,
    keep_alive: bool = False,
    extra_headers: list[tuple[str, str]] | None = None,
    head_only: bool = False,
) -> bytes:
    """Build a complete proxy-generated error response."""

    payload = body.encode("utf-8")
    headers = Headers()
    headers.add("Content-Type", "text/plain; charset=utf-8")
    headers.add("Content-Length", str(len(payload)))
    headers.add("Connection", "keep-alive" if keep_alive else "close")
    if request_id:
        headers.add("X-Request-Id", request_id)
    for name, value in extra_headers or []:
        headers.add(name, value)
    lines = [f"HTTP/1.1 {status} {reason}"]
    for name, value in headers.items():
        lines.append(f"{name}: {value}")
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    return head if head_only else head + payload
