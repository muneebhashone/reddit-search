"""Async fan-out for the `research` command and other multi-subreddit aggregators.

Uses httpx.AsyncClient with a bounded semaphore and a per-fetcher async rate
limiter so we never exceed Reddit's ~60 req/min (unauth) or ~100 req/min
(authed) cap regardless of fan-out width.

Honors the same AuthState as the sync client: bearer header, oauth.reddit.com
base when authed, tier-prefixed cache keys, 401 -> refresh + retry once.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
from typing import Any, Awaitable, Callable

import httpx

from reddit_search.cache import DEFAULT_TTL, TTL, RedditCache
from reddit_search.client import DEFAULT_HEADERS, USER_AGENT, rewrite_url_for_auth, tier_cache_key  # noqa: F401
from reddit_search.errors import (
    AuthError,
    NetworkError,
    NotFoundError,
    ParseError,
    RateLimitedError,
)
from reddit_search.oauth import AuthState, refresh_or_acquire


class AsyncRateLimiter:
    """Async equivalent of client.RateLimiter - at least min_interval+jitter
    between any two acquired calls."""

    def __init__(self, *, min_interval: float = 1.0, jitter: float = 0.6) -> None:
        self.min_interval = min_interval
        self.jitter = jitter
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = self.min_interval + random.uniform(0, self.jitter)
            wait_for = self._last + delay - now
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last = time.monotonic()


class AsyncRedditFetcher:
    """Async cache-aware fetcher used by the smart layers."""

    def __init__(
        self,
        *,
        cache: RedditCache | None,
        verbose: bool = False,
        max_concurrency: int = 5,
        timeout: float = 20.0,
        auth: AuthState | None = None,
    ) -> None:
        self.cache = cache
        self.verbose = verbose
        self.auth = auth or AuthState()
        self._sema = asyncio.Semaphore(max_concurrency)
        min_interval = 0.6 if self.auth.is_authed else 1.0
        self._limiter = AsyncRateLimiter(min_interval=min_interval, jitter=0.4)
        headers = dict(DEFAULT_HEADERS)
        auth_header = self.auth.authorization_header()
        if auth_header:
            headers["Authorization"] = auth_header
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=timeout,
            follow_redirects=True,
            http2=False,
        )

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        except Exception:
            pass

    async def __aenter__(self) -> "AsyncRedditFetcher":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        await self.aclose()

    async def fetch(self, url: str, ttl_key: str, *, ttl_seconds: int | None = None) -> Any:
        cache_key = tier_cache_key(url, self.auth.tier)
        if self.cache:
            hit = self.cache.get(cache_key)
            if hit is not None:
                self._vlog(f"cache hit ({self.auth.tier}, async): {url}")
                return hit

        send_url = rewrite_url_for_auth(url, authed=self.auth.is_authed)
        async with self._sema:
            await self._limiter.wait()
            body = await self._http_with_retry(send_url, method="GET")

        if self.cache:
            ttl = ttl_seconds if ttl_seconds is not None else TTL.get(ttl_key, DEFAULT_TTL)
            self.cache.set(cache_key, body, ttl=ttl)
        return body

    async def post_form(
        self,
        url: str,
        form: dict[str, Any],
        ttl_key: str | None = None,
        *,
        ttl_seconds: int | None = None,
    ) -> Any:
        form_key = hashlib.sha1(
            json.dumps(form, sort_keys=True).encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()[:16]
        cache_key = tier_cache_key(f"POST::{url}::{form_key}", self.auth.tier)
        if self.cache and ttl_key:
            hit = self.cache.get(cache_key)
            if hit is not None:
                self._vlog(f"cache hit ({self.auth.tier}, async): POST {url}")
                return hit

        send_url = rewrite_url_for_auth(url, authed=self.auth.is_authed)
        async with self._sema:
            await self._limiter.wait()
            body = await self._http_with_retry(send_url, method="POST", form=form)
        if self.cache and ttl_key:
            ttl = ttl_seconds if ttl_seconds is not None else TTL.get(ttl_key, DEFAULT_TTL)
            self.cache.set(cache_key, body, ttl=ttl)
        return body

    async def _maybe_refresh_on_401(self) -> bool:
        if self.auth.tier == "none":
            return False
        # Refresh-or-acquire is sync; safe to call from async context.
        try:
            new = refresh_or_acquire(self.auth, self.cache)
        except AuthError as e:
            self._vlog(f"async refresh failed: {e.message}")
            return False
        self.auth = new
        auth_header = new.authorization_header()
        if auth_header:
            self._client.headers["Authorization"] = auth_header
        return True

    async def _http_with_retry(
        self, url: str, *, method: str = "GET", form: dict[str, Any] | None = None
    ) -> Any:
        attempts = 4
        delay = 1.0
        for attempt in range(attempts):
            try:
                if method == "POST":
                    response = await self._client.post(url, data=form or {})
                else:
                    response = await self._client.get(url)
            except httpx.TimeoutException as e:
                raise NetworkError(
                    f"Request timed out: {e!s}",
                    hint="Retry; reduce --max-subs if persistent.",
                    url=url,
                ) from e
            except httpx.RequestError as e:
                raise NetworkError(
                    f"Network error: {e!s}",
                    hint="Check connectivity, then retry.",
                    url=url,
                ) from e

            status = response.status_code
            if status == 401 and attempt == 0 and await self._maybe_refresh_on_401():
                continue  # retry with new token
            if status == 429:
                self._vlog(f"429 rate limited (async); attempt {attempt + 1}/{attempts}")
                if attempt == attempts - 1:
                    raise RateLimitedError(
                        "Reddit rate limit hit after async retries.",
                        hint="Wait 30-60s. The CLI auto-throttles and caches.",
                        retry_after=60,
                    )
                await asyncio.sleep(delay + random.uniform(0, 0.5))
                delay = min(delay * 2, 8.0)
                continue
            if status == 401:
                raise AuthError(
                    "Reddit returned 401 after refresh attempt.",
                    hint=(
                        "Token rejected. Run `reddit-search auth logout` then "
                        "`reddit-search auth login`, or verify env vars."
                    ),
                    url=url,
                )
            if status == 403:
                raise RateLimitedError(
                    "Forbidden (403) - Reddit WAF blocked this request.",
                    hint="Wait and retry. Reduce concurrency.",
                    url=url,
                )
            if status == 404:
                raise NotFoundError(
                    "Resource not found (404).",
                    url=url,
                )
            if status >= 500:
                raise NetworkError(
                    f"Reddit returned {status}.",
                    url=url,
                    status=status,
                )
            if status >= 400:
                raise NetworkError(
                    f"Reddit returned {status}.",
                    url=url,
                    status=status,
                )
            try:
                return response.json()
            except ValueError as e:
                snippet = response.text[:120] if response.text else ""
                raise ParseError(
                    f"Reddit returned non-JSON: {e!s}",
                    url=url,
                    snippet=snippet,
                ) from e
        raise RateLimitedError("Retries exhausted.", retry_after=60)

    def _vlog(self, msg: str) -> None:
        if self.verbose:
            import sys

            sys.stderr.write(f"[reddit-search] {msg}\n")
            sys.stderr.flush()


async def gather_with_partial_failures(
    coros: list[Awaitable[Any]],
    *,
    error_handler: Callable[[BaseException], dict[str, Any]] | None = None,
) -> list[Any]:
    """Like asyncio.gather but turns exceptions into structured error dicts so
    one failing sub-fetch doesn't abort the whole research command."""
    results = await asyncio.gather(*coros, return_exceptions=True)
    out: list[Any] = []
    for r in results:
        if isinstance(r, BaseException):
            if error_handler:
                out.append(error_handler(r))
            else:
                out.append({"error": str(r)})
        else:
            out.append(r)
    return out
