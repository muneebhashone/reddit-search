"""`reddit-search pain-points <subreddit | --topic>` - find pain-keyword matches.

This is a thin signal filter: it pulls high-engagement posts/comments and keeps
the ones matching a curated regex of pain expressions ("I wish", "frustrating",
"why is there no", "tired of", etc.). It does NOT classify or score signals
semantically - the calling agent does that with its own reasoning.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import typer

from reddit_search import endpoints, parsers
from reddit_search.concurrent import AsyncRedditFetcher, gather_with_partial_failures
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint


# Curated pain-keyword patterns. Case-insensitive. Word-boundaries where useful.
# Order matters only for the `matched_patterns` field in the output.
_PAIN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("wish",            re.compile(r"\bi(?:'m| am)? (?:really )?wish(?:ing|ed)?\b|\bi wish\b", re.I)),
    ("hate",            re.compile(r"\b(i (?:really )?hate|i (?:absolutely )?can'?t stand)\b", re.I)),
    ("frustrating",     re.compile(r"\bfrustrat(?:ing|ed|ion)\b", re.I)),
    ("annoying",        re.compile(r"\b(annoy(?:ing|ed)|so annoying|drives me (?:nuts|crazy))\b", re.I)),
    ("painful",         re.compile(r"\b(painful|pain in the (?:ass|butt|neck))\b", re.I)),
    ("why is there no", re.compile(r"\bwhy (?:is(?:n'?t)? there|are there) no\b|\bis there (?:any|a) (?:tool|app|service|way) (?:that|to)\b", re.I)),
    ("tired of",        re.compile(r"\b(i'?m (?:so |really )?tired of|sick of|fed up with)\b", re.I)),
    ("does not work",   re.compile(r"\b(does(?:n'?t| not) work|doesn'?t (?:actually )?work|broken|completely broken)\b", re.I)),
    ("looking for",     re.compile(r"\b(looking for|recommendations? for|any (?:good )?alternatives?)\b", re.I)),
    ("struggle",        re.compile(r"\b(struggl(?:e|ing) (?:with|to)|can'?t (?:seem to )?(?:figure out|get))\b", re.I)),
    ("waste",           re.compile(r"\b(waste of (?:time|money)|wasted (?:hours|days|weeks))\b", re.I)),
    ("expensive",       re.compile(r"\b(too expensive|overpriced|costs? a (?:fortune|lot)|paying too much)\b", re.I)),
    ("question",        re.compile(r"^(?:how|why|where|what|when|which|is there|does anyone|has anyone)\b", re.I)),
    ("complaint",       re.compile(r"\b(rant|venting|i (?:just )?(?:can'?t|don'?t want to))\b", re.I)),
    ("feature request", re.compile(r"\b(feature request|feature\s+suggestion|would be (?:great|nice|amazing) (?:if|to))\b", re.I)),
]


def pain_points_command(
    ctx: typer.Context,
    subreddit: str = typer.Argument(
        None,
        help="Subreddit to mine. Either this OR --topic is required.",
    ),
    topic: str = typer.Option(
        None,
        "--topic",
        help="Topic to mine across discovered subreddits. Mutually exclusive with subreddit arg.",
    ),
    time: str = typer.Option(
        "month",
        "--time",
        "-t",
        help="Time filter: hour | day | week | month | year | all.",
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max matched posts to return."),
    min_score: int = typer.Option(
        10,
        "--min-score",
        help="Drop posts below this score before pattern matching.",
    ),
    include_comments: bool = typer.Option(
        False,
        "--include-comments",
        help="Also match against top comments of the candidate posts (token-heavy).",
    ),
    max_subs: int = typer.Option(
        5,
        "--max-subs",
        help="If --topic, max subreddits to discover and mine in parallel.",
    ),
) -> None:
    """Surface posts/comments matching loose pain-keyword patterns. Agent classifies further."""
    app_ctx: AppContext = ctx.obj
    try:
        if not subreddit and not topic:
            raise BadRequestError(
                "Must provide either <subreddit> or --topic.",
                hint="Examples: 'reddit-search pain-points r/saas' or 'reddit-search pain-points --topic \"AI agents\"'",
            )
        if subreddit and topic:
            raise BadRequestError(
                "Pass either <subreddit> or --topic, not both.",
            )
        if time not in endpoints.TIME_FILTERS:
            raise BadRequestError(f"--time must be one of {list(endpoints.TIME_FILTERS)}")
        if not (1 <= limit <= 200):
            raise BadRequestError("--limit must be 1..200")
        if not (1 <= max_subs <= 15):
            raise BadRequestError("--max-subs must be 1..15")
        if min_score < 0:
            raise BadRequestError("--min-score must be >= 0")

        if subreddit:
            result = asyncio.run(
                _mine_subreddit(
                    sub=endpoints.normalize_subreddit(subreddit),
                    app_ctx=app_ctx,
                    time=time,
                    limit=limit,
                    min_score=min_score,
                    include_comments=include_comments,
                )
            )
        else:
            result = asyncio.run(
                _mine_topic(
                    topic=topic,
                    app_ctx=app_ctx,
                    max_subs=max_subs,
                    time=time,
                    limit=limit,
                    min_score=min_score,
                    include_comments=include_comments,
                )
            )

        emit(result, pretty=app_ctx.pretty)
        if not result["results"]:
            stderr_hint(
                "0 pain-keyword matches - try a longer --time (week/month/year), "
                "lower --min-score, or pass --include-comments."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)


def _match_text(text: str) -> list[str]:
    """Return list of pattern labels that matched the text."""
    if not text:
        return []
    matched: list[str] = []
    for label, pat in _PAIN_PATTERNS:
        if pat.search(text):
            matched.append(label)
    return matched


def _score_post(p: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Match against title + selftext. Return (matched_patterns, enriched_post)."""
    title = p.get("title") or ""
    body = p.get("selftext") or ""
    matched = _match_text(title + "\n" + body)
    if not matched:
        return [], p
    p2 = dict(p)
    p2["pain_matches"] = matched
    return matched, p2


