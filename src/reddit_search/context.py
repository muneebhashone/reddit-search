"""Shared app context passed via Typer's ctx.obj across all commands."""

from __future__ import annotations

from dataclasses import dataclass

from reddit_search.cache import RedditCache
from reddit_search.client import RedditClient


@dataclass
class AppContext:
    client: RedditClient
    cache: RedditCache
    pretty: bool
    verbose: bool
