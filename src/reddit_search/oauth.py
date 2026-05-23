"""OAuth token manager for Reddit's optional auth tiers.

Three tiers, auto-detected at startup:

- ``none`` (default)      : unauth, public ``.json`` endpoints, ~60 req/min.
- ``app_only``            : REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET env vars set;
                            uses the ``client_credentials`` grant; no user
                            context; ~100 req/min; unlocks ``/api/morechildren``.
- ``user``                : refresh token stored in the OS keyring (set by
                            ``reddit-search auth login``); full user context;
                            ~100 req/min; everything ``app_only`` has plus
                            identity/history/private subs the user belongs to.

Tier selection precedence: ``user`` > ``app_only`` > ``none``.
"""

from __future__ import annotations

import base64
import http.server
import os
import secrets
import socket
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from reddit_search import __version__
from reddit_search.cache import RedditCache
from reddit_search.errors import AuthError


AuthTier = Literal["none", "app_only", "user"]


# Reddit OAuth endpoints (these are NOT the .json endpoints — token exchange
# uses www.reddit.com regardless of which base API URL we'll use afterwards).
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
AUTHORIZE_URL = "https://www.reddit.com/api/v1/authorize"

# Localhost redirect for the user-context login flow. Users MUST set this
# exact URI on their Reddit OAuth app's settings page.
LOGIN_REDIRECT_HOST = "127.0.0.1"
LOGIN_REDIRECT_PORT = 65010
LOGIN_REDIRECT_URI = f"http://{LOGIN_REDIRECT_HOST}:{LOGIN_REDIRECT_PORT}/callback"

# OAuth scopes we request for the user tier. Conservative: read content and
# identify the user, plus history for future user-data features.
DEFAULT_SCOPES = "read identity history"

# Keyring service identifiers.
KEYRING_SERVICE = "reddit-search"
KEYRING_REFRESH_KEY_TPL = "refresh_token:{client_id}"

# Diskcache key templates for access tokens (tokens last ~1h; cache them under
# our normal diskcache so a fresh CLI process within the lifetime reuses them).
ACCESS_TOKEN_KEY_TPL = "oauth.access_token:{tier}:{client_id}"

USER_AGENT = (
    f"reddit-search/{__version__} (agent-research CLI; "
    f"+https://github.com/muneebhashone/reddit-search)"
)


# ---------------------------------------------------------------------- AuthState


@dataclass
class AuthState:
    """Resolved auth tier + token info passed to the HTTP layer.

    For ``tier == "none"`` all the token fields are ``None``.
    """

    tier: AuthTier = "none"
    access_token: str | None = None
    expires_at: float = 0.0
    scope: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    refresh_token: str | None = None
    rate_limit_per_min: int = 60
    fallback_used: bool = False
    warning: str | None = None

    @property
    def is_authed(self) -> bool:
        return self.tier != "none" and bool(self.access_token)

    def authorization_header(self) -> str | None:
        if not self.is_authed:
            return None
        return f"bearer {self.access_token}"


# ---------------------------------------------------------------------- Refresh token storage


def _file_fallback_path() -> Path:
    base = Path.home() / ".config" / "reddit-search"
    base.mkdir(parents=True, exist_ok=True)
    return base / "refresh-token.json"


def _load_refresh_token_file(client_id: str) -> str | None:
    p = _file_fallback_path()
    if not p.exists():
        return None
    try:
        import json

        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data.get(client_id)


def _save_refresh_token_file(client_id: str, refresh_token: str) -> None:
    import json

    p = _file_fallback_path()
    data: dict[str, str] = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
    data[client_id] = refresh_token
    p.write_text(json.dumps(data), encoding="utf-8")
    # Best-effort chmod 0600 (POSIX). Silent no-op on Windows.
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def _delete_refresh_token_file(client_id: str) -> bool:
    import json

    p = _file_fallback_path()
    if not p.exists():
        return False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or client_id not in data:
        return False
    del data[client_id]
    if data:
        p.write_text(json.dumps(data), encoding="utf-8")
    else:
        try:
            p.unlink()
        except OSError:
            pass
    return True


