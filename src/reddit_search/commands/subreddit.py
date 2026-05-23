"""`reddit-search subreddit <name>` - list posts in a subreddit."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint


_TTL_KEYS = {
    "hot": "subreddit.hot",
    "new": "subreddit.new",
    "top": "subreddit.top",
    "rising": "subreddit.rising",
    "controversial": "subreddit.controversial",
}


def subreddit_command(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Subreddit name (e.g. 'python' or 'r/python')."),
    sort: str = typer.Option(
        "hot",
        "--sort",
        help="Sort: hot | new | top | rising | controversial.",
    ),
    time: str = typer.Option(
        "day",
        "--time",
        "-t",
        help="Time filter (for top/controversial): hour | day | week | month | year | all.",
    ),
    limit: int = typer.Option(25, "--limit", "-n", help="Max posts (1-100)."),
    after: str = typer.Option(
        None, "--after", help="Pagination cursor from a previous response."
    ),
) -> None:
    """List posts in a subreddit, sorted by hot/new/top/rising/controversial."""
    app_ctx: AppContext = ctx.obj
    try:
        if sort not in endpoints.LISTING_SORTS:
            raise BadRequestError(
                f"--sort must be one of {list(endpoints.LISTING_SORTS)}",
                hint=f"Got {sort!r}.",
            )
        if time not in endpoints.TIME_FILTERS:
            raise BadRequestError(
                f"--time must be one of {list(endpoints.TIME_FILTERS)}",
            )
        if not (1 <= limit <= 100):
            raise BadRequestError("--limit must be 1..100")

        params: dict[str, object] = {"limit": limit}
        if after:
            params["after"] = after
        if sort in ("top", "controversial"):
            params["t"] = time

        url = endpoints.subreddit_listing(name, sort, **params)
        raw = app_ctx.client.fetch(url, ttl_key=_TTL_KEYS[sort])
        listing = parsers.normalize_post_listing(raw)

        envelope = {
            "command": "subreddit",
            "query": {
                "subreddit": endpoints.normalize_subreddit(name),
                "sort": sort,
                "time": time if sort in ("top", "controversial") else None,
                "limit": limit,
                "after": after,
            },
            "results": listing["posts"],
            "pagination": {
                "after": listing["after"],
                "before": listing["before"],
                "count": len(listing["posts"]),
                "has_more": listing["after"] is not None,
            },
            "warnings": [],
        }
        emit(envelope, pretty=app_ctx.pretty)
        if not listing["posts"]:
            stderr_hint(
                f"0 posts in r/{endpoints.normalize_subreddit(name)} for sort={sort} - "
                "subreddit may be empty/private, or try a different --sort."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)
