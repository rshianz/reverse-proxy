"""Parser error types."""

from __future__ import annotations


class ParseError(Exception):
    """A malformed or unacceptable HTTP message."""

    def __init__(self, message: str, status: int = 400, reason: str = "Bad Request") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.reason = reason


class IncompleteMessage(ParseError):
    """The peer closed the connection before a complete message arrived."""

    def __init__(self, message: str = "connection closed before the message was complete") -> None:
        super().__init__(message, status=400, reason="Bad Request")
