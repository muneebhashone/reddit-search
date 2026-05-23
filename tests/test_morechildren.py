"""Tests for parsers.parse_more_response / splice_expanded / select_stubs_under_limit
and the expansion bridge module.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import httpx
import pytest
import respx

from reddit_search import expansion, parsers
from reddit_search.cache import RedditCache
from reddit_search.client import RedditClient
from reddit_search.oauth import AuthState


# ---- parse_more_response ----------------------------------------------


def _t1(id_: str, parent_id: str, body: str = "x", depth: int = 0) -> dict:
    return {
        "kind": "t1",
        "data": {
            "id": id_,
            "name": f"t1_{id_}",
            "parent_id": parent_id,
            "body": body,
            "depth": depth,
            "score": 1,
        },
    }


def _more(id_: str, parent_id: str, count: int, children: list[str]) -> dict:
    return {
        "kind": "more",
        "data": {
            "id": id_,
            "name": f"t1_{id_}",
            "parent_id": parent_id,
            "count": count,
            "children": children,
            "depth": 0,
        },
    }


def _wrap(things: list[dict]) -> dict:
    return {"json": {"errors": [], "data": {"things": things}}}


def test_parse_more_response_basic() -> None:
    raw = _wrap([_t1("a", "t3_post"), _t1("b", "t1_a")])
    comments, stubs = parsers.parse_more_response(raw)
    assert len(comments) == 2
    assert stubs == []
    assert comments[0]["id"] == "a"
    assert comments[0]["parent_id"] == "t3_post"
    assert comments[0]["fullname"] == "t1_a"
    # replies bucket initialized empty
    assert comments[0]["replies"] == []


def test_parse_more_response_surfaces_new_stubs() -> None:
    raw = _wrap([_t1("a", "t3_post"), _more("m1", "t1_a", 17, ["x", "y", "z"])])
    comments, stubs = parsers.parse_more_response(raw)
    assert len(comments) == 1
    assert len(stubs) == 1
    assert stubs[0]["count"] == 17
    assert stubs[0]["children_ids"] == ["x", "y", "z"]


def test_parse_more_response_handles_garbage() -> None:
    assert parsers.parse_more_response(None) == ([], [])
    assert parsers.parse_more_response({"json": "garbage"}) == ([], [])
    assert parsers.parse_more_response({"json": {"data": {}}}) == ([], [])


# ---- splice_expanded --------------------------------------------------


def _tree_root_comment(id_: str, replies: list[dict] | None = None) -> dict:
    return {
        "id": id_,
        "name": f"t1_{id_}",
        "fullname": f"t1_{id_}",
        "parent_id": "t3_post",
        "replies": replies or [],
    }


def _expanded_comment(id_: str, parent_id: str) -> dict:
    return {
        "id": id_,
        "name": f"t1_{id_}",
        "fullname": f"t1_{id_}",
        "parent_id": parent_id,
        "replies": [],
    }


def test_splice_expanded_top_level() -> None:
    tree: list[dict] = [_tree_root_comment("a")]
    new = [_expanded_comment("b", "t3_post"), _expanded_comment("c", "t3_post")]
    attached = parsers.splice_expanded(tree, new)
    assert attached == 2
    assert len(tree) == 3
    ids = [n["id"] for n in tree]
    assert "b" in ids and "c" in ids


def test_splice_expanded_into_existing_parent() -> None:
    tree = [_tree_root_comment("a")]
    new = [_expanded_comment("a1", "t1_a"), _expanded_comment("a2", "t1_a")]
    attached = parsers.splice_expanded(tree, new)
    assert attached == 2
    assert len(tree) == 1  # still one root
    assert len(tree[0]["replies"]) == 2


def test_splice_expanded_handles_intra_response_nesting() -> None:
    """Child comments returned in the same morechildren response should be
    attached to their parents from the same response."""
    tree = [_tree_root_comment("a")]
    new = [
        _expanded_comment("b", "t1_a"),       # child of existing a
        _expanded_comment("b1", "t1_b"),      # child of NEW b
        _expanded_comment("b2", "t1_b"),
    ]
    attached = parsers.splice_expanded(tree, new)
    assert attached == 3
    assert len(tree[0]["replies"]) == 1
    b_node = tree[0]["replies"][0]
    assert b_node["id"] == "b"
    assert {r["id"] for r in b_node["replies"]} == {"b1", "b2"}


def test_splice_expanded_orphans_left_pending() -> None:
    """A new comment whose parent isn't in tree or response stays pending."""
    tree = [_tree_root_comment("a")]
    new = [_expanded_comment("orphan", "t1_nonexistent")]
    attached = parsers.splice_expanded(tree, new)
    assert attached == 0  # orphan dropped
    assert len(tree) == 1


# ---- select_stubs_under_limit -----------------------------------------


def _stub(id_: str, count: int) -> dict:
    return {"id": id_, "count": count, "children_ids": [f"c{i}" for i in range(count)]}