async def _mine_subreddit(
    *,
    sub: str,
    app_ctx: AppContext,
    time: str,
    limit: int,
    min_score: int,
    include_comments: bool,
) -> dict[str, Any]:
    async with AsyncRedditFetcher(
        cache=app_ctx.cache,
        verbose=app_ctx.verbose,
        max_concurrency=4,
        auth=app_ctx.auth,
    ) as fetcher:
        # Fetch top + hot in parallel - broader candidate pool.
        urls = [
            (endpoints.subreddit_listing(sub, "top", limit=100, t=time), "subreddit.top"),
            (endpoints.subreddit_listing(sub, "hot", limit=100), "subreddit.hot"),
        ]
        responses = await gather_with_partial_failures(
            [fetcher.fetch(u, k) for (u, k) in urls],
            error_handler=lambda e: {"error": str(e)},
        )
        return await _filter_and_optionally_enrich(
            responses, fetcher, sub_label=sub, limit=limit,
            min_score=min_score, include_comments=include_comments,
            query_echo={"subreddit": sub, "topic": None, "time": time,
                        "limit": limit, "min_score": min_score,
                        "include_comments": include_comments},
        )


async def _mine_topic(
    *,
    topic: str,
    app_ctx: AppContext,
    max_subs: int,
    time: str,
    limit: int,
    min_score: int,
    include_comments: bool,
) -> dict[str, Any]:
    async with AsyncRedditFetcher(
        cache=app_ctx.cache,
        verbose=app_ctx.verbose,
        max_concurrency=5,
        auth=app_ctx.auth,
    ) as fetcher:
        # Discover subs
        discover_url = endpoints.subreddits_search(topic, limit=max_subs * 2)
        discover_raw = await fetcher.fetch(discover_url, "subreddits.search")
        discover_listing = parsers.normalize_subreddit_listing(discover_raw)
        cands = [
            s
            for s in discover_listing["subreddits"]
            if not s.get("over18") and (s.get("subscribers") or 0) >= 1000
        ]
        cands.sort(key=lambda s: (s.get("subscribers") or 0), reverse=True)
        subs = [c["display_name"] for c in cands[:max_subs] if c.get("display_name")]

        # Search each sub for the topic with a high limit; then we'll filter by regex.
        search_coros = [
            fetcher.fetch(
                endpoints.search(topic, subreddit=s, sort="top", t=time, limit=100),
                "search",
            )
            for s in subs
        ]
        # Also a sitewide search to catch hot threads outside the top subs.
        search_coros.append(
            fetcher.fetch(
                endpoints.search(topic, sort="top", t=time, limit=100),
                "search",
            )
        )
        responses = await gather_with_partial_failures(
            search_coros, error_handler=lambda e: {"error": str(e)}
        )

        return await _filter_and_optionally_enrich(
            responses,
            fetcher,
            sub_label=None,
            limit=limit,
            min_score=min_score,
            include_comments=include_comments,
            query_echo={"subreddit": None, "topic": topic, "time": time,
                        "limit": limit, "min_score": min_score,
                        "include_comments": include_comments,
                        "max_subs": max_subs, "discovered": subs},
        )


