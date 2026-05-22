"""`reddit-search post <id-or-url>` - fetch a post + its comment tree."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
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
) -> None:
    """Fetch a post and its comment tree."""
    app_ctx: AppContext = ctx.obj
    try:
        if comment_sort not in endpoints.COMMENT_SORTS:
            raise BadRequestError(
                f"--comment-sort must be one of {list(endpoints.COMMENT_SORTS)}",
            )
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

        envelope = {
            "command": "post",
            "query": {
                "id": endpoints.extract_post_id(id_or_url),
                "subreddit": endpoints.normalize_subreddit(subreddit) if subreddit else None,
                "comment_sort": comment_sort,
                "comment_limit": comment_limit if not full else None,
                "comment_depth": comment_depth if not full else None,
                "full": full,
            },
            "post": parsed.get("post"),
            "comments": parsed.get("comments", []),
            "comment_stats": parsed.get("comment_stats", {}),
            "warnings": [],
        }
        if parsed.get("comment_stats", {}).get("expandable_stubs"):
            envelope["warnings"].append(
                "Some comment branches are 'load more' stubs that can't be expanded "
                "without OAuth. See `comment_stats.expandable_stubs`."
            )
        emit(envelope, pretty=app_ctx.pretty)
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