def test_select_stubs_picks_greedily_by_count() -> None:
    stubs = [_stub("s1", 5), _stub("s2", 50), _stub("s3", 10)]
    selected, remaining, limit_hit = parsers.select_stubs_under_limit(stubs, 60)
    # Greedy: pick s2 (50) first; running=50<60 so also pick next biggest (s3=10);
    # running=60 not <60 so stop. s1 left over.
    assert [s["id"] for s in selected] == ["s2", "s3"]
    assert [s["id"] for s in remaining] == ["s1"]
    assert limit_hit is True


def test_select_stubs_zero_limit() -> None:
    stubs = [_stub("s1", 50)]
    sel, rem, hit = parsers.select_stubs_under_limit(stubs, 0)
    assert sel == []
    assert rem == stubs
    assert hit is True


def test_select_stubs_under_limit_picks_all_when_budget_huge() -> None:
    stubs = [_stub("s1", 5), _stub("s2", 50), _stub("s3", 10)]
    sel, rem, hit = parsers.select_stubs_under_limit(stubs, 10000)
    assert len(sel) == 3
    assert rem == []
    assert hit is False


# ---- expansion.expand_stubs -------------------------------------------


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[RedditCache]:
    c = RedditCache(directory=tmp_path, enabled=True)
    yield c
    c.close()


@pytest.fixture
def authed_client(cache: RedditCache) -> Iterator[RedditClient]:
    auth = AuthState(
        tier="app_only",
        access_token="tok",
        client_id="cid",
        client_secret="csecret",
        rate_limit_per_min=100,
    )
    c = RedditClient(cache=cache, verbose=False, auth=auth)
    yield c
    c.close()


@pytest.fixture
def unauthed_client(cache: RedditCache) -> Iterator[RedditClient]:
    c = RedditClient(cache=cache, verbose=False)
    yield c
    c.close()


@respx.mock
def test_expand_stubs_no_op_when_unauth(unauthed_client: RedditClient) -> None:
    stubs = [_stub("s1", 50)]
    tree = [_tree_root_comment("a")]
    result = expansion.expand_stubs(
        unauthed_client,
        post_fullname="t3_post",
        initial_stubs=stubs,
        tree=tree,
        expand_limit=200,
    )
    assert result["expanded_via_oauth"] == 0
    assert result["calls_made"] == 0
    # Stubs preserved unchanged.
    assert result["remaining_stubs"] == stubs


@respx.mock
def test_expand_stubs_calls_morechildren_and_splices(
    authed_client: RedditClient,
) -> None:
    tree = [_tree_root_comment("a")]
    stubs = [_stub("s1", 3)]
    # The endpoint is rewritten to oauth.reddit.com because auth.is_authed
    respx.post("https://oauth.reddit.com/api/morechildren").mock(
        return_value=httpx.Response(
            200,
            json=_wrap(
                [
                    _t1("c0", "t1_a"),
                    _t1("c1", "t1_a"),
                    _t1("c2", "t1_a"),
                ]
            ),
        )
    )
    result = expansion.expand_stubs(
        authed_client,
        post_fullname="t3_post",
        initial_stubs=stubs,
        tree=tree,
        expand_limit=10,
    )
    assert result["expanded_via_oauth"] == 3
    assert result["calls_made"] == 1
    # Three new comments now under tree[0].replies
    assert len(tree[0]["replies"]) == 3


@respx.mock
def test_expand_stubs_batches_above_max_children(
    authed_client: RedditClient,
) -> None:
    """Stub with 250 children must be split into 3 calls (100 + 100 + 50)."""
    children = [f"c{i}" for i in range(250)]
    stubs = [{"id": "s1", "count": 250, "children_ids": children}]
    tree: list[dict] = []  # top-level expansion under post
    route = respx.post("https://oauth.reddit.com/api/morechildren").mock(
        return_value=httpx.Response(200, json=_wrap([]))
    )
    result = expansion.expand_stubs(
        authed_client,
        post_fullname="t3_post",
        initial_stubs=stubs,
        tree=tree,
        expand_limit=10000,
    )
    assert route.call_count == 3
    assert result["calls_made"] == 3


@respx.mock
def test_expand_stubs_respects_expand_limit_budget(
    authed_client: RedditClient,
) -> None:
    stubs = [_stub("big", 200), _stub("small", 20)]
    tree: list[dict] = []
    respx.post("https://oauth.reddit.com/api/morechildren").mock(
        return_value=httpx.Response(200, json=_wrap([]))
    )
    result = expansion.expand_stubs(
        authed_client,
        post_fullname="t3_post",
        initial_stubs=stubs,
        tree=tree,
        expand_limit=50,  # only one stub fits; "big" picked greedily
    )
    assert result["expand_limit_hit"] is True
    assert respx.calls.call_count == 1
    # `small` was not selected -> stays in remaining
    remaining_ids = {s["id"] for s in result["remaining_stubs"]}
    assert "small" in remaining_ids
    assert "big" in remaining_ids
    big_remaining = next(s for s in result["remaining_stubs"] if s["id"] == "big")
    assert len(big_remaining["children_ids"]) == 150
