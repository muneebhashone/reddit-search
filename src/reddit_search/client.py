"""HTTP client for Reddit's public .json endpoints (and OAuth when configured).

Design:
- httpx.Client (sync) - the primitives use this directly.
- Realistic User-Agent (Reddit blocks generic UAs more aggressively).
- Jittered request pacing - Reddit pattern-matches on regular cadence even
  when under quota. Pacing is 1.0s for unauth, 0.6s when authed.
- Tenacity-based retry on 429 with exponential backoff (1s, 2s, 4s, 8s + jitter).
- Optional OAuth (AuthState): bearer header, base-URL rewrite to
  oauth.reddit.com, 401 -> refresh-token-and-retry-once.
- Cache integration: caller passes a TTL key; cache check happens before
  network. Cache keys are tier-prefixed so unauth and authed responses
  never alias.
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
    AuthError,
    NetworkError,
    NotFoundError,
    ParseError,
    RateLimitedError,
)
from reddit_search.oauth import AuthState, refresh_or_acquire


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
    """Process-local pacer. Ensures at least `min_interval` between any two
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


def rewrite_url_for_auth(url: str, *, authed: bool) -> str:
    """When authed, swap `old.reddit.com` / `www.reddit.com` for `oauth.reddit.com`.

    The URL builders always produce the old/www form so cache keys remain
    consistent regardless of auth tier (the tier is added separately).
    """
    if not authed:
        return url
    if "://old.reddit.com" in url:
        return url.replace("://old.reddit.com", "://oauth.reddit.com", 1)
    if "://www.reddit.com" in url:
        return url.replace("://www.reddit.com", "://oauth.reddit.com", 1)
    return url


