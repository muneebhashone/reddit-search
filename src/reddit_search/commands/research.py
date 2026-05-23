"""`reddit-search research <topic>` - multi-subreddit topic aggregation.

Flow:
  1. Discover top N subreddits matching the topic (subreddits/search.json).
  2. In parallel, run /r/<sub>/search.json?q=<topic> in each subreddit AND a
     site-wide search /search.json?q=<topic>.
  3. Merge, dedupe by post ID, sort by score (or velocity if --by velocity).
  4. Optionally fetch comments for the top K results.

This is the agent's one-shot "what's the Reddit signal on <topic>" command.
"""

from __future__ import annotations

import asyncio
from typing import Any

import typer

from reddit_search import endpoints, parsers
from reddit_search.concurrent import AsyncRedditFetcher, gather_with_partial_failures
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint
from reddit_search.velocity import annotate_and_rank


def research_command(
    ctx: typer.Context,
    topic: str = typer.Argument(..., help="Topic, query, or keywords to research."),
    max_subs: int = typer.Option(
        5,
        "--max-subs",
        help="Max subreddits to search in (1-15). Higher = more thorough, slower.",
    ),
    posts_per_sub: int = typer.Option(
        10,
        "--posts-per-sub",
        help="Posts to pull per subreddit (1-50).",
    ),
    time: str = typer.Option(
        "month",
        "--time",
        "-t",
        help="Time filter: hour | day | week | month | year | all.",
    ),
    sort: str = typer.Option(
        "relevance",
        "--sort",
        help="Search sort within each subreddit: relevance | top | hot | new | comments.",
    ),
    include_sitewide: bool = typer.Option(
        True,
        "--include-sitewide/--no-sitewide",
        help="Also run a site-wide search and merge results.",
    ),
    include_comments: bool = typer.Option(
        False,
        "--include-comments",
        help="For the top results, also fetch top comments (token-heavy).",
    ),
    top_comments_for: int = typer.Option(
        5,
        "--top-comments-for",
        help="If --include-comments, how many top posts to enrich with comments.",
    ),
    rank_by: str = typer.Option(
        "score",
        "--rank-by",
        help="Final ranking: score | velocity | comments.",
    ),
    seed_subs: str = typer.Option(
        None,
        "--seed-subs",
        help="Comma-separated subreddit names to use INSTEAD of discovery (skip the discover step).",
    ),
) -> None:
    """Multi-subreddit research aggregator. One call -> curated Reddit signal."""
    app_ctx: AppContext = ctx.obj
    try:
        if not (1 <= max_subs <= 15):
            raise BadRequestError("--max-subs must be 1..15")
        if not (1 <= posts_per_sub <= 50):
            raise BadRequestError("--posts-per-sub must be 1..50")
        if not (0 <= top_comments_for <= 50):
            raise BadRequestError("--top-comments-for must be 0..50")
        if time not in endpoints.TIME_FILTERS:
            raise BadRequestError(
                f"--time must be one of {list(endpoints.TIME_FILTERS)}"
            )
        if sort not in endpoints.SEARCH_SORTS:
            raise BadRequestError(
                f"--sort must be one of {list(endpoints.SEARCH_SORTS)}"
            )
        if rank_by not in ("score", "velocity", "comments"):
            raise BadRequestError("--rank-by must be score | velocity | comments")

        result = asyncio.run(
            _research(
                topic=topic,
                app_ctx=app_ctx,
                max_subs=max_subs,
                posts_per_sub=posts_per_sub,
                time=time,
                sort=sort,
                include_sitewide=include_sitewide,
                include_comments=include_comments,
                top_comments_for=top_comments_for,
                rank_by=rank_by,
                seed_subs=seed_subs,
            )
        )

        emit(result, pretty=app_ctx.pretty)
        if not result["results"]:
            stderr_hint(
                "0 aggregated results - try --time year, increase --max-subs, "
                "or --sort top."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)


