"""Tests for oauth.py: token fetch/refresh, tier detection, keyring fallback."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

import httpx
import pytest
import respx

from reddit_search import oauth
from reddit_search.cache import RedditCache
from reddit_search.errors import AuthError


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[RedditCache]:
    c = RedditCache(directory=tmp_path, enabled=True)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_SECRET", raising=False)


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """In-memory keyring backend mocking oauth._keyring_get / _set / _delete."""
    store: dict[str, str] = {}

    def _get(cid: str) -> tuple[str | None, bool]:
        return store.get(cid), False

    def _set(cid: str, tok: str) -> bool:
        store[cid] = tok
        return True

    def _delete(cid: str) -> bool:
        if cid in store:
            del store[cid]
            return True
        return False

    monkeypatch.setattr(oauth, "_keyring_get", _get)
    monkeypatch.setattr(oauth, "_keyring_set", _set)
    monkeypatch.setattr(oauth, "_keyring_delete", _delete)
    return store


# ---- AuthState basics --------------------------------------------------


def test_authstate_default_is_none() -> None:
    s = oauth.AuthState()
    assert s.tier == "none"
    assert not s.is_authed
    assert s.authorization_header() is None


def test_authstate_authed_emits_bearer_header() -> None:
    s = oauth.AuthState(tier="app_only", access_token="abc", rate_limit_per_min=100)
    assert s.is_authed
    assert s.authorization_header() == "bearer abc"


# ---- Token endpoint fetches --------------------------------------------


@respx.mock
def test_fetch_app_only_token_success() -> None:
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "tok-abc",
                "token_type": "bearer",
                "expires_in": 3600,
                "scope": "*",
            },
        )
    )
    body = oauth.fetch_app_only_token("cid", "csecret")
    assert body["access_token"] == "tok-abc"


@respx.mock
def test_fetch_app_only_401_raises_authError() -> None:
    respx.post(oauth.TOKEN_URL).mock(return_value=httpx.Response(401))
    with pytest.raises(AuthError):
        oauth.fetch_app_only_token("cid", "wrong_secret")


@respx.mock
def test_fetch_app_only_non_json_raises_authError() -> None:
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(200, text="<html>cloudflare</html>")
    )
    with pytest.raises(AuthError):
        oauth.fetch_app_only_token("cid", "csecret")


@respx.mock
def test_refresh_access_token() -> None:
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "new-tok",
                "expires_in": 3600,
                "scope": "read identity",
            },
        )
    )
    body = oauth.refresh_access_token("cid", "csecret", "refresh-x")
    assert body["access_token"] == "new-tok"


# ---- Tier detection ----------------------------------------------------


def test_detect_tier_none_when_no_env(cache: RedditCache) -> None:
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "none"
    assert s.rate_limit_per_min == 60


@respx.mock
def test_detect_tier_app_only_via_env(
    cache: RedditCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csecret")
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={"access_token": "appt", "expires_in": 3600, "scope": "*"},
        )
    )
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "app_only"
    assert s.access_token == "appt"
    assert s.rate_limit_per_min == 100
    assert s.client_id == "cid"


@respx.mock
def test_detect_tier_app_only_failure_falls_back_to_none(
    cache: RedditCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "bad")
    respx.post(oauth.TOKEN_URL).mock(return_value=httpx.Response(401))
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "none"
    assert s.fallback_used is True
    assert s.warning is not None
    assert "app-only auth failed" in s.warning


@respx.mock
def test_detect_tier_user_via_refresh_token(
    cache: RedditCache,
    monkeypatch: pytest.MonkeyPatch,
    fake_keyring: dict[str, str],
) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csecret")
    fake_keyring["cid"] = "refresh-x"
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "user-tok",
                "expires_in": 3600,
                "scope": "read identity history",
            },
        )
    )
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "user"
    assert s.access_token == "user-tok"
    assert s.rate_limit_per_min == 100
    assert s.refresh_token == "refresh-x"


@respx.mock
def test_detect_tier_user_rotates_refresh_token(
    cache: RedditCache,
    monkeypatch: pytest.MonkeyPatch,
    fake_keyring: dict[str, str],
) -> None:
    """If Reddit returns a new refresh_token on refresh, persist it."""
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csecret")
    fake_keyring["cid"] = "old-refresh"
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "user-tok",
                "expires_in": 3600,
                "scope": "read identity",
                "refresh_token": "new-refresh",
            },
        )
    )
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "user"
    assert fake_keyring["cid"] == "new-refresh"
    assert s.refresh_token == "new-refresh"


@respx.mock
def test_detect_tier_user_failure_falls_back_to_app_only(
    cache: RedditCache,
    monkeypatch: pytest.MonkeyPatch,
    fake_keyring: dict[str, str],
) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csecret")
    fake_keyring["cid"] = "refresh-x"
    # First call (refresh grant): 401. Second call (client_credentials): 200.
    respx.post(oauth.TOKEN_URL).mock(
        side_effect=[
            httpx.Response(401),
            httpx.Response(
                200, json={"access_token": "appt", "expires_in": 3600}
            ),
        ]
    )
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "app_only"
    assert s.access_token == "appt"


# ---- Access-token caching ---------------------------------------------


def test_access_token_cache_roundtrip(cache: RedditCache) -> None:
    oauth._store_access_token(
        cache, "app_only", "cid", "tok-abc", time.time() + 1000, "read"
    )
    tok, exp = oauth._cached_access_token(cache, "app_only", "cid")
    assert tok == "tok-abc"
    assert exp > time.time()


def test_access_token_cache_expired(cache: RedditCache) -> None:
    # store a token with expiry in the past
    oauth._store_access_token(
        cache, "app_only", "cid", "stale", time.time() - 100, None
    )
    tok, exp = oauth._cached_access_token(cache, "app_only", "cid")
    assert tok is None


@respx.mock
def test_detect_tier_app_only_uses_cached_token(
    cache: RedditCache, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDDIT_CLIENT_ID", "cid")
    monkeypatch.setenv("REDDIT_CLIENT_SECRET", "csecret")
    oauth._store_access_token(
        cache, "app_only", "cid", "cached-tok", time.time() + 1000, "*"
    )
    # No respx mock for TOKEN_URL -> any HTTP call would fail.
    route = respx.post(oauth.TOKEN_URL).mock(return_value=httpx.Response(200))
    s = oauth.detect_auth_tier(cache)
    assert s.tier == "app_only"
    assert s.access_token == "cached-tok"
    assert route.call_count == 0


# ---- File fallback storage --------------------------------------------


def test_file_fallback_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert oauth._load_refresh_token_file("cid") is None
    oauth._save_refresh_token_file("cid", "refresh-x")
    assert oauth._load_refresh_token_file("cid") == "refresh-x"
    assert oauth._delete_refresh_token_file("cid") is True
    assert oauth._load_refresh_token_file("cid") is None


# ---- refresh_or_acquire (used by the HTTP client on 401) -------------


@respx.mock
def test_refresh_or_acquire_user_tier(cache: RedditCache) -> None:
    state = oauth.AuthState(
        tier="user",
        access_token="stale",
        client_id="cid",
        client_secret="csecret",
        refresh_token="refresh-x",
        rate_limit_per_min=100,
    )
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": "fresh", "expires_in": 3600}
        )
    )
    new = oauth.refresh_or_acquire(state, cache)
    assert new.access_token == "fresh"
    assert new.tier == "user"


@respx.mock
def test_refresh_or_acquire_app_only_tier(cache: RedditCache) -> None:
    state = oauth.AuthState(
        tier="app_only",
        access_token="stale",
        client_id="cid",
        client_secret="csecret",
        rate_limit_per_min=100,
    )
    respx.post(oauth.TOKEN_URL).mock(
        return_value=httpx.Response(
            200, json={"access_token": "fresh", "expires_in": 3600}
        )
    )
    new = oauth.refresh_or_acquire(state, cache)
    assert new.access_token == "fresh"
    assert new.tier == "app_only"


def test_refresh_or_acquire_no_creds_raises() -> None:
    state = oauth.AuthState(tier="app_only")
    with pytest.raises(AuthError):
        oauth.refresh_or_acquire(state, None)
