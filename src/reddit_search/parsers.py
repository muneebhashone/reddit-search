"""Normalize Reddit's t1/t3/t5/Listing JSON wrappers into clean dicts.

Reddit returns deeply-wrapped envelopes like:
    {"kind": "Listing", "data": {"children": [{"kind": "t3", "data": {...}}, ...]}}

These helpers strip wrappers, normalize comment trees, and surface "load more"
stubs we can't expand without auth (so agents know what they're missing).
"""

from __future__ import annotations

from typing import Any


def is_listing(node: Any) -> bool:
    return isinstance(node, dict) and node.get("kind") == "Listing"


def is_more(node: Any) -> bool:
    return isinstance(node, dict) and node.get("kind") == "more"


def unwrap_listing(node: Any) -> dict[str, Any]:
    """Return the inner data dict of a Listing, or an empty shell if malformed."""
    if not is_listing(node):
        return {"children": [], "after": None, "before": None}
    data = node.get("data") or {}
    return {
        "children": data.get("children") or [],
        "after": data.get("after"),
        "before": data.get("before"),
    }


# ---- posts (t3) --------------------------------------------------------


_POST_FIELDS = (
    "id",
    "name",
    "title",
    "selftext",
    "selftext_html",
    "author",
    "subreddit",
    "subreddit_name_prefixed",
    "permalink",
    "url",
    "score",
    "ups",
    "downs",
    "upvote_ratio",
    "num_comments",
    "num_crossposts",
    "created_utc",
    "edited",
    "over_18",
    "spoiler",
    "stickied",
    "locked",
    "is_self",
    "is_video",
    "domain",
    "link_flair_text",
    "link_flair_richtext",
    "post_hint",
    "thumbnail",
    "media",
    "is_original_content",
    "total_awards_received",
    "all_awardings",
    "removed_by_category",
    "distinguished",
    "gilded",
    "archived",
    "quarantine",
    "saved",
    "hidden",
)


def normalize_post(child: Any) -> dict[str, Any] | None:
    """Extract a clean post dict from a {'kind': 't3', 'data': {...}} child."""
    if not isinstance(child, dict):
        return None
    if child.get("kind") != "t3":
        return None
    data = child.get("data") or {}
    out: dict[str, Any] = {}
    for k in _POST_FIELDS:
        if k in data:
            out[k] = data[k]
    # Always expose a clean fullname
    fn = data.get("name") or (f"t3_{data['id']}" if data.get("id") else None)
    if fn:
        out["fullname"] = fn
    permalink = data.get("permalink")
    if permalink and not permalink.startswith("http"):
        out["url_full"] = f"https://www.reddit.com{permalink}"
    return out


def normalize_post_listing(node: Any) -> dict[str, Any]:
    """Listing of posts -> {posts: [...], after, before}."""
    inner = unwrap_listing(node)
    posts: list[dict[str, Any]] = []
    for c in inner["children"]:
        p = normalize_post(c)
        if p is not None:
            posts.append(p)
    return {
        "posts": posts,
        "after": inner["after"],
        "before": inner["before"],
    }


# ---- comments (t1) -----------------------------------------------------


_COMMENT_FIELDS = (
    "id",
    "name",
    "author",
    "body",
    "body_html",
    "score",
    "ups",
    "controversiality",
    "created_utc",
    "edited",
    "permalink",
    "parent_id",
    "subreddit",
    "subreddit_name_prefixed",
    "link_id",
    "depth",
    "is_submitter",
    "stickied",
    "distinguished",
    "score_hidden",
    "gilded",
    "total_awards_received",
    "saved",
    "archived",
    "locked",
    "collapsed",
    "collapsed_reason_code",
)


def _normalize_comment_one(
    child: Any,
    *,
    stubs: list[dict[str, Any]],
    depth_tracker: list[int],
) -> dict[str, Any] | None:
    if not isinstance(child, dict):
        return None
    kind = child.get("kind")
    if kind == "more":
        data = child.get("data") or {}
        stubs.append(
            {
                "id": data.get("name") or data.get("id"),
                "count": data.get("count", 0),
                "parent_id": data.get("parent_id"),
                "depth": data.get("depth", 0),
                "children_ids": data.get("children") or [],
            }
        )
        return None
    if kind != "t1":
        return None
    data = child.get("data") or {}
    out: dict[str, Any] = {}
    for k in _COMMENT_FIELDS:
        if k in data:
            out[k] = data[k]
    fn = data.get("name") or (f"t1_{data['id']}" if data.get("id") else None)
    if fn:
        out["fullname"] = fn
    # Track max depth
    d = data.get("depth", 0) or 0
    if d > depth_tracker[0]:
        depth_tracker[0] = d
    # Recurse into replies
    replies = data.get("replies")
    out["replies"] = []
    if isinstance(replies, dict) and is_listing(replies):
        inner = unwrap_listing(replies)
        for rc in inner["children"]:
            sub = _normalize_comment_one(rc, stubs=stubs, depth_tracker=depth_tracker)
            if sub is not None:
                out["replies"].append(sub)
    return out