async def _research(
    *,
    topic: str,
    app_ctx: AppContext,
    max_subs: int,
    posts_per_sub: int,
    time: str,
    sort: str,
    include_sitewide: bool,
    include_comments: bool,
    top_comments_for: int,
    rank_by: str,
    seed_subs: str | None,
) -> dict[str, Any]:
    async with AsyncRedditFetcher(
        cache=app_ctx.cache,
        verbose=app_ctx.verbose,
        max_concurrency=5,
        auth=app_ctx.auth,
    ) as fetcher:
        warnings: list[str] = []

        # Step 1: subreddits to search
        if seed_subs:
            subs = [s.strip() for s in seed_subs.split(",") if s.strip()]
            subs = [endpoints.normalize_subreddit(s) for s in subs][:max_subs]
            discover_result: list[dict[str, Any]] = []
        else:
            discover_url = endpoints.subreddits_search(topic, limit=max_subs * 2)
            discover_raw = await fetcher.fetch(discover_url, "subreddits.search")
            discover_listing = parsers.normalize_subreddit_listing(discover_raw)
            # Filter out NSFW and very small subs; pick top max_subs by subscribers.
            cands = [
                s
                for s in discover_listing["subreddits"]
                if not s.get("over18") and (s.get("subscribers") or 0) >= 1000
            ]
            cands.sort(key=lambda s: (s.get("subscribers") or 0), reverse=True)
            cands = cands[:max_subs]
            subs = [s["display_name"] for s in cands if s.get("display_name")]
            discover_result = cands

            if not subs:
                warnings.append(
                    f"discover step found no qualifying subreddits for {topic!r}; "
                    "falling back to site-wide search only."
                )

        # Step 2: search within each subreddit + optional site-wide
        search_coros: list = []
        search_labels: list[str] = []
        for sub in subs:
            url = endpoints.search(
                topic,
                subreddit=sub,
                sort=sort,
                t=time,
                limit=posts_per_sub,
            )
            search_coros.append(fetcher.fetch(url, "search"))
            search_labels.append(sub)
        if include_sitewide:
            url = endpoints.search(
                topic,
                sort=sort,
                t=time,
                limit=posts_per_sub,
            )
            search_coros.append(fetcher.fetch(url, "search"))
            search_labels.append("__sitewide__")

        search_responses = await gather_with_partial_failures(
            search_coros,
            error_handler=lambda e: {"error": str(e)},
        )

        # Aggregate
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        per_sub_counts: dict[str, int] = {}
        for label, raw in zip(search_labels, search_responses):
            if isinstance(raw, dict) and "error" in raw and "kind" not in raw:
                warnings.append(f"search in r/{label} failed: {raw['error']}")
                continue
            listing = parsers.normalize_post_listing(raw)
            for p in listing["posts"]:
                pid = p.get("id")
                if not pid or pid in seen:
                    continue
                seen.add(pid)
                p["_source"] = "sitewide" if label == "__sitewide__" else label
                merged.append(p)
            per_sub_counts[label] = len(listing["posts"])

        # Rank
        if rank_by == "velocity":
            merged = annotate_and_rank(merged, window_seconds=None, min_score=0)
        elif rank_by == "comments":
            merged.sort(key=lambda p: int(p.get("num_comments") or 0), reverse=True)
        else:  # score
            merged.sort(key=lambda p: int(p.get("score") or 0), reverse=True)

        # Optionally fetch comments for top N
        comment_data: list[dict[str, Any]] = []
        if include_comments and merged:
            top_n = merged[: max(0, top_comments_for)]
            comment_coros = []
            for p in top_n:
                pid = p.get("id")
                sub = p.get("subreddit")
                if not pid:
                    continue
                url = endpoints.post_with_comments(
                    sub, pid, limit=15, depth=4, sort="top"
                )
                comment_coros.append(fetcher.fetch(url, "comments"))
            cm_responses = await gather_with_partial_failures(
                comment_coros,
                error_handler=lambda e: {"error": str(e)},
            )
            for p, raw in zip(top_n, cm_responses):
                if isinstance(raw, dict) and "error" in raw and "kind" not in raw:
                    warnings.append(
                        f"comment enrichment failed for post {p.get('id')}: {raw['error']}"
                    )
                    continue
                parsed = parsers.parse_post_with_comments(raw)
                comment_data.append(
                    {
                        "post_id": p.get("id"),
                        "subreddit": p.get("subreddit"),
                        "comments": parsed.get("comments", []),
                        "comment_stats": parsed.get("comment_stats", {}),
                    }
                )

        return {
            "command": "research",
            "query": {
                "topic": topic,
                "max_subs": max_subs,
                "posts_per_sub": posts_per_sub,
                "time": time,
                "sort": sort,
                "include_sitewide": include_sitewide,
                "include_comments": include_comments,
                "top_comments_for": top_comments_for if include_comments else None,
                "rank_by": rank_by,
                "seed_subs": seed_subs,
            },
            "subreddits_searched": subs,
            "discovered_subreddits": discover_result,
            "results": merged,
            "comments_for_top": comment_data,
            "stats": {
                "total_unique_posts": len(merged),
                "per_source_counts": per_sub_counts,
            },
            "warnings": warnings,
        }
