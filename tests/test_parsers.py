"""Tests for parsers.py: Listing/t1/t3/t5 normalization and more-stub surfacing."""

from __future__ import annotations

from reddit_search import parsers


# ---- post listings ----------------------------------------------------


def _listing(*children: dict) -> dict:
    return {
        "kind": "Listing",
        "data": {"children": list(children), "after": "t3_abc", "before": None},
    }


def _post(**fields) -> dict:
    fields.setdefault("id", "abc123")
    fields.setdefault("title", "Hello")
    fields.setdefault("score", 10)
    fields.setdefault("num_comments", 5)
    fields.setdefault("permalink", "/r/python/comments/abc123/hello/")
    return {"kind": "t3", "data": fields}


def _comment(**fields) -> dict:
    fields.setdefault("id", "c1")
    fields.setdefault("body", "nice")
    fields.setdefault("score", 3)
    fields.setdefault("depth", 0)
    return {"kind": "t1", "data": fields}


def _more(**fields) -> dict:
    fields.setdefault("id", "m1")
    fields.setdefault("name", "t1_m1")
    fields.setdefault("parent_id", "t1_root")
    fields.setdefault("count", 42)
    fields.setdefault("depth", 0)
    fields.setdefault("children", ["m1", "m2", "m3"])
    return {"kind": "more", "data": fields}


def test_normalize_post_listing_basic() -> None:
    listing = _listing(_post(id="p1", title="A"), _post(id="p2", title="B"))
    out = parsers.normalize_post_listing(listing)
    assert len(out["posts"]) == 2
    assert out["posts"][0]["id"] == "p1"
    assert out["posts"][0]["title"] == "A"
    assert out["after"] == "t3_abc"
    assert out["before"] is None


def test_normalize_post_adds_fullname_and_url_full() -> None:
    listing = _listing(_post(id="abc123"))
    out = parsers.normalize_post_listing(listing)
    p = out["posts"][0]
    assert p["fullname"] == "t3_abc123"
    assert p["url_full"].endswith("/r/python/comments/abc123/hello/")


def test_normalize_post_listing_drops_non_t3() -> None:
    listing = _listing(_post(id="p1"), {"kind": "t5", "data": {"id": "sub1"}})
    out = parsers.normalize_post_listing(listing)
    assert len(out["posts"]) == 1
    assert out["posts"][0]["id"] == "p1"


def test_normalize_post_listing_handles_garbage() -> None:
    out = parsers.normalize_post_listing(None)
    assert out["posts"] == []
    assert out["after"] is None


# ---- comment trees ----------------------------------------------------


def test_normalize_comment_tree_flat() -> None:
    listing = _listing(_comment(id="c1"), _comment(id="c2"))
    out = parsers.normalize_comment_tree(listing)
    assert len(out["comments"]) == 2
    assert out["comment_stats"]["total_fetched"] == 2
    assert out["comment_stats"]["expandable_stubs"] == []
    assert out["comment_stats"]["expandable_count"] == 0


def test_normalize_comment_tree_nested() -> None:
    inner = _listing(_comment(id="c1a", depth=1), _comment(id="c1b", depth=1))
    parent = _comment(id="c1", depth=0)
    parent["data"]["replies"] = inner
    listing = _listing(parent)
    out = parsers.normalize_comment_tree(listing)
    assert len(out["comments"]) == 1
    assert len(out["comments"][0]["replies"]) == 2
    assert out["comment_stats"]["total_fetched"] == 3
    assert out["comment_stats"]["max_depth"] == 1


def test_normalize_comment_tree_surfaces_more_stubs() -> None:
    listing = _listing(_comment(id="c1"), _more(count=99, parent_id="t1_root"))
    out = parsers.normalize_comment_tree(listing)
    assert len(out["comments"]) == 1  # the `more` is NOT a comment
    stubs = out["comment_stats"]["expandable_stubs"]
    assert len(stubs) == 1
    assert stubs[0]["count"] == 99
    assert out["comment_stats"]["expandable_count"] == 99


def test_normalize_comment_tree_deeply_nested_stubs() -> None:
    deep_inner = _listing(_more(id="m_deep", count=10, depth=2, parent_id="t1_c1a"))
    inner = _listing(_comment(id="c1a", depth=1))
    inner["data"]["children"][0]["data"]["replies"] = deep_inner
    parent = _comment(id="c1", depth=0)
    parent["data"]["replies"] = inner
    listing = _listing(parent)
    out = parsers.normalize_comment_tree(listing)
    stubs = out["comment_stats"]["expandable_stubs"]
    assert len(stubs) == 1
    assert stubs[0]["depth"] == 2
    assert stubs[0]["count"] == 10


# ---- post + comments combined endpoint --------------------------------


def test_parse_post_with_comments() -> None:
    response = [
        _listing(_post(id="p1", title="Hello")),
        _listing(_comment(id="c1", body="reply"), _more(count=5)),
    ]
    out = parsers.parse_post_with_comments(response)
    assert out["post"]["id"] == "p1"
    assert out["post"]["title"] == "Hello"
    assert len(out["comments"]) == 1
    assert out["comment_stats"]["expandable_count"] == 5


def test_parse_post_with_comments_handles_garbage() -> None:
    out = parsers.parse_post_with_comments({"not": "an array"})
    assert out["post"] is None
    assert out["comments"] == []


# ---- subreddit normalization ------------------------------------------


def test_normalize_subreddit_from_t5_wrapper() -> None:
    raw = {"kind": "t5", "data": {"display_name": "python", "subscribers": 1000}}
    out = parsers.normalize_subreddit(raw)
    assert out["display_name"] == "python"
    assert out["subscribers"] == 1000


def test_normalize_subreddit_from_about_endpoint() -> None:
    # /r/python/about.json returns the t5 wrapped
    raw = {"kind": "t5", "data": {"display_name": "python", "over18": False}}
    out = parsers.normalize_subreddit(raw)
    assert out["display_name"] == "python"
    assert out["over18"] is False


# ---- mixed user listing -----------------------------------------------


def test_normalize_mixed_listing() -> None:
    listing = _listing(_post(id="p1", title="hello"), _comment(id="c1", body="ok"))
    out = parsers.normalize_mixed_listing(listing)
    assert len(out["items"]) == 2
    assert out["items"][0]["kind"] == "post"
    assert out["items"][0]["title"] == "hello"
    assert out["items"][1]["kind"] == "comment"
    assert out["items"][1]["body"] == "ok"
    # mixed listings drop replies on comments
    assert "replies" not in out["items"][1]


# ---- user normalization -----------------------------------------------


def test_normalize_user_from_about_endpoint() -> None:
    raw = {
        "kind": "t2",
        "data": {"name": "spez", "link_karma": 100, "comment_karma": 50},
    }
    out = parsers.normalize_user(raw)
    assert out["name"] == "spez"
    assert out["link_karma"] == 100
