"""`reddit-search discover <topic>` - find subreddits relevant to a topic."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint


def discover_command(
    ctx: typer.Context,
    topic: str = typer.Argument(..., help="Topic or keyword to discover subreddits for."),
    limit: int = typer.Option(25, "--limit", "-n", help="Max subreddits (1-100)."),
    include_nsfw: bool = typer.Option(
        False, "--include-nsfw", help="Include NSFW subreddits in results."
    ),
    after: str = typer.Option(None, "--after", help="Pagination cursor."),
) -> None:
    """Search for subreddits matching a topic. Useful when you don't know where to look."""
    app_ctx: AppContext = ctx.obj
    try:
        if not (1 <= limit <= 100):
            raise BadRequestError("--limit must be 1..100")

        params: dict[str, object] = {"limit": limit}
        if after:
            params["after"] = after
        url = endpoints.subreddits_search(topic, **params)
        raw = app_ctx.client.fetch(url, ttl_key="subreddits.search")
        listing = parsers.normalize_subreddit_listing(raw)

        subs = listing["subreddits"]
        if not include_nsfw:
            subs = [s for s in subs if not s.get("over18")]

        envelope = {
            "command": "discover",
            "query": {
                "topic": topic,
                "limit": limit,
                "include_nsfw": include_nsfw,
                "after": after,
            },
            "results": subs,
            "pagination": {
                "after": listing["after"],
                "before": listing["before"],
                "count": len(subs),
                "has_more": listing["after"] is not None,
            },
            "warnings": [],
        }
        emit(envelope, pretty=app_ctx.pretty)
        if not subs:
            stderr_hint(
                f"0 subreddits matched {topic!r} - try a broader keyword or include --include-nsfw."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)
