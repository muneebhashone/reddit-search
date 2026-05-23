"""`reddit-search auth <status|test|login|logout>` - manage optional OAuth."""

from __future__ import annotations

import os
import time

import typer

from reddit_search import endpoints, oauth
from reddit_search.context import AppContext
from reddit_search.errors import AuthError, BadRequestError, RedditError
from reddit_search.output import emit, emit_error


_ACTIONS = ("status", "test", "login", "logout")


def auth_command(
    ctx: typer.Context,
    action: str = typer.Argument(
        "status",
        help="Action: status | test | login | logout.",
    ),
) -> None:
    """Inspect or change the OAuth auth state.

    Tier is auto-detected at every CLI invocation from env vars
    (REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET) and the OS keyring.
    """
    app_ctx: AppContext = ctx.obj
    try:
        if action not in _ACTIONS:
            raise BadRequestError(
                f"Unknown auth action: {action!r}",
                hint=f"Use one of: {', '.join(_ACTIONS)}",
            )
        if action == "status":
            _auth_status(app_ctx)
        elif action == "test":
            _auth_test(app_ctx)
        elif action == "login":
            _auth_login(app_ctx)
        elif action == "logout":
            _auth_logout(app_ctx)
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)


def _auth_status(app_ctx: AppContext) -> None:
    auth = app_ctx.auth
    client_id_present = bool(os.environ.get("REDDIT_CLIENT_ID", "").strip())
    client_secret_present = bool(os.environ.get("REDDIT_CLIENT_SECRET", "").strip())
    has_refresh = False
    if auth.client_id:
        tok, _ = oauth._keyring_get(auth.client_id)
        has_refresh = bool(tok)
    expires_in: int | None = None
    if auth.expires_at:
        expires_in = max(0, int(auth.expires_at - time.time()))

    hints: list[str] = []
    if auth.tier == "none":
        if not client_id_present:
            hints.append(
                "Set REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET to enable Tier 1 "
                "(app-only). See `reddit-search skill oauth-setup`."
            )
        elif not client_secret_present:
            hints.append("REDDIT_CLIENT_SECRET is missing for the script app.")
        if auth.warning:
            hints.append(auth.warning)
    elif auth.tier == "app_only":
        hints.append(
            "Tier 1 (app-only) active. For user-context (Tier 2), run "
            "`reddit-search auth login`."
        )
    elif auth.tier == "user":
        hints.append("Tier 2 (user) active. Full OAuth access.")

    envelope = {
        "command": "auth",
        "action": "status",
        "tier": auth.tier,
        "rate_limit_per_min": auth.rate_limit_per_min,
        "scope": auth.scope,
        "expires_in_seconds": expires_in,
        "has_refresh_token": has_refresh,
        "client_id_present": client_id_present,
        "client_secret_present": client_secret_present,
        "fallback_used": auth.fallback_used,
        "warning": auth.warning,
        "hints": hints,
    }
    emit(envelope, pretty=app_ctx.pretty)


def _auth_test(app_ctx: AppContext) -> None:
    """Make one authenticated call to verify creds actually work.

    - Tier 2 (user): GET /api/v1/me - returns the authed user's profile.
    - Tier 1 (app-only): GET /api/trending_subreddits.json - public-ish, but
      we hit it via the bearer-tokened client to exercise the OAuth path.
    - Tier 0 (none): GET /r/announcements/about.json - simple unauth sanity check.
    """
    auth = app_ctx.auth
    try:
        if auth.tier == "user":
            url = endpoints.me_endpoint()
            data = app_ctx.client.fetch(url, ttl_key="user.about")
            envelope = {
                "command": "auth",
                "action": "test",
                "tier": "user",
                "ok": True,
                "me": {
                    "name": data.get("name") if isinstance(data, dict) else None,
                    "id": data.get("id") if isinstance(data, dict) else None,
                    "total_karma": (
                        data.get("total_karma") if isinstance(data, dict) else None
                    ),
                    "verified_email": (
                        data.get("has_verified_email")
                        if isinstance(data, dict)
                        else None
                    ),
                },
            }
        elif auth.tier == "app_only":
            url = endpoints.trending_subreddits()
            data = app_ctx.client.fetch(url, ttl_key="trending.subreddits")
            sample = []
            if isinstance(data, dict):
                names = data.get("subreddit_names")
                if isinstance(names, list):
                    sample = names[:5]
            envelope = {
                "command": "auth",
                "action": "test",
                "tier": "app_only",
                "ok": True,
                "trending_subreddits_sample": sample,
            }
        else:
            url = endpoints.subreddit_about("announcements")
            data = app_ctx.client.fetch(url, ttl_key="subreddit.about")
            envelope = {
                "command": "auth",
                "action": "test",
                "tier": "none",
                "ok": True,
                "note": (
                    "Unauthenticated tier. Set REDDIT_CLIENT_ID/SECRET to "
                    "unlock app-only OAuth."
                ),
                "probe_result": {
                    "kind": data.get("kind") if isinstance(data, dict) else None,
                },
            }
        emit(envelope, pretty=app_ctx.pretty)
    except RedditError as e:
        env = {
            "command": "auth",
            "action": "test",
            "tier": auth.tier,
            "ok": False,
            "error": e.envelope()["error"],
        }
        emit(env, pretty=app_ctx.pretty)
        raise typer.Exit(code=e.exit_code) from e


def _auth_login(app_ctx: AppContext) -> None:
    client_id = os.environ.get("REDDIT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("REDDIT_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise AuthError(
            "REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET must be set before running login.",
            hint=(
                "Create a 'script' app at https://www.reddit.com/prefs/apps "
                "with redirect URI exactly: " + oauth.LOGIN_REDIRECT_URI
                + ". See `reddit-search skill oauth-setup` for details."
            ),
        )
    result = oauth.login_flow(client_id, client_secret, cache=app_ctx.cache)
    envelope = {
        "command": "auth",
        "action": "login",
        "ok": True,
        **result,
        "client_id_suffix": client_id[-4:],
    }
    emit(envelope, pretty=app_ctx.pretty)


def _auth_logout(app_ctx: AppContext) -> None:
    deleted = oauth.logout(app_ctx.auth.client_id, app_ctx.cache)
    envelope = {
        "command": "auth",
        "action": "logout",
        "deleted": deleted,
    }
    emit(envelope, pretty=app_ctx.pretty)
