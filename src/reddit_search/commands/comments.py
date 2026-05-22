"""`reddit-search comments <post-id>` - fetch just the comment tree for a post."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error


def comments_command(
    ctx: typer.Context,
    id_or_url: str = typer.Argument(
        ...,
        help="Post ID ('abc123' or 't3_abc123'), permalink, or full reddit URL.",
    ),
    subreddit: str = typer.Option(
        None, "--subreddit", "-s", help="Optional subreddit name."
    ),
    sort: str = typer.Option(
        "best",
        "--sort",
        help="Comment sort: best | top | new | controversial | old | qa | confidence.",
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max top-level comments."),
    depth: int = typer.Option(6, "--depth", help="Max nesting depth."),
    full: bool = typer.Option(False, "--full", help="Fetch as much as Reddit returns."),
) -> None:
    """Fetch only the comment tree for a post (post body omitted)."""
    app_ctx: AppContext = ctx.obj
    try:
        if sort not in endpoints.COMMENT_SORTS:
            raise BadRequestError(
                f"--sort must be one of {list(endpoints.COMMENT_SORTS)}",
            )
        params: dict[str, object] = {"sort": sort}
        if full:
            params["limit"] = 500
            params["depth"] = 20
        else:
            params["limit"] = limit
            params["depth"] = depth

        url = endpoints.post_with_comments(subreddit, id_or_url, **params)
        raw = app_ctx.client.fetch(url, ttl_key="comments")
        parsed = parsers.parse_post_with_comments(raw)
        post = parsed.get("post") or {}

        envelope = {
            "command": "comments",
            "query": {
                "id": endpoints.extract_post_id(id_or_url),
                "subreddit": endpoints.normalize_subreddit(subreddit) if subreddit else None,
                "sort": sort,
                "limit": limit if not full else None,
                "depth": depth if not full else None,
                "full": full,
            },
            "post_summary": {
                "id": post.get("id"),
                "title": post.get("title"),
                "subreddit": post.get("subreddit"),
                "permalink": post.get("permalink"),
                "score": post.get("score"),
                "num_comments": post.get("num_comments"),
            },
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
