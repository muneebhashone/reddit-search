"""`reddit-search trending [<subreddit>]` - velocity-sorted posts.

Heuristic: fetch `new` (and optionally `rising`) from the subreddit (or r/all),
filter to posts within the time window, score each by engagement velocity
(score + 2*comments per minute since posting), return top N.
"""

from __future__ import annotations

import asyncio
import typer

from reddit_search import endpoints, parsers
from reddit_search.concurrent import AsyncRedditFetcher, gather_with_partial_failures
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint
from reddit_search.velocity import annotate_and_rank, parse_window


def trending_command(
    ctx: typer.Context,
    subreddit: str = typer.Argument(
        None,
        help="Subreddit to inspect. Omit for site-wide trending (uses r/all).",
    ),
    window: str = typer.Option(
        "6h",
        "--window",
        "-w",
        help="Time window for trending consideration (e.g. 30m, 6h, 24h, 7d).",
    ),
    limit: int = typer.Option(25, "--limit", "-n", help="Max posts to return."),
    min_score: int = typer.Option(
        0,
        "--min-score",
        help="Drop posts below this raw score before ranking (anti-noise filter).",
    ),
    include_rising: bool = typer.Option(
        True,
        "--include-rising/--no-rising",
        help="Also pull `rising` to catch fast-climbing posts.",
    ),
    fetch_pages: int = typer.Option(
        2,
        "--pages",
        help="Pages of /new/ to fetch (1-4). Each page = 100 posts.",
    ),
) -> None:
    """Velocity-sorted trending posts. Approximates a 'rising / hot right now' view."""
    app_ctx: AppContext = ctx.obj
    try:
        if not (1 <= limit <= 100):
            raise BadRequestError("--limit must be 1..100")
        if not (1 <= fetch_pages <= 4):
            raise BadRequestError("--pages must be 1..4")
        try:
            window_seconds = parse_window(window)
        except ValueError as e:
            raise BadRequestError(str(e)) from e

        target_sub = endpoints.normalize_subreddit(subreddit) if subreddit else "all"

        # Build the URLs we'll fan out to. /new paginated up to `fetch_pages`,
        # plus optional /rising.
        urls: list[tuple[str, str]] = []  # (url, ttl_key)
        # First /new page
        urls.append(
            (
                endpoints.subreddit_listing(target_sub, "new", limit=100),
                "subreddit.new",
            )
        )
        if include_rising:
            urls.append(
                (
                    endpoints.subreddit_listing(target_sub, "rising", limit=100),
                    "subreddit.rising",
                )
            )

        # Fan out fetches concurrently. Subsequent /new pages added below
        # after we have the first cursor.
        responses = asyncio.run(
            _fetch_all(urls, app_ctx, fetch_pages, target_sub)
        )

        # Aggregate posts; dedupe by id.
        seen: set[str] = set()
        all_posts: list[dict] = []
        warnings: list[str] = []
        for raw in responses:
            if isinstance(raw, dict) and raw.get("error"):
                warnings.append(f"source fetch failed: {raw['error']}")
                continue
            listing = parsers.normalize_post_listing(raw)
            for p in listing["posts"]:
                pid = p.get("id")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                all_posts.append(p)

        ranked = annotate_and_rank(
            all_posts,
            window_seconds=window_seconds,
            min_score=min_score,
        )[:limit]

        envelope = {
            "command": "trending",
            "query": {
                "subreddit": target_sub if subreddit else None,
                "window": window,
                "window_seconds": window_seconds,
                "min_score": min_score,
                "include_rising": include_rising,
                "pages": fetch_pages,
                "limit": limit,
            },
            "results": ranked,
            "stats": {
                "candidates_fetched": len(all_posts),
                "returned": len(ranked),
                "source_failures": len(warnings),
            },
            "warnings": warnings,
        }
        emit(envelope, pretty=app_ctx.pretty)
        if not ranked:
            stderr_hint(
                f"0 trending posts in r/{target_sub} within --window {window} "
                f"and --min-score {min_score}. Try a longer window or lower min-score."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)


async def _fetch_all(
    urls: list[tuple[str, str]],
    app_ctx: AppContext,
    fetch_pages: int,
    sub: str,
) -> list:
    async with AsyncRedditFetcher(
        cache=app_ctx.cache,
        verbose=app_ctx.verbose,
        max_concurrency=4,
        auth=app_ctx.auth,
    ) as fetcher:
        # First-round fetches
        first_coros = [fetcher.fetch(u, k) for (u, k) in urls]
        first = await gather_with_partial_failures(
            first_coros,
            error_handler=lambda e: {"error": str(e)},
        )

        # For pages 2..N of /new, walk the after cursor from the first /new fetch.
        results = list(first)
        if fetch_pages > 1 and first:
            # The first URL was /new.
            new_first = first[0]
            cursor = None
            if isinstance(new_first, dict):
                data = new_first.get("data") if "data" in new_first else None
                if isinstance(data, dict):
                    cursor = data.get("after")
            extra: list = []
            for _ in range(fetch_pages - 1):
                if not cursor:
                    break
                page_url = endpoints.subreddit_listing(
                    sub, "new", limit=100, after=cursor
                )
                try:
                    page = await fetcher.fetch(page_url, "subreddit.new")
                except Exception as e:  # keep partial results visible to callers
                    extra.append({"error": str(e)})
                    break
                extra.append(page)
                cursor = None
                if isinstance(page, dict):
                    data = page.get("data") if "data" in page else None
                    if isinstance(data, dict):
                        cursor = data.get("after")
                if not cursor:
                    break
            results.extend(extra)
        return results
