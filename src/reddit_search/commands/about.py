"""`reddit-search about <subreddit>` - fetch subreddit metadata and (optionally) rules."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error


def about_command(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Subreddit name (e.g. 'python' or 'r/python')."),
    rules: bool = typer.Option(
        True, "--rules/--no-rules", help="Also fetch subreddit rules (one extra request)."
    ),
) -> None:
    """Fetch metadata for a subreddit: subscriber count, type, description, rules."""
    app_ctx: AppContext = ctx.obj
    try:
        sub = endpoints.normalize_subreddit(name)
        url = endpoints.subreddit_about(sub)
        raw = app_ctx.client.fetch(url, ttl_key="subreddit.about")
        meta = parsers.normalize_subreddit(raw)

        rules_payload: dict[str, object] | None = None
        if rules:
            try:
                rules_url = endpoints.subreddit_rules(sub)
                rules_raw = app_ctx.client.fetch(rules_url, ttl_key="subreddit.about")
                rules_payload = {
                    "rules": rules_raw.get("rules") if isinstance(rules_raw, dict) else None,
                    "site_rules": (
                        rules_raw.get("site_rules") if isinstance(rules_raw, dict) else None
                    ),
                }
            except RedditError as e:
                rules_payload = {"error": e.envelope()["error"]}

        envelope = {
            "command": "about",
            "query": {"subreddit": sub, "include_rules": rules},
            "subreddit": meta,
            "rules": rules_payload,
            "warnings": [],
        }
        emit(envelope, pretty=app_ctx.pretty)
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)
