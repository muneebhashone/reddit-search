"""URL builders for Reddit's public .json endpoints.

We use `old.reddit.com` as the canonical base for unauth requests because its
WAF is more permissive for unauthenticated clients (research found ~92%
success vs ~61% on www.reddit.com). When the HTTP client is authed it
transparently rewrites these URLs to ``oauth.reddit.com`` (see
client.rewrite_url_for_auth).

All requests include ``raw_json=1`` to disable HTML entity escaping in
returned bodies.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse, urlencode

BASE = "https://old.reddit.com"
OAUTH_BASE = "https://oauth.reddit.com"

# Sort options
LISTING_SORTS = ("hot", "new", "top", "rising", "controversial")
SEARCH_SORTS = ("relevance", "hot", "top", "new", "comments")
COMMENT_SORTS = ("best", "top", "new", "controversial", "old", "qa", "confidence")
USER_SORTS = ("new", "top", "hot", "controversial")
TIME_FILTERS = ("hour", "day", "week", "month", "year", "all")

_SUBREDDIT_RE = re.compile(r"^[A-Za-z0-9_]{2,21}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,20}$")
_POST_ID_RE = re.compile(r"^[A-Za-z0-9]+$")


def _qs(params: dict[str, Any]) -> str:
    """Build a query string, dropping None values, always including raw_json=1."""
    cleaned: dict[str, Any] = {"raw_json": 1}
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            cleaned[k] = "on" if v else "off"
        else:
            cleaned[k] = v
    return urlencode(cleaned, doseq=False)


def normalize_subreddit(name: str) -> str:
    """Strip leading 'r/', '/r/', leading slash, etc. Return bare name."""
    raw = name.strip()
    is_url = "://" in raw
    if is_url:
        path = urlparse(raw).path
        parts = [p for p in path.split("/") if p]
        if "r" in [p.lower() for p in parts]:
            idx = [p.lower() for p in parts].index("r")
            raw = parts[idx + 1] if idx + 1 < len(parts) else ""
    parts = [p for p in raw.lstrip("/").split("/") if p]
    if parts and parts[0].lower() == "r":
        parts = parts[1:]
    if not is_url and len(parts) > 1:
        raise ValueError(
            "invalid subreddit name; pass a bare subreddit like r/python, not a nested path"
        )
    n = parts[0] if parts else raw.strip("/")
    if not _SUBREDDIT_RE.fullmatch(n):
        raise ValueError(
            "invalid subreddit name; use a bare r/name value with letters, numbers, or underscores"
        )
    return n


def normalize_username(name: str) -> str:
    """Strip leading 'u/', '/u/', '@', etc."""
    raw = name.strip().lstrip("@")
    is_url = "://" in raw
    if is_url:
        path = urlparse(raw).path
        parts = [p for p in path.split("/") if p]
        lowered = [p.lower() for p in parts]
        for marker in ("u", "user"):
            if marker in lowered:
                idx = lowered.index(marker)
                raw = parts[idx + 1] if idx + 1 < len(parts) else ""
                break
    parts = [p for p in raw.lstrip("/").split("/") if p]
    if parts and parts[0].lower() in ("u", "user"):
        parts = parts[1:]
    if not is_url and len(parts) > 1:
        raise ValueError(
            "invalid username; pass a bare username like u/spez, not a nested path"
        )
    n = parts[0] if parts else raw.strip("/")
    if not _USERNAME_RE.fullmatch(n):
        raise ValueError(
            "invalid username; use a bare username with letters, numbers, underscores, or hyphens"
        )
    return n


def extract_post_id(value: str) -> str:
    """Return the bare post ID from various forms a user might pass.

    Accepts:
      - bare ID: 'abc123'
      - fullname: 't3_abc123'
      - permalink: '/r/python/comments/abc123/title/'
      - full URL: 'https://www.reddit.com/r/python/comments/abc123/title/'
      - JSON URL: '.../comments/abc123.json'
    """
    v = value.strip()
    if v.startswith("t3_"):
        v = v[3:]
        if v.endswith(".json"):
            v = v[:-5]
        if not _POST_ID_RE.fullmatch(v):
            raise ValueError("invalid post id")
        return v
    if "://" in v or v.startswith("/"):
        # URL or permalink
        parsed = urlparse(v)
        parts = [p for p in parsed.path.split("/") if p]
        lowered = [p.lower() for p in parts]
        if parsed.netloc.lower().endswith("redd.it") and parts:
            pid = parts[0]
            if pid.endswith(".json"):
                pid = pid[:-5]
            if not _POST_ID_RE.fullmatch(pid):
                raise ValueError("invalid post id in URL")
            return pid
        if "comments" in lowered:
            idx = lowered.index("comments")
            if idx + 1 < len(parts):
                pid = parts[idx + 1]
                # Strip .json if present
                if pid.endswith(".json"):
                    pid = pid[:-5]
                if not _POST_ID_RE.fullmatch(pid):
                    raise ValueError("invalid post id in URL")
                return pid
        raise ValueError("could not extract a Reddit post id from URL")
    if v.endswith(".json"):
        v = v[:-5]
    if not _POST_ID_RE.fullmatch(v):
        raise ValueError("invalid post id")
    return v


def subreddit_listing(name: str, sort: str, **params: Any) -> str:
    """e.g. /r/python/hot.json?limit=25"""
    sub = normalize_subreddit(name)
    if sort not in LISTING_SORTS:
        raise ValueError(f"invalid sort: {sort}; choose from {LISTING_SORTS}")
    return f"{BASE}/r/{sub}/{sort}.json?{_qs(params)}"


def subreddit_about(name: str) -> str:
    sub = normalize_subreddit(name)
    return f"{BASE}/r/{sub}/about.json?{_qs({})}"


def subreddit_rules(name: str) -> str:
    sub = normalize_subreddit(name)
    return f"{BASE}/r/{sub}/about/rules.json?{_qs({})}"


def post_with_comments(subreddit: str | None, post_id: str, **params: Any) -> str:
    """/r/<sub>/comments/<id>.json (subreddit optional but provides nicer URL)."""
    pid = extract_post_id(post_id)
    if subreddit:
        sub = normalize_subreddit(subreddit)
        return f"{BASE}/r/{sub}/comments/{pid}.json?{_qs(params)}"
    return f"{BASE}/comments/{pid}.json?{_qs(params)}"


def search(query: str, *, subreddit: str | None = None, **params: Any) -> str:
    """Site-wide or subreddit-restricted search."""
    p = dict(params)
    p["q"] = query
    if subreddit:
        sub = normalize_subreddit(subreddit)
        p.setdefault("restrict_sr", True)
        return f"{BASE}/r/{sub}/search.json?{_qs(p)}"
    return f"{BASE}/search.json?{_qs(p)}"


def user_about(name: str) -> str:
    u = normalize_username(name)
    return f"{BASE}/user/{u}/about.json?{_qs({})}"


def user_listing(name: str, kind: str, **params: Any) -> str:
    """kind in {'submitted', 'comments', 'overview'}."""
    u = normalize_username(name)
    if kind not in ("submitted", "comments", "overview"):
        raise ValueError(f"invalid user listing kind: {kind}")
    return f"{BASE}/user/{u}/{kind}.json?{_qs(params)}"


def subreddits_search(query: str, **params: Any) -> str:
    p = dict(params)
    p["q"] = query
    return f"{BASE}/subreddits/search.json?{_qs(p)}"


def trending_subreddits() -> str:
    return f"{BASE}/api/trending_subreddits.json?{_qs({})}"


# ---- OAuth-only endpoints --------------------------------------------------
#
# These live on oauth.reddit.com and are only callable when the client carries
# a bearer token. We DO NOT use BASE for these because the client's URL-rewrite
# layer rewrites BASE -> OAUTH_BASE only when authed; for endpoints that are
# meaningless without auth, hard-coding OAUTH_BASE avoids confusion.


# Reddit caps `children` at 100 IDs per /api/morechildren call.
MORECHILDREN_MAX_CHILDREN = 100


def morechildren(
    post_fullname: str,
    children_ids: list[str],
    *,
    sort: str = "confidence",
    depth: int = 10,
    limit_children: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Build (url, form_body) for POST /api/morechildren.

    ``post_fullname`` must include the ``t3_`` prefix (Reddit's "link_id").
    ``children_ids`` are bare IDs (no prefix). Reddit caps `children` at 100
    per call; if ``limit_children`` is True we slice to that cap and surface
    the truncation in the caller.
    """
    if not post_fullname.startswith("t3_"):
        post_fullname = f"t3_{post_fullname}"
    ids = children_ids[:MORECHILDREN_MAX_CHILDREN] if limit_children else children_ids
    form = {
        "api_type": "json",
        "link_id": post_fullname,
        "children": ",".join(ids),
        "sort": sort,
        "depth": str(depth),
        "limit_children": "false",
        "raw_json": "1",
    }
    return f"{OAUTH_BASE}/api/morechildren", form


def me_endpoint() -> str:
    """/api/v1/me.json -- user-context Tier 2 auth-test target."""
    return f"{OAUTH_BASE}/api/v1/me?{_qs({})}"