def normalize_comment_tree(comments_listing: Any) -> dict[str, Any]:
    """Turn the Listing of comments into:
        {
          "comments": [<tree>],
          "comment_stats": {
            "total_fetched": int,
            "expandable_stubs": [{"id": "...", "count": N, "parent_id": "...", "depth": N}],
            "max_depth": int
          }
        }
    """
    stubs: list[dict[str, Any]] = []
    depth_tracker = [0]
    inner = unwrap_listing(comments_listing)
    tree: list[dict[str, Any]] = []
    for c in inner["children"]:
        normalized = _normalize_comment_one(c, stubs=stubs, depth_tracker=depth_tracker)
        if normalized is not None:
            tree.append(normalized)

    total = _count_comments(tree)
    return {
        "comments": tree,
        "comment_stats": {
            "total_fetched": total,
            "expandable_stubs": stubs,
            "expandable_count": sum(int(s.get("count") or 0) for s in stubs),
            "max_depth": depth_tracker[0],
        },
    }


def _count_comments(tree: list[dict[str, Any]]) -> int:
    count = 0
    for node in tree:
        count += 1
        count += _count_comments(node.get("replies") or [])
    return count


# ---- subreddits (t5) ---------------------------------------------------


_SUBREDDIT_FIELDS = (
    "id",
    "name",
    "display_name",
    "display_name_prefixed",
    "title",
    "public_description",
    "description",
    "subscribers",
    "active_user_count",
    "accounts_active",
    "subreddit_type",
    "over18",
    "lang",
    "created_utc",
    "url",
    "header_title",
    "submission_type",
    "wiki_enabled",
    "advertiser_category",
    "icon_img",
    "community_icon",
    "primary_color",
    "key_color",
    "spoilers_enabled",
)


def normalize_subreddit(child_or_data: Any) -> dict[str, Any] | None:
    """Works on a {'kind': 't5', 'data': {...}} child OR on the data dict directly
    (since /r/<sub>/about.json returns the unwrapped form sometimes)."""
    if not isinstance(child_or_data, dict):
        return None
    if child_or_data.get("kind") == "t5":
        data = child_or_data.get("data") or {}
    elif "display_name" in child_or_data:
        data = child_or_data
    else:
        return None
    out: dict[str, Any] = {}
    for k in _SUBREDDIT_FIELDS:
        if k in data:
            out[k] = data[k]
    return out


def normalize_subreddit_listing(node: Any) -> dict[str, Any]:
    inner = unwrap_listing(node)
    subs: list[dict[str, Any]] = []
    for c in inner["children"]:
        s = normalize_subreddit(c)
        if s is not None:
            subs.append(s)
    return {
        "subreddits": subs,
        "after": inner["after"],
        "before": inner["before"],
    }


# ---- users (t2) --------------------------------------------------------


_USER_FIELDS = (
    "id",
    "name",
    "created_utc",
    "link_karma",
    "comment_karma",
    "total_karma",
    "awardee_karma",
    "awarder_karma",
    "verified",
    "has_verified_email",
    "is_employee",
    "is_friend",
    "is_mod",
    "is_gold",
    "is_suspended",
    "icon_img",
    "snoovatar_img",
    "subreddit",
    "hide_from_robots",
    "accept_followers",
)


def normalize_user(child_or_data: Any) -> dict[str, Any] | None:
    if not isinstance(child_or_data, dict):
        return None
    if child_or_data.get("kind") == "t2":
        data = child_or_data.get("data") or {}
    elif "name" in child_or_data and "link_karma" in child_or_data:
        data = child_or_data
    else:
        # /user/<name>/about.json returns {"kind": "t2", "data": {...}}
        if "data" in child_or_data and isinstance(child_or_data["data"], dict):
            data = child_or_data["data"]
        else:
            return None
    out: dict[str, Any] = {}
    for k in _USER_FIELDS:
        if k in data:
            out[k] = data[k]
    return out


# ---- mixed user listing (posts + comments) -----------------------------


def normalize_mixed_listing(node: Any) -> dict[str, Any]:
    """A user 'overview' listing contains both t1 and t3 children.
    Returns {items: [{kind, ...fields}], after, before}."""
    inner = unwrap_listing(node)
    items: list[dict[str, Any]] = []
    for c in inner["children"]:
        if not isinstance(c, dict):
            continue
        k = c.get("kind")
        if k == "t3":
            p = normalize_post(c)
            if p:
                items.append({"kind": "post", **p})
        elif k == "t1":
            stubs: list[dict[str, Any]] = []
            depth: list[int] = [0]
            cm = _normalize_comment_one(c, stubs=stubs, depth_tracker=depth)
            if cm:
                # Drop replies for mixed listings (each row is one item).
                cm.pop("replies", None)
                items.append({"kind": "comment", **cm})
    return {
        "items": items,
        "after": inner["after"],
        "before": inner["before"],
    }


