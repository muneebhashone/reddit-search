"""Tests for cache.py: basic ops, TTL behavior, disabled mode."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from reddit_search.cache import RedditCache


@pytest.fixture
def cache(tmp_path: Path) -> RedditCache:
    c = RedditCache(directory=tmp_path, enabled=True)
    yield c
    c.close()


def test_set_then_get_roundtrip(cache: RedditCache) -> None:
    payload = {"foo": "bar", "n": 42, "list": [1, 2, 3]}
    cache.set("https://example.com/x", payload, ttl=60)
    got = cache.get("https://example.com/x")
    assert got == payload


def test_miss_returns_none(cache: RedditCache) -> None:
    assert cache.get("https://example.com/nope") is None


def test_disabled_cache_does_not_persist(tmp_path: Path) -> None:
    c = RedditCache(directory=tmp_path, enabled=False)
    c.set("u", {"a": 1}, ttl=60)
    assert c.get("u") is None
    c.close()


def test_disabled_cache_does_not_create_directory(tmp_path: Path) -> None:
    missing = tmp_path / "missing-cache-dir"
    c = RedditCache(directory=missing, enabled=False)
    try:
        assert not missing.exists()
        assert c.stats()["enabled"] is False
        assert c.clear() == 0
    finally:
        c.close()


def test_ttl_expiry(cache: RedditCache) -> None:
    cache.set("u", {"a": 1}, ttl=1)
    assert cache.get("u") == {"a": 1}
    time.sleep(1.2)
    assert cache.get("u") is None


def test_clear_returns_count(cache: RedditCache) -> None:
    cache.set("a", {}, ttl=60)
    cache.set("b", {}, ttl=60)
    cache.set("c", {}, ttl=60)
    removed = cache.clear()
    assert removed == 3
    assert cache.get("a") is None


def test_stats_shape(cache: RedditCache) -> None:
    cache.set("u", {"a": 1}, ttl=60)
    cache.get("u")
    cache.get("missing")
    s = cache.stats()
    assert "directory" in s
    assert "size_bytes" in s
    assert "count" in s
    assert "hits" in s
    assert "misses" in s
    assert s["enabled"] is True


def test_corrupt_entry_evicted(cache: RedditCache) -> None:
    # Force a non-JSON string into the cache (simulate corruption)
    key = RedditCache.make_key("u")
    cache._dc.set(key, "not json{{{", expire=60)
    assert cache.get("u") is None  # should self-evict


def test_make_key_is_deterministic() -> None:
    assert RedditCache.make_key("x") == RedditCache.make_key("x")
    assert RedditCache.make_key("x") != RedditCache.make_key("y")
