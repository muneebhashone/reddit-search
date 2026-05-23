"""`reddit-search search <query>` - site-wide or subreddit-scoped search."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint


def search_command(
    ctx: typer.Context,
    query: str = typer.Argument(..., help="Search query (Reddit search syntax allowed)."),
    subreddit: str = typer.Option(
        None, "--subreddit", "-s", help="Restrict to a subreddit (e.g. 'python' or 'r/python')."
    ),
    sort: str = typer.Option(
        "relevance",
        "--sort",
        help="Sort: relevance | hot | top | new | comments.",
    ),
    time: str = typer.Option(
        "all",
        "--time",
        "-t",
        help="Time filter: hour | day | week | month | year | all.",
    ),
    limit: int = typer.Option(25, "--limit", "-n", help="Max results (1-100)."),
    after: str = typer.Option(
        None, "--after", help="Pagination cursor from a previous response."
    ),
) -> None:
    """Search Reddit. Returns a JSON envelope with `results` (posts) and `pagination`."""
    app_ctx: AppContext = ctx.obj
    try:
        if sort not in endpoints.SEARCH_SORTS:
            raise BadRequestError(
                f"--sort must be one of {list(endpoints.SEARCH_SORTS)}",
                hint=f"Got {sort!r}.",
            )
        if time not in endpoints.TIME_FILTERS:
            raise BadRequestError(
                f"--time must be one of {list(endpoints.TIME_FILTERS)}",
                hint=f"Got {time!r}.",
            )
        if not (1 <= limit <= 100):
            raise BadRequestError("--limit must be 1..100")

        url = endpoints.search(
            query,
            subreddit=subreddit,
            sort=sort,
            t=time,
            limit=limit,
            after=after,
        )
        raw = app_ctx.client.fetch(url, ttl_key="search")
        listing = parsers.normalize_post_listing(raw)

        envelope = {
            "command": "search",
            "query": {
                "q": query,
                "subreddit": endpoints.normalize_subreddit(subreddit) if subreddit else None,
                "sort": sort,
                "time": time,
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
                "0 results - try --time week (broader), remove --sort top, or rephrase the query."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)
