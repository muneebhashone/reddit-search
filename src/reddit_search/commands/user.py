"""`reddit-search user <name>` - fetch user profile and recent activity."""

from __future__ import annotations

import typer

from reddit_search import endpoints, parsers
from reddit_search.context import AppContext
from reddit_search.errors import BadRequestError, RedditError
from reddit_search.output import emit, emit_error, stderr_hint


def user_command(
    ctx: typer.Context,
    name: str = typer.Argument(..., help="Username (e.g. 'spez' or 'u/spez')."),
    type_: str = typer.Option(
        "overview",
        "--type",
        help="Activity type: submitted | comments | overview (both).",
    ),
    sort: str = typer.Option(
        "new",
        "--sort",
        help="Sort: new | top | hot | controversial.",
    ),
    time: str = typer.Option(
        "all",
        "--time",
        "-t",
        help="Time filter (for top/controversial): hour | day | week | month | year | all.",
    ),
    limit: int = typer.Option(25, "--limit", "-n", help="Max items (1-100)."),
    after: str = typer.Option(None, "--after", help="Pagination cursor."),
    no_about: bool = typer.Option(
        False, "--no-about", help="Skip the profile/about fetch (saves one request)."
    ),
) -> None:
    """Fetch a user's profile and recent posts/comments."""
    app_ctx: AppContext = ctx.obj
    try:
        if type_ not in ("submitted", "comments", "overview"):
            raise BadRequestError("--type must be submitted | comments | overview")
        if sort not in endpoints.USER_SORTS:
            raise BadRequestError(
                f"--sort must be one of {list(endpoints.USER_SORTS)}",
            )
        if time not in endpoints.TIME_FILTERS:
            raise BadRequestError("--time must be one of " + str(list(endpoints.TIME_FILTERS)))
        if not (1 <= limit <= 100):
            raise BadRequestError("--limit must be 1..100")

        username = endpoints.normalize_username(name)

        profile: dict[str, object] | None = None
        if not no_about:
            about_url = endpoints.user_about(username)
            about_raw = app_ctx.client.fetch(about_url, ttl_key="user.about")
            profile = parsers.normalize_user(about_raw)

        params: dict[str, object] = {"limit": limit, "sort": sort}
        if sort in ("top", "controversial"):
            params["t"] = time
        if after:
            params["after"] = after

        list_url = endpoints.user_listing(username, type_, **params)
        list_raw = app_ctx.client.fetch(list_url, ttl_key="user.listing")

        if type_ == "submitted":
            listing = parsers.normalize_post_listing(list_raw)
            items: list[dict[str, object]] = [{"kind": "post", **p} for p in listing["posts"]]
            after_t = listing["after"]
            before_t = listing["before"]
        elif type_ == "comments":
            # Comments use a similar Listing structure with t1 children
            mixed = parsers.normalize_mixed_listing(list_raw)
            items = mixed["items"]
            after_t = mixed["after"]
            before_t = mixed["before"]
        else:  # overview
            mixed = parsers.normalize_mixed_listing(list_raw)
            items = mixed["items"]
            after_t = mixed["after"]
            before_t = mixed["before"]

        envelope = {
            "command": "user",
            "query": {
                "username": username,
                "type": type_,
                "sort": sort,
                "time": time if sort in ("top", "controversial") else None,
                "limit": limit,
                "after": after,
                "include_about": not no_about,
            },
            "profile": profile,
            "items": items,
            "pagination": {
                "after": after_t,
                "before": before_t,
                "count": len(items),
                "has_more": after_t is not None,
            },
            "warnings": [],
        }
        emit(envelope, pretty=app_ctx.pretty)
        if not items:
            stderr_hint(
                f"0 items for u/{username} ({type_}) - account may be suspended, "
                "shadow-banned, or have no recent activity."
            )
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
    except ValueError as e:
        emit_error(BadRequestError(str(e)), pretty=app_ctx.pretty)