def _keyring_get(client_id: str) -> tuple[str | None, bool]:
    """Returns (refresh_token, used_file_fallback)."""
    try:
        import keyring  # type: ignore[import-untyped]

        tok = keyring.get_password(
            KEYRING_SERVICE, KEYRING_REFRESH_KEY_TPL.format(client_id=client_id)
        )
        if tok:
            return tok, False
    except Exception:
        pass
    return _load_refresh_token_file(client_id), True


def _keyring_set(client_id: str, refresh_token: str) -> bool:
    """Returns True if stored to keyring; False if fell back to file."""
    try:
        import keyring  # type: ignore[import-untyped]

        keyring.set_password(
            KEYRING_SERVICE,
            KEYRING_REFRESH_KEY_TPL.format(client_id=client_id),
            refresh_token,
        )
        return True
    except Exception:
        _save_refresh_token_file(client_id, refresh_token)
        return False


def _keyring_delete(client_id: str) -> bool:
    """Try to delete from keyring AND file; return True if either had a token."""
    deleted_any = False
    try:
        import keyring  # type: ignore[import-untyped]

        keyring.delete_password(
            KEYRING_SERVICE, KEYRING_REFRESH_KEY_TPL.format(client_id=client_id)
        )
        deleted_any = True
    except Exception:
        pass
    if _delete_refresh_token_file(client_id):
        deleted_any = True
    return deleted_any


# ---------------------------------------------------------------------- Token operations