def tier_cache_key(url: str, tier: str) -> str:
    """Cache key wrapper that includes the auth tier so unauth/authed
    responses never alias (they can differ in NSFW visibility, body
    truncation, etc.)."""
    return f"tier={tier}::{url}"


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
        auth: AuthState | None = None,
    ) -> None:
        self.cache = cache
        self.verbose = verbose
        self.auth = auth or AuthState()
        # Higher cadence when authed (100/min vs 60/min). The 0.6s floor + jitter
        # stays under Reddit's documented 100/min ceiling.
        min_interval = 0.6 if self.auth.is_authed else 1.0
        self._limiter = RateLimiter(min_interval=min_interval, jitter=0.4)
        headers = dict(DEFAULT_HEADERS)
        auth_header = self.auth.authorization_header()
        if auth_header:
            headers["Authorization"] = auth_header
        self._http = httpx.Client(
            headers=headers,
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
        """Cache-aware GET. Returns parsed JSON."""
        cache_key = tier_cache_key(url, self.auth.tier)
        if self.cache:
            hit = self.cache.get(cache_key)
            if hit is not None:
                self._vlog(f"cache hit ({self.auth.tier}): {url}")
                return hit

        self._vlog(f"GET ({self.auth.tier}) {url}")
        send_url = rewrite_url_for_auth(url, authed=self.auth.is_authed)
        try:
            body = self._fetch_with_retry(send_url)
        except _RateLimited429 as e:
            raise RateLimitedError(
                "Reddit rate limit hit after retries.",
                hint="Wait 30-60s and retry. The CLI auto-throttles and caches.",
                retry_after=60,
                url=send_url,
            ) from e
        if self.cache:
            ttl = ttl_seconds if ttl_seconds is not None else TTL.get(ttl_key, DEFAULT_TTL)
            self.cache.set(cache_key, body, ttl=ttl)
        return body

    def post_form(
        self,
        url: str,
        form: dict[str, Any],
        ttl_key: str | None = None,
        *,
        ttl_seconds: int | None = None,
    ) -> Any:
        """Cache-aware POST with form-encoded body. Used for /api/morechildren.

        Cache key includes a hash of the form body so different children
        batches don't collide.
        """
        import hashlib
        import json as _json

        form_key = hashlib.sha1(
            _json.dumps(form, sort_keys=True).encode("utf-8"),
            usedforsecurity=False,
        ).hexdigest()[:16]
        cache_key = tier_cache_key(f"POST::{url}::{form_key}", self.auth.tier)
        if self.cache and ttl_key:
            hit = self.cache.get(cache_key)
            if hit is not None:
                self._vlog(f"cache hit ({self.auth.tier}): POST {url}")
                return hit

        self._vlog(f"POST ({self.auth.tier}) {url}")
        send_url = rewrite_url_for_auth(url, authed=self.auth.is_authed)
        try:
            body = self._post_with_retry(send_url, form)
        except _RateLimited429 as e:
            raise RateLimitedError(
                "Reddit rate limit hit after retries.",
                hint="Wait 30-60s and retry. The CLI auto-throttles and caches.",
                retry_after=60,
                url=send_url,
            ) from e
        if self.cache and ttl_key:
            ttl = ttl_seconds if ttl_seconds is not None else TTL.get(ttl_key, DEFAULT_TTL)
            self.cache.set(cache_key, body, ttl=ttl)
        return body

    # ---- internals -----------------------------------------------------

    def _vlog(self, msg: str) -> None:
        if self.verbose:
            import sys

            sys.stderr.write(f"[reddit-search] {msg}\n")
            sys.stderr.flush()

    def _maybe_refresh_on_401(self, status: int) -> bool:
        """If status is 401 and we have refreshable creds, refresh and update
        the in-process httpx client's Authorization header. Returns True if
        a refresh happened (caller should retry once)."""
        if status != 401 or self.auth.tier == "none":
            return False
        try:
            new = refresh_or_acquire(self.auth, self.cache)
        except AuthError as e:
            self._vlog(f"refresh failed: {e.message}")
            return False
        self.auth = new
        auth_header = new.authorization_header()
        if auth_header:
            self._http.headers["Authorization"] = auth_header
        self._vlog(f"refreshed access token (tier={new.tier})")
        return True

    @retry(
        retry=retry_if_exception_type(_RateLimited429),
        wait=wait_exponential_jitter(initial=1, max=8, jitter=0.5),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _fetch_with_retry(self, url: str) -> Any:
        self._limiter.wait()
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

        # 401: try refresh + one retry on this fetch.
        if response.status_code == 401 and self._maybe_refresh_on_401(401):
            try:
                response = self._http.get(url)
            except httpx.RequestError as e:
                raise NetworkError(
                    f"Network error on post-refresh retry: {e!s}",
                    url=url,
                ) from e
        return self._handle_response(response, url)

    @retry(
        retry=retry_if_exception_type(_RateLimited429),
        wait=wait_exponential_jitter(initial=1, max=8, jitter=0.5),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _post_with_retry(self, url: str, form: dict[str, Any]) -> Any:
        self._limiter.wait()
        try:
            response = self._http.post(url, data=form)
        except httpx.TimeoutException as e:
            raise NetworkError(
                f"Request timed out: {e!s}",
                url=url,
            ) from e
        except httpx.RequestError as e:
            raise NetworkError(
                f"Network error: {e!s}",
                url=url,
            ) from e

        if response.status_code == 401 and self._maybe_refresh_on_401(401):
            try:
                response = self._http.post(url, data=form)
            except httpx.RequestError as e:
                raise NetworkError(
                    f"Network error on post-refresh retry: {e!s}",
                    url=url,
                ) from e
        return self._handle_response(response, url)

    def _handle_response(self, response: httpx.Response, url: str) -> Any:
        status = response.status_code
        if status == 429:
            retry_after = response.headers.get("Retry-After")
            self._vlog(f"429 rate limited; retry-after={retry_after}")
            raise _RateLimited429()
        if status == 401:
            raise AuthError(
                "Reddit returned 401 after refresh attempt.",
                hint=(
                    "Your token was rejected. Run `reddit-search auth logout` "
                    "then `reddit-search auth login` to re-auth, or verify "
                    "REDDIT_CLIENT_ID/SECRET."
                ),
                url=url,
            )
        if status == 403:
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
