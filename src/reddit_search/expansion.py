"""Stub-expansion bridge: walks comment trees, calls /api/morechildren via
the HTTP client, splices new comments back into the tree.

Used by `commands/post.py` and `commands/comments.py` when auth is enabled.
"""

from __future__ import annotations

from typing import Any

from reddit_search import endpoints, parsers
from reddit_search.client import RedditClient
from reddit_search.errors import RedditError


def expand_stubs(
    client: RedditClient,
    *,
    post_fullname: str,
    initial_stubs: list[dict[str, Any]],
    tree: list[dict[str, Any]],
    expand_limit: int,
    sort: str = "confidence",
    depth: int = 10,
) -> dict[str, Any]:
    """Expand collapsed `MoreChildren` stubs by POSTing to /api/morechildren.

    Greedy selection by descending stub ``count`` until the running sum >=
    ``expand_limit``. Each selected stub's ``children_ids`` are sliced into
    chunks of <=100 (Reddit's hard cap) and POSTed; results are spliced into
    ``tree``. Any *new* stubs returned in the response are surfaced as
    remaining (we don't recursively re-expand them this iteration).

    Returns:
        {
            "expanded_via_oauth": <int>,       # number of new t1s spliced in
            "remaining_stubs": [<stub>, ...],  # unexpanded + newly-discovered
            "expand_limit_hit": <bool>,        # True if budget cut off some
            "calls_made": <int>,               # /api/morechildren POSTs done
            "errors": [<short error message>, ...],
        }
    """
    if expand_limit <= 0 or not initial_stubs or not client.auth.is_authed:
        return {
            "expanded_via_oauth": 0,
            "remaining_stubs": list(initial_stubs),
            "expand_limit_hit": False,
            "calls_made": 0,
            "errors": [],
        }

    selected, leftover, limit_hit = parsers.select_stubs_under_limit(
        initial_stubs, expand_limit
    )

    expanded_total = 0
    calls = 0
    errors: list[str] = []
    new_stubs_aggregate: list[dict[str, Any]] = []

    for stub in selected:
        children: list[str] = list(stub.get("children_ids") or [])
        if not children:
            continue
        # Reddit truncates ``children`` to 100 IDs per call.
        for chunk_start in range(0, len(children), endpoints.MORECHILDREN_MAX_CHILDREN):
            chunk = children[
                chunk_start : chunk_start + endpoints.MORECHILDREN_MAX_CHILDREN
            ]
            url, form = endpoints.morechildren(
                post_fullname, chunk, sort=sort, depth=depth
            )
            try:
                resp = client.post_form(url, form, ttl_key="comments")
            except RedditError as e:
                errors.append(f"stub {stub.get('id')}: {e.message}")
                continue
            calls += 1
            new_comments, returned_stubs = parsers.parse_more_response(resp)
            attached = parsers.splice_expanded(tree, new_comments)
            expanded_total += attached
            new_stubs_aggregate.extend(returned_stubs)

    return {
        "expanded_via_oauth": expanded_total,
        "remaining_stubs": leftover + new_stubs_aggregate,
        "expand_limit_hit": limit_hit,
        "calls_made": calls,
        "errors": errors,
    }