# ---- morechildren expansion (OAuth-only feature) ----------------------


def parse_more_response(raw: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse a /api/morechildren JSON response into (new_comments, new_stubs).

    The wire shape (with api_type=json) is:
        {"json": {"errors": [...], "data": {"things": [
            {"kind": "t1", "data": {...}},
            {"kind": "more", "data": {...}},
            ...
        ]}}}

    Each ``t1`` becomes a normalized comment with an empty ``replies`` list
    (the response is flat -- nesting is re-established via ``parent_id`` in
    :func:`splice_expanded`). Each ``more`` becomes a stub dict matching the
    shape used by :func:`normalize_comment_tree`'s ``expandable_stubs``.
    """
    if not isinstance(raw, dict):
        return [], []
    things = (
        raw.get("json", {}).get("data", {}).get("things", [])
        if isinstance(raw.get("json"), dict)
        else []
    )
    if not isinstance(things, list):
        things = []
    new_comments: list[dict[str, Any]] = []
    new_stubs: list[dict[str, Any]] = []
    for thing in things:
        if not isinstance(thing, dict):
            continue
        kind = thing.get("kind")
        data = thing.get("data") or {}
        if kind == "t1":
            out: dict[str, Any] = {}
            for k in _COMMENT_FIELDS:
                if k in data:
                    out[k] = data[k]
            fn = data.get("name") or (f"t1_{data['id']}" if data.get("id") else None)
            if fn:
                out["fullname"] = fn
            out["replies"] = []
            new_comments.append(out)
        elif kind == "more":
            new_stubs.append(
                {
                    "id": data.get("name") or data.get("id"),
                    "count": data.get("count", 0),
                    "parent_id": data.get("parent_id"),
                    "depth": data.get("depth", 0),
                    "children_ids": data.get("children") or [],
                }
            )
    return new_comments, new_stubs


def splice_expanded(
    tree: list[dict[str, Any]], new_comments: list[dict[str, Any]]
) -> int:
    """Attach each comment in ``new_comments`` to its ``parent_id`` in the tree.

    Comments whose parent is itself a new comment in this batch get attached
    on a subsequent pass (we iterate until no progress is made or all are
    placed). Returns the number of comments successfully attached.

    ``tree`` is mutated in place.
    """
    # Build an index of fullname -> node for fast parent lookup. Walk the
    # tree, indexing every node.
    index: dict[str, dict[str, Any]] = {}

    def _index(nodes: list[dict[str, Any]]) -> None:
        for n in nodes:
            fn = n.get("fullname") or n.get("name")
            if fn:
                index[fn] = n
            _index(n.get("replies") or [])

    _index(tree)

    attached = 0
    pending = list(new_comments)
    # Up to a few passes to handle parents that are themselves in `pending`.
    for _ in range(6):
        if not pending:
            break
        still: list[dict[str, Any]] = []
        for c in pending:
            parent_fn = c.get("parent_id") or ""
            if parent_fn.startswith("t3_"):
                # Top-level comment under the post: append to tree root.
                tree.append(c)
                fn = c.get("fullname") or c.get("name")
                if fn:
                    index[fn] = c
                attached += 1
                continue
            parent = index.get(parent_fn)
            if parent is None:
                still.append(c)
                continue
            parent.setdefault("replies", []).append(c)
            fn = c.get("fullname") or c.get("name")
            if fn:
                index[fn] = c
            attached += 1
        if len(still) == len(pending):
            break  # no progress, stop
        pending = still
    return attached


def select_stubs_under_limit(
    stubs: list[dict[str, Any]], expand_limit: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Greedily pick stubs (by descending ``count``) until the running sum of
    ``count`` reaches ``expand_limit``. Returns (selected, remaining, limit_hit).

    ``limit_hit`` is True iff some stubs were left unselected because of the
    budget.
    """
    if expand_limit <= 0:
        return [], list(stubs), bool(stubs)
    ordered = sorted(stubs, key=lambda s: int(s.get("count") or 0), reverse=True)
    selected: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    running = 0
    for s in ordered:
        if running < expand_limit:
            selected.append(s)
            running += int(s.get("count") or 0)
        else:
            remaining.append(s)
    return selected, remaining, len(remaining) > 0


# ---- post + comments combined endpoint --------------------------------


def parse_post_with_comments(response: Any) -> dict[str, Any]:
    """The /comments/<id>.json endpoint returns a 2-element array:
        [<post listing>, <comments listing>]
    """
    if not isinstance(response, list) or len(response) < 2:
        return {"post": None, **normalize_comment_tree(None)}
    post_listing, comment_listing = response[0], response[1]
    inner = unwrap_listing(post_listing)
    post: dict[str, Any] | None = None
    for c in inner["children"]:
        post = normalize_post(c)
        if post:
            break
    tree = normalize_comment_tree(comment_listing)
    return {"post": post, **tree}
