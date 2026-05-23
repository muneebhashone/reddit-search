"""Tests for endpoints.py URL builders and input normalization."""

from __future__ import annotations

import pytest

from reddit_search import endpoints


# ---- normalize_subreddit ----------------------------------------------


@pytest.mark.parametrize(
    "given,expected",
    [
        ("python", "python"),
        ("r/python", "python"),
        ("/r/python", "python"),
        ("/r/python/", "python"),
        ("https://www.reddit.com/r/python/top/", "python"),
        ("R/Python", "Python"),  # case preserved
        ("  python  ", "python"),
    ],
)
def test_normalize_subreddit(given: str, expected: str) -> None:
    assert endpoints.normalize_subreddit(given) == expected


# ---- normalize_username -----------------------------------------------


@pytest.mark.parametrize(
    "given,expected",
    [
        ("spez", "spez"),
        ("u/spez", "spez"),
        ("/u/spez", "spez"),
        ("user/spez", "spez"),
        ("https://www.reddit.com/user/spez/comments/", "spez"),
        ("@spez", "spez"),
        ("  spez  ", "spez"),
    ],
)
def test_normalize_username(given: str, expected: str) -> None:
    assert endpoints.normalize_username(given) == expected


# ---- extract_post_id --------------------------------------------------


@pytest.mark.parametrize(
    "given,expected",
    [
        ("abc123", "abc123"),
        ("t3_abc123", "abc123"),
        ("/r/python/comments/abc123/title/", "abc123"),
        ("https://www.reddit.com/r/python/comments/abc123/title/", "abc123"),
        ("https://old.reddit.com/r/python/comments/abc123.json", "abc123"),
        ("https://old.reddit.com/r/python/comments/abc123.json?sort=top", "abc123"),
        ("https://www.reddit.com/comments/xyz789/", "xyz789"),
        ("https://redd.it/abc123?share_id=x", "abc123"),
    ],
)
def test_extract_post_id(given: str, expected: str) -> None:
    assert endpoints.extract_post_id(given) == expected


@pytest.mark.parametrize(
    "given",
    [
        "r/python/comments/abc123",
        "python/hot",
        "python dev",
        "",
    ],
)
def test_normalize_subreddit_rejects_path_like_values(given: str) -> None:
    with pytest.raises(ValueError):
        endpoints.normalize_subreddit(given)


@pytest.mark.parametrize("given", ["u/spez/comments", "bad user", ""])
def test_normalize_username_rejects_path_like_values(given: str) -> None:
    with pytest.raises(ValueError):
        endpoints.normalize_username(given)


@pytest.mark.parametrize(
    "given",
    [
        "https://www.reddit.com/r/python/",
        "abc123/comments",
        "",
    ],
)
def test_extract_post_id_rejects_bad_values(given: str) -> None:
    with pytest.raises(ValueError):
        endpoints.extract_post_id(given)


# ---- URL builders -----------------------------------------------------


def test_subreddit_listing_includes_raw_json() -> None:
    url = endpoints.subreddit_listing("python", "hot", limit=10)
    assert "old.reddit.com" in url
    assert "/r/python/hot.json" in url
    assert "raw_json=1" in url
    assert "limit=10" in url


def test_subreddit_listing_bad_sort_raises() -> None:
    with pytest.raises(ValueError):
        endpoints.subreddit_listing("python", "garbage")


def test_search_sitewide_vs_scoped() -> None:
    sitewide = endpoints.search("claude", sort="top", t="week", limit=25)
    assert "/search.json" in sitewide
    assert "q=claude" in sitewide
    assert "sort=top" in sitewide
    assert "t=week" in sitewide

    scoped = endpoints.search("claude", subreddit="python", sort="top", t="week")
    assert "/r/python/search.json" in scoped
    assert "restrict_sr=on" in scoped


def test_post_with_comments_with_and_without_sub() -> None:
    with_sub = endpoints.post_with_comments("python", "abc123", limit=10, sort="top")
    assert "/r/python/comments/abc123.json" in with_sub
    assert "sort=top" in with_sub
    assert "limit=10" in with_sub

    no_sub = endpoints.post_with_comments(None, "t3_abc123")
    assert "/comments/abc123.json" in no_sub
    assert "/r/" not in no_sub.split("?")[0]  # path doesn't include /r/


def test_user_listing_valid_kinds() -> None:
    for kind in ("submitted", "comments", "overview"):
        url = endpoints.user_listing("spez", kind, limit=5)
        assert f"/user/spez/{kind}.json" in url

    with pytest.raises(ValueError):
        endpoints.user_listing("spez", "invalid")


def test_subreddits_search() -> None:
    url = endpoints.subreddits_search("python", limit=10)
    assert "/subreddits/search.json" in url
    assert "q=python" in url
    assert "limit=10" in url


def test_qs_drops_none() -> None:
    url = endpoints.subreddit_listing("python", "hot", limit=10, after=None, foo=None)
    # `after=` should NOT appear because it's None
    assert "after=" not in url
    assert "foo=" not in url
    assert "limit=10" in url


def test_qs_handles_booleans() -> None:
    url = endpoints.search("x", subreddit="python")
    # `restrict_sr` is set to True internally -> "on"
    assert "restrict_sr=on" in url