async def _filter_and_optionally_enrich(
    responses: list[Any],
    fetcher: AsyncRedditFetcher,
    *,
    sub_label: str | None,
    limit: int,
    min_score: int,
    include_comments: bool,
    query_echo: dict[str, Any],
) -> dict[str, Any]:
    seen: set[str] = set()
    matched_posts: list[dict[str, Any]] = []
    warnings: list[str] = []
    for raw in responses:
        if isinstance(raw, dict) and "error" in raw and "kind" not in raw:
            warnings.append(f"source fetch failed: {raw['error']}")
            continue
        listing = parsers.normalize_post_listing(raw)
        for p in listing["posts"]:
            if (p.get("score") or 0) < min_score:
                continue
            pid = p.get("id")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            matched_labels, enriched = _score_post(p)
            if matched_labels:
                matched_posts.append(enriched)

    # Sort by score descending; cap.
    matched_posts.sort(key=lambda p: int(p.get("score") or 0), reverse=True)
    matched_posts = matched_posts[:limit]

    # Optionally fetch top comments per matched post and mine those too.
    comment_hits: list[dict[str, Any]] = []
    if include_comments and matched_posts:
        # Cap to avoid runaway request counts: top 10 of the already-filtered list.
        targets = matched_posts[: min(10, len(matched_posts))]
        urls = [
            endpoints.post_with_comments(
                p.get("subreddit"), p.get("id"), limit=30, depth=3, sort="top"
            )
            for p in targets
            if p.get("id")
        ]
        cm_responses = await gather_with_partial_failures(
            [fetcher.fetch(u, "comments") for u in urls],
            error_handler=lambda e: {"error": str(e)},
        )
        for p, raw in zip(targets, cm_responses):
            if isinstance(raw, dict) and "error" in raw and "kind" not in raw:
                warnings.append(
                    f"comment enrichment failed for post {p.get('id')}: {raw['error']}"
                )
                continue
            parsed = parsers.parse_post_with_comments(raw)
            for c in parsed.get("comments", []):
                matched_labels = _match_text(c.get("body") or "")
                if matched_labels:
                    comment_hits.append(
                        {
                            "post_id": p.get("id"),
                            "post_title": p.get("title"),
                            "subreddit": p.get("subreddit"),
                            "comment_id": c.get("id"),
                            "author": c.get("author"),
                            "body": c.get("body"),
                            "score": c.get("score"),
                            "permalink": c.get("permalink"),
                            "pain_matches": matched_labels,
                        }
                    )

    return {
        "command": "pain-points",
        "query": query_echo,
        "results": matched_posts,
        "comment_matches": comment_hits,
        "stats": {
            "post_matches": len(matched_posts),
            "comment_matches": len(comment_hits),
            "source_failures": len(
                [w for w in warnings if w.startswith("source fetch failed")]
            ),
            "comment_fetch_failures": len(
                [w for w in warnings if w.startswith("comment enrichment failed")]
            ),
        },
        "warnings": warnings,
        "note": (
            "Matches are based on curated keyword regex only. "
            "The calling agent should classify each match semantically "
            "(complaint vs feature request vs question vs money talk) "
            "using the full post/comment text."
        ),
    }