def _basic_auth(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _post_token(form: dict[str, str], client_id: str, client_secret: str) -> dict[str, Any]:
    headers = {
        "User-Agent": USER_AGENT,
        "Authorization": _basic_auth(client_id, client_secret),
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }
    try:
        with httpx.Client(timeout=20.0, follow_redirects=True) as c:
            resp = c.post(TOKEN_URL, headers=headers, data=form)
    except httpx.RequestError as e:
        raise AuthError(
            f"Token endpoint unreachable: {e!s}",
            hint="Check network connectivity. The CLI can still run unauthenticated.",
        ) from e

    if resp.status_code == 401:
        raise AuthError(
            "Reddit rejected the OAuth credentials (401).",
            hint=(
                "Verify REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET match the "
                "values shown at https://www.reddit.com/prefs/apps . If the "
                "app is a 'script' type, the secret is the 'secret' field "
                "shown there (NOT your account password)."
            ),
        )
    if resp.status_code >= 400:
        raise AuthError(
            f"Token endpoint returned {resp.status_code}.",
            hint=f"Body: {resp.text[:200]}",
        )
    try:
        body = resp.json()
    except ValueError as e:
        raise AuthError(
            "Token endpoint returned non-JSON.",
            hint=f"Body: {resp.text[:200]}",
        ) from e
    if "access_token" not in body:
        raise AuthError(
            "Token response missing access_token.",
            hint=f"Body: {body!r}",
        )
    return body


def fetch_app_only_token(client_id: str, client_secret: str) -> dict[str, Any]:
    return _post_token(
        {"grant_type": "client_credentials"}, client_id, client_secret
    )


def refresh_access_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    return _post_token(
        {"grant_type": "refresh_token", "refresh_token": refresh_token},
        client_id,
        client_secret,
    )


def exchange_code(
    client_id: str, client_secret: str, code: str, redirect_uri: str
) -> dict[str, Any]:
    return _post_token(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
        client_id,
        client_secret,
    )


# ---------------------------------------------------------------------- Access-token cache


def _cached_access_token(
    cache: RedditCache | None, tier: AuthTier, client_id: str
) -> tuple[str | None, float]:
    if cache is None or not cache.enabled:
        return None, 0.0
    key = ACCESS_TOKEN_KEY_TPL.format(tier=tier, client_id=client_id)
    body = cache.get(key)
    if not isinstance(body, dict):
        return None, 0.0
    tok = body.get("access_token")
    exp = float(body.get("expires_at") or 0.0)
    if not tok or exp <= time.time():
        return None, 0.0
    return tok, exp


def _store_access_token(
    cache: RedditCache | None,
    tier: AuthTier,
    client_id: str,
    token: str,
    expires_at: float,
    scope: str | None,
) -> None:
    if cache is None or not cache.enabled:
        return
    key = ACCESS_TOKEN_KEY_TPL.format(tier=tier, client_id=client_id)
    ttl = max(int(expires_at - time.time()) - 30, 60)
    cache.set(
        key,
        {"access_token": token, "expires_at": expires_at, "scope": scope},
        ttl=ttl,
    )


def _evict_access_token(cache: RedditCache | None, tier: AuthTier, client_id: str) -> None:
    if cache is None:
        return
    key = ACCESS_TOKEN_KEY_TPL.format(tier=tier, client_id=client_id)
    # diskcache exposes .delete via the underlying _dc; use set with ttl=0 if unavailable.
    try:
        cache._dc.delete(RedditCache.make_key(key))  # type: ignore[attr-defined]
    except Exception:
        pass


# ---------------------------------------------------------------------- Tier detection


def detect_auth_tier(
    cache: RedditCache | None, *, verbose: bool = False
) -> AuthState:
    """Inspect env + keyring, fetch/refresh tokens as needed, return AuthState.

    Soft-failure semantics: if creds *are* set but token fetch fails, we emit
    a stderr warning and return ``tier='none'`` rather than crashing the CLI.
    The caller can still do unauth work. The ``auth status`` and ``auth test``
    commands surface the failure explicitly.
    """
    client_id = os.environ.get("REDDIT_CLIENT_ID", "").strip() or None
    client_secret = os.environ.get("REDDIT_CLIENT_SECRET", "").strip() or None

    if not client_id:
        return AuthState(tier="none", rate_limit_per_min=60)

    # If a refresh token exists in keyring/file for this client_id → Tier 2.
    refresh_tok, _used_file = _keyring_get(client_id)
    if refresh_tok and client_secret:
        try:
            tok, exp = _cached_access_token(cache, "user", client_id)
            if tok:
                return AuthState(
                    tier="user",
                    access_token=tok,
                    expires_at=exp,
                    client_id=client_id,
                    client_secret=client_secret,
                    refresh_token=refresh_tok,
                    rate_limit_per_min=100,
                )
            body = refresh_access_token(client_id, client_secret, refresh_tok)
            tok = body["access_token"]
            expires_at = time.time() + float(body.get("expires_in", 3600))
            scope = body.get("scope")
            # Reddit sometimes returns a NEW refresh token on refresh; persist it.
            new_refresh = body.get("refresh_token")
            if new_refresh and new_refresh != refresh_tok:
                _keyring_set(client_id, new_refresh)
                refresh_tok = new_refresh
            _store_access_token(cache, "user", client_id, tok, expires_at, scope)
            return AuthState(
                tier="user",
                access_token=tok,
                expires_at=expires_at,
                scope=scope,
                client_id=client_id,
                client_secret=client_secret,
                refresh_token=refresh_tok,
                rate_limit_per_min=100,
            )
        except AuthError as e:
            if verbose:
                sys.stderr.write(
                    f"[reddit-search] user-tier auth failed: {e.message}; "
                    f"falling back to app-only.\n"
                )

    # Tier 1 (app-only) requires both client_id and client_secret.
    if client_secret:
        try:
            tok, exp = _cached_access_token(cache, "app_only", client_id)
            if tok:
                return AuthState(
                    tier="app_only",
                    access_token=tok,
                    expires_at=exp,
                    client_id=client_id,
                    client_secret=client_secret,
                    rate_limit_per_min=100,
                )
            body = fetch_app_only_token(client_id, client_secret)
            tok = body["access_token"]
            expires_at = time.time() + float(body.get("expires_in", 3600))
            scope = body.get("scope")
            _store_access_token(
                cache, "app_only", client_id, tok, expires_at, scope
            )
            return AuthState(
                tier="app_only",
                access_token=tok,
                expires_at=expires_at,
                scope=scope,
                client_id=client_id,
                client_secret=client_secret,
                rate_limit_per_min=100,
            )
        except AuthError as e:
            return AuthState(
                tier="none",
                client_id=client_id,
                rate_limit_per_min=60,
                fallback_used=True,
                warning=f"app-only auth failed: {e.message}",
            )

    return AuthState(
        tier="none",
        client_id=client_id,
        rate_limit_per_min=60,
        fallback_used=True,
        warning="REDDIT_CLIENT_ID set but REDDIT_CLIENT_SECRET missing; cannot authenticate.",
    )


def refresh_or_acquire(auth: AuthState, cache: RedditCache | None) -> AuthState:
    """Used by the HTTP client on a 401: refresh the token (or re-acquire
    app-only) and return an updated AuthState. Raises AuthError if recovery
    fails; the client converts that into an outward-facing error envelope.
    """
    if not auth.client_id or not auth.client_secret:
        raise AuthError(
            "401 from Reddit but no credentials available to refresh.",
            hint="Set REDDIT_CLIENT_ID/SECRET or run `reddit-search auth login`.",
        )
    _evict_access_token(cache, auth.tier, auth.client_id)
    if auth.tier == "user" and auth.refresh_token:
        body = refresh_access_token(auth.client_id, auth.client_secret, auth.refresh_token)
    elif auth.tier == "app_only":
        body = fetch_app_only_token(auth.client_id, auth.client_secret)
    else:
        raise AuthError(
            f"Cannot refresh tier={auth.tier!r}.",
        )
    tok = body["access_token"]
    expires_at = time.time() + float(body.get("expires_in", 3600))
    scope = body.get("scope") or auth.scope
    new_refresh = body.get("refresh_token") if auth.tier == "user" else None
    if new_refresh and new_refresh != auth.refresh_token:
        _keyring_set(auth.client_id, new_refresh)
    _store_access_token(cache, auth.tier, auth.client_id, tok, expires_at, scope)
    return AuthState(
        tier=auth.tier,
        access_token=tok,
        expires_at=expires_at,
        scope=scope,
        client_id=auth.client_id,
        client_secret=auth.client_secret,
        refresh_token=new_refresh or auth.refresh_token,
        rate_limit_per_min=auth.rate_limit_per_min,
    )


# ---------------------------------------------------------------------- Login (browser) flow


_LOGIN_SUCCESS_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>reddit-search login</title>
<style>body{font-family:system-ui,sans-serif;max-width:480px;margin:80px auto;padding:0 16px;color:#111}
h1{font-weight:600;font-size:1.4rem}p{color:#444}</style></head>
<body><h1>Login complete</h1>
<p>You can close this tab. <code>reddit-search</code> has captured the
authorization code and is exchanging it for a token.</p></body></html>
"""


class _CallbackResult:
    def __init__(self) -> None:
        self.code: str | None = None
        self.state: str | None = None
        self.error: str | None = None


def _make_callback_handler(
    expected_state: str, result: _CallbackResult, stop_evt: threading.Event
):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # silence default
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                result.error = qs["error"][0]
            else:
                code = qs.get("code", [None])[0]
                state = qs.get("state", [None])[0]
                if state != expected_state:
                    result.error = "state_mismatch"
                else:
                    result.code = code
                    result.state = state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(_LOGIN_SUCCESS_HTML.encode("utf-8"))
            stop_evt.set()

    return Handler


def login_flow(
    client_id: str,
    client_secret: str,
    *,
    scopes: str = DEFAULT_SCOPES,
    timeout_seconds: float = 180.0,
    cache: RedditCache | None = None,
) -> dict[str, Any]:
    """Run the browser-based authorization-code flow and persist a refresh token.

    Returns a dict suitable for stdout: scopes granted, expiry, where the
    refresh token was stored, rate-limit ceiling.
    """
    # Bind socket up front; if the port is in use, fail fast with a clear msg.
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((LOGIN_REDIRECT_HOST, LOGIN_REDIRECT_PORT))
        sock.close()
    except OSError as e:
        raise AuthError(
            f"Port {LOGIN_REDIRECT_PORT} is in use; cannot start the OAuth callback server.",
            hint="Stop the other process using this port and retry. See `reddit-search skill oauth-setup` for setup details.",
        ) from e

    state = secrets.token_hex(16)
    result = _CallbackResult()
    stop_evt = threading.Event()
    handler_cls = _make_callback_handler(state, result, stop_evt)
    server = http.server.HTTPServer(
        (LOGIN_REDIRECT_HOST, LOGIN_REDIRECT_PORT), handler_cls
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    authorize_url = (
        AUTHORIZE_URL
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "state": state,
                "redirect_uri": LOGIN_REDIRECT_URI,
                "duration": "permanent",
                "scope": scopes,
            }
        )
    )

    sys.stderr.write(f"[reddit-search] Opening browser for Reddit OAuth login...\n")
    sys.stderr.write(f"[reddit-search] If your browser doesn't open, paste this URL:\n")
    sys.stderr.write(f"  {authorize_url}\n")
    sys.stderr.flush()
    try:
        webbrowser.open(authorize_url)
    except Exception:
        pass  # User can paste the URL manually.

    finished = stop_evt.wait(timeout=timeout_seconds)
    server.shutdown()
    server.server_close()

    if not finished:
        raise AuthError(
            "Login flow timed out before Reddit redirected back.",
            hint="Retry `reddit-search auth login`. Make sure your Reddit app's redirect_uri is exactly " + LOGIN_REDIRECT_URI,
        )
    if result.error:
        raise AuthError(
            f"Authorization failed: {result.error}",
            hint="If 'state_mismatch', retry. If 'access_denied', the user clicked 'Decline'. See `reddit-search skill oauth-setup`.",
        )
    if not result.code:
        raise AuthError("No code returned from Reddit.")

    body = exchange_code(client_id, client_secret, result.code, LOGIN_REDIRECT_URI)
    if "refresh_token" not in body:
        raise AuthError(
            "Reddit response did not include a refresh_token.",
            hint="The authorize URL must include duration=permanent (the CLI does this by default; this likely indicates an upstream Reddit change).",
        )
    refresh_token = body["refresh_token"]
    access_token = body["access_token"]
    expires_in = float(body.get("expires_in", 3600))
    scope = body.get("scope")
    used_keyring = _keyring_set(client_id, refresh_token)
    expires_at = time.time() + expires_in
    _store_access_token(cache, "user", client_id, access_token, expires_at, scope)
    return {
        "stored_in": "keyring" if used_keyring else "file",
        "file_path": None if used_keyring else str(_file_fallback_path()),
        "scope": scope,
        "expires_in_seconds": int(expires_in),
        "tier": "user",
        "rate_limit_per_min": 100,
    }


def logout(client_id: str | None, cache: RedditCache | None) -> bool:
    """Delete the stored refresh token (and the cached access token).

    If ``client_id`` is None, read it from env. Returns True if anything
    was actually deleted.
    """
    cid = client_id or os.environ.get("REDDIT_CLIENT_ID", "").strip() or None
    if not cid:
        return False
    deleted = _keyring_delete(cid)
    _evict_access_token(cache, "user", cid)
    _evict_access_token(cache, "app_only", cid)
    return deleted
