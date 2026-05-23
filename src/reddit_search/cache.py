"""On-disk cache wrapper around diskcache, with per-command TTL defaults.

Cache key = SHA1 of the full URL (which already includes sorted query params
in the canonical form built by endpoints.py). Values are stored as JSON-encoded
bytes; we wrap them so cached payloads round-trip cleanly.

TTL profiles below match the plan; per-call overrides are possible via the
`ttl=` parameter passed through the client layer.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import diskcache


# Per-endpoint TTL profile in seconds. Picked by the client when calling .get().
TTL: dict[str, int] = {
    "subreddit.hot": 300,             # 5 min
    "subreddit.rising": 180,          # 3 min
    "subreddit.new": 60,              # 1 min
    "subreddit.top": 1800,            # 30 min
    "subreddit.controversial": 1800,  # 30 min
    "subreddit.about": 86400,         # 24 h
    "post": 3600,                     # 1 h
    "comments": 3600,                 # 1 h
    "user.about": 3600,               # 1 h
    "user.listing": 1800,             # 30 min
    "search": 600,                    # 10 min
    "subreddits.search": 86400,       # 24 h
    "trending.subreddits": 3600,      # 1 h
}

DEFAULT_TTL = 600  # 10 min fallback


def cache_dir() -> Path:
    """Resolve the cache directory, creating it if needed."""
    home = Path.home()
    d = home / ".cache" / "reddit-search"
    d.mkdir(parents=True, exist_ok=True)
    return d


class RedditCache:
    """Thin facade over diskcache. JSON-serialized values, per-key TTL."""

    def __init__(self, *, enabled: bool = True, directory: Path | None = None) -> None:
        self.enabled = enabled
        self._dir = directory or (
            cache_dir() if enabled else Path.home() / ".cache" / "reddit-search"
        )
        # `--no-cache` should not touch the filesystem at all.
        self._dc = (
            diskcache.Cache(str(self._dir), size_limit=256 * 1024 * 1024)
            if enabled
            else None
        )

    @staticmethod
    def make_key(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest()

    def get(self, url: str) -> Any | None:
        if not self.enabled:
            return None
        if self._dc is None:
            return None
        key = self.make_key(url)
        raw = self._dc.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            # Corrupt entry; evict.
            self._dc.delete(key)
            return None

    def set(self, url: str, value: Any, *, ttl: int) -> None:
        if not self.enabled:
            return
        if self._dc is None:
            return
        key = self.make_key(url)
        try:
            payload = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return
        self._dc.set(key, payload, expire=ttl)

    def stats(self) -> dict[str, Any]:
        # diskcache exposes hits/misses via .stats() (enabled=True), and volume()
        # gives the size on disk. .stats() returns (hits, misses).
        try:
            hits, misses = (
                self._dc.stats(enable=True, reset=False)
                if self._dc is not None
                else (0, 0)
            )
        except Exception:
            hits, misses = (0, 0)
        return {
            "directory": str(self._dir),
            "size_bytes": self._dc.volume() if self._dc is not None else 0,
            "count": len(self._dc) if self._dc is not None else 0,
            "hits": hits,
            "misses": misses,
            "enabled": self.enabled,
        }

    def clear(self) -> int:
        if self._dc is None:
            return 0
        count = len(self._dc)
        self._dc.clear()
        return count

    def close(self) -> None:
        try:
            if self._dc is not None:
                self._dc.close()
        except Exception:
            pass
