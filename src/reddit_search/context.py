"""Shared app context passed via Typer's ctx.obj across all commands."""

from __future__ import annotations

from dataclasses import dataclass, field

from reddit_search.cache import RedditCache
from reddit_search.client import RedditClient
from reddit_search.oauth import AuthState


@dataclass
class AppContext:
    client: RedditClient
    cache: RedditCache
    pretty: bool
    verbose: bool
    auth: AuthState = field(default_factory=AuthState)
