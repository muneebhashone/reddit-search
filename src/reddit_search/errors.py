"""Structured errors used across the CLI.

Each error has a stable `type` string (emitted to the caller as JSON) and a
default exit code. Commands catch these at their boundary and let output.py
render them.
"""

from __future__ import annotations


class RedditError(Exception):
    type: str = "unknown"
    exit_code: int = 1

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        **extras: object,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.extras: dict[str, object] = dict(extras)

    def envelope(self) -> dict[str, object]:
        body: dict[str, object] = {"type": self.type, "message": self.message}
        if self.hint:
            body["hint"] = self.hint
        body.update(self.extras)
        return {"error": body}


class BadRequestError(RedditError):
    type = "bad_request"
    exit_code = 1


class RateLimitedError(RedditError):
    type = "rate_limited"
    exit_code = 2


class NotFoundError(RedditError):
    type = "not_found"
    exit_code = 3


class NetworkError(RedditError):
    type = "network"
    exit_code = 4


class ParseError(RedditError):
    type = "parse"
    exit_code = 5


class CacheError(RedditError):
    type = "cache"
    exit_code = 6


class AuthError(RedditError):
    type = "auth"
    exit_code = 7
