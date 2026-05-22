"""`reddit-search cache <stats|clear|info>` - manage the on-disk cache."""

from __future__ import annotations

import typer

from reddit_search.cache import TTL, cache_dir
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error


def cache_command(
    ctx: typer.Context,
    action: str = typer.Argument(
        "stats",
        help="Action: stats | clear | info.",
    ),
) -> None:
    """Manage the on-disk cache (~/.cache/reddit-search/)."""
    app_ctx: AppContext = ctx.obj
    try:
        if action == "stats":
            stats = app_ctx.cache.stats()
            envelope = {"command": "cache", "action": "stats", "stats": stats}
            emit(envelope, pretty=app_ctx.pretty)
        elif action == "clear":
            removed = app_ctx.cache.clear()
            envelope = {
                "command": "cache",
                "action": "clear",
                "removed_entries": removed,
                "directory": str(cache_dir()),
            }
            emit(envelope, pretty=app_ctx.pretty)
        elif action == "info":
            envelope = {
                "command": "cache",
                "action": "info",
                "directory": str(cache_dir()),
                "ttl_profile_seconds": dict(TTL),
                "notes": [
                    "Cache keys are SHA1 of the full URL (incl. raw_json=1 and sorted params).",
                    "Use --no-cache (global) to bypass cache for one invocation.",
                    "Use `reddit-search cache clear` to wipe.",
                ],
            }
            emit(envelope, pretty=app_ctx.pretty)
        else:
            raise BadRequestError(
                f"Unknown cache action: {action!r}",
                hint="Use: stats | clear | info",
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
