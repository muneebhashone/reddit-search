"""HTTP client for Reddit's public .json endpoints.

Design:
- httpx.Client (sync) - the primitives use this directly.
- Realistic User-Agent (Reddit blocks generic UAs more aggressively).
- Jittered request pacing (300-900ms between requests) - Reddit pattern-matches
  on regular cadence even when under the 60 req/min quota.
- Tenacity-based retry on 429 with exponential backoff (1s, 2s, 4s, 8s + jitter).
- Cache integration: caller passes a TTL key; cache check happens before network.
- Errors normalized into RedditError subclasses.
"""

from __future__ import annotations

import random
import threading
import time
from typing import Any

import httpx
from tenacity import (
    RetryError,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from reddit_search import __version__
from reddit_search.cache import DEFAULT_TTL, TTL, RedditCache
from reddit_search.errors import (
    NetworkError,
    NotFoundError,
    ParseError,
    RateLimitedError,
)


USER_AGENT = (
    f"reddit-search/{__version__} (agent-research CLI; "
    f"+https://github.com/muneebhashone/reddit-search)"
)

# Realistic browser-ish accompanying headers help with Reddit's WAF.
DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
}


class _RateLimited429(Exception):
    """Internal: tenacity-retryable 429 marker."""


class RateLimiter:
    """Process-global pacer. Ensures at least `min_interval` between any two
    requests, with a jitter window added on top. Thread-safe."""

    def __init__(self, *, min_interval: float = 1.0, jitter: float = 0.6) -> None:
        self.min_interval = min_interval
        self.jitter = jitter
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self.min_interval + random.uniform(0, self.jitter)
            wait_for = self._last + delay - now
            if wait_for > 0:
                time.sleep(wait_for)
            self._last = time.monotonic()


# Module-level limiter so every RedditClient instance shares the same pacing.
_global_limiter = RateLimiter(min_interval=1.0, jitter=0.6)


class RedditClient:
    """Sync HTTP client. One instance per CLI invocation.

    Use `.fetch(url, ttl_key)` for cache-aware GET. The ttl_key looks up the
    cache TTL from `cache.TTL`. Pass `ttl_seconds=` to override.
    """

    def __init__(
        self,
        *,
        cache: RedditCache | None = None,
        verbose: bool = False,
        timeout: float = 20.0,
    ) -> None:
        self.cache = cache
        self.verbose = verbose
        self._http = httpx.Client(
            headers=DEFAULT_HEADERS,
            timeout=timeout,
            follow_redirects=True,
            http2=False,
        )

    def close(self) -> None:
        try:
            self._http.close()
        except Exception:
            pass
        if self.cache:
            self.cache.close()

    def __enter__(self) -> "RedditClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.close()

    # ---- cache + fetch -------------------------------------------------

    def fetch(self, url: str, ttl_key: str, *, ttl_seconds: int | None = None) -> Any:
        """Cache-aware GET. Returns parsed JSON.

        On cache miss, hits Reddit, retries on 429, parses JSON, stores it, returns.
        """
        if self.cache:
            hit = self.cache.get(url)
            if hit is not None:
                self._vlog(f"cache hit: {url}")
                return hit

        self._vlog(f"GET {url}")
        body = self._fetch_with_retry(url)
        if self.cache:
            ttl = ttl_seconds if ttl_seconds is not None else TTL.get(ttl_key, DEFAULT_TTL)
            self.cache.set(url, body, ttl=ttl)
        return body

    # ---- internals -----------------------------------------------------

    def _vlog(self, msg: str) -> None:
        if self.verbose:
            import sys

            sys.stderr.write(f"[reddit-search] {msg}\n")
            sys.stderr.flush()

    @retry(
        retry=retry_if_exception_type(_RateLimited429),
        wait=wait_exponential_jitter(initial=1, max=8, jitter=0.5),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _fetch_with_retry(self, url: str) -> Any:
        _global_limiter.wait()
        try:
            response = self._http.get(url)
        except httpx.TimeoutException as e:
            raise NetworkError(
                f"Request timed out: {e!s}",
                hint="Try again, or use --no-cache=false to leverage cached results.",
                url=url,
            ) from e
        except httpx.RequestError as e:
            raise NetworkError(
                f"Network error: {e!s}",
                hint="Check connectivity, then retry.",
                url=url,
            ) from e

        status = response.status_code
        if status == 429:
            retry_after = response.headers.get("Retry-After")
            self._vlog(f"429 rate limited; retry-after={retry_after}")
            raise _RateLimited429()
        if status == 403:
            # 403 is often a Cloudflare / WAF block when unauth'd.
            raise RateLimitedError(
                "Forbidden (403) - Reddit's WAF likely blocked this request.",
                hint="Wait a minute then retry. Reduce request rate if persistent.",
                url=url,
            )
        if status == 404:
            raise NotFoundError(
                "Resource not found (404).",
                hint="Check that the subreddit/post/user name is correct.",
                url=url,
            )
        if status >= 500:
            raise NetworkError(
                f"Reddit returned {status}.",
                hint="Reddit is having issues. Retry shortly.",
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
                f"Reddit returned non-JSON content: {e!s}",
                hint="Reddit may be serving an interstitial. Retry shortly.",
                url=url,
                snippet=snippet,
            ) from e


def call_with_retry_envelope(fn):  # noqa: ANN001
    """Decorator to wrap tenacity's RetryError back into a clean RateLimitedError."""

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except RetryError as e:
            raise RateLimitedError(
                "Reddit rate limit hit after retries.",
                hint="Wait 30-60s and retry. The CLI auto-throttles and caches.",
                retry_after=60,
            ) from e

    return wrapped
