"""`reddit-search post <id-or-url>` - fetch a post + its comment tree.

When auth is enabled (Tier 1 or 2), collapsed `MoreChildren` stubs are
auto-expanded via /api/morechildren up to ``--expand-limit`` total children.
"""

from __future__ import annotations

import typer

from reddit_search import endpoints, expansion, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error


def post_command(
    ctx: typer.Context,
    id_or_url: str = typer.Argument(
        ...,
        help="Post ID ('abc123' or 't3_abc123'), permalink, or full reddit URL.",
    ),
    subreddit: str = typer.Option(
        None,
        "--subreddit",
        "-s",
        help="Subreddit name. Optional - inferred from URL if provided.",
    ),
    comment_sort: str = typer.Option(
        "best",
        "--comment-sort",
        help="Comment sort: best | top | new | controversial | old | qa | confidence.",
    ),
    comment_limit: int = typer.Option(
        50,
        "--comment-limit",
        help="Max top-level comments to fetch. Higher = more tokens (default 50).",
    ),
    comment_depth: int = typer.Option(
        6,
        "--comment-depth",
        help="Max nesting depth (default 6).",
    ),
    full: bool = typer.Option(
        False,
        "--full",
        help="Fetch as much of the comment tree as Reddit will return (slow, token-heavy).",
    ),
    expand_limit: int = typer.Option(
        200,
        "--expand-limit",
        help=(
            "When authed, auto-expand 'load more' stubs until the running sum "
            "of hidden-comment counts reaches this number. 0 disables expansion."
        ),
    ),
    no_expand: bool = typer.Option(
        False,
        "--no-expand",
        help="Alias for --expand-limit 0. Keep stubs as-is even when authed.",
    ),
) -> None:
    """Fetch a post and its comment tree."""
    app_ctx: AppContext = ctx.obj
    try:
        if comment_sort not in endpoints.COMMENT_SORTS:
            raise BadRequestError(
                f"--comment-sort must be one of {list(endpoints.COMMENT_SORTS)}",
            )
        if no_expand:
            expand_limit = 0
        if expand_limit < 0:
            raise BadRequestError("--expand-limit must be >= 0")
        if not (1 <= comment_limit <= 500):
            raise BadRequestError("--comment-limit must be 1..500")
        if not (1 <= comment_depth <= 20):
            raise BadRequestError("--comment-depth must be 1..20")

        params: dict[str, object] = {"sort": comment_sort}
        if full:
            params["limit"] = 500
            params["depth"] = 20
        else:
            params["limit"] = comment_limit
            params["depth"] = comment_depth

        url = endpoints.post_with_comments(subreddit, id_or_url, **params)
        raw = app_ctx.client.fetch(url, ttl_key="post")
        parsed = parsers.parse_post_with_comments(raw)
        post = parsed.get("post") or {}
        comments = parsed.get("comments", [])
        comment_stats = parsed.get("comment_stats", {}) or {}
        initial_stubs = comment_stats.get("expandable_stubs") or []

        warnings: list[str] = []
        expand_report: dict[str, object] = {
            "attempted": False,
            "expanded_via_oauth": 0,
            "calls_made": 0,
            "expand_limit_hit": False,
            "errors": [],
        }

        if app_ctx.auth.is_authed and initial_stubs and expand_limit > 0:
            post_fn = post.get("fullname") or post.get("name") or f"t3_{post.get('id')}"
            if post.get("id"):
                er = expansion.expand_stubs(
                    app_ctx.client,
                    post_fullname=post_fn,
                    initial_stubs=initial_stubs,
                    tree=comments,
                    expand_limit=expand_limit,
                    sort=comment_sort if comment_sort != "best" else "confidence",
                    depth=int(params.get("depth") or 6),
                )
                expand_report = {
                    "attempted": True,
                    "expanded_via_oauth": er["expanded_via_oauth"],
                    "calls_made": er["calls_made"],
                    "expand_limit_hit": er["expand_limit_hit"],
                    "errors": er["errors"],
                }
                comment_stats["expandable_stubs"] = er["remaining_stubs"]
                comment_stats["expanded_via_oauth"] = er["expanded_via_oauth"]
                comment_stats["expand_limit_hit"] = er["expand_limit_hit"]
                # Recompute total_fetched + expandable_count after splicing.
                comment_stats["total_fetched"] = _count_comments(comments)
                comment_stats["expandable_count"] = sum(
                    int(s.get("count") or 0) for s in er["remaining_stubs"]
                )
        elif initial_stubs and not app_ctx.auth.is_authed:
            warnings.append(
                "Some comment branches are 'load more' stubs that can't be "
                "expanded without OAuth. Set REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET "
                "(or run `reddit-search auth login`) to enable auto-expansion. "
                "See `comment_stats.expandable_stubs`."
            )
        elif initial_stubs and expand_limit == 0:
            warnings.append(
                "Auth is enabled but expansion was disabled via --no-expand / "
                "--expand-limit 0. See `comment_stats.expandable_stubs`."
            )

        envelope = {
            "command": "post",
            "query": {
                "id": endpoints.extract_post_id(id_or_url),
                "subreddit": endpoints.normalize_subreddit(subreddit) if subreddit else None,
                "comment_sort": comment_sort,
                "comment_limit": comment_limit if not full else None,
                "comment_depth": comment_depth if not full else None,
                "full": full,
                "expand_limit": expand_limit,
                "auth_tier": app_ctx.auth.tier,
            },
            "post": post,
            "comments": comments,
            "comment_stats": comment_stats,
            "expansion": expand_report,
            "warnings": warnings,
        }
        emit(envelope, pretty=app_ctx.pretty)
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)


def _count_comments(tree: list[dict[str, object]]) -> int:
    count = 0
    for node in tree:
        count += 1
        replies = node.get("replies") or []
        if isinstance(replies, list):
            count += _count_comments(replies)
    return count
