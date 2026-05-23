"""Top-level Typer app for reddit-search.

Global options (must come BEFORE the subcommand):
    --pretty       Pretty-print JSON output.
    --no-cache     Bypass the on-disk cache for this invocation.
    -v / --verbose Verbose logging to stderr.

Subcommands are flat (no nesting). Each subcommand emits a JSON envelope to
stdout on success and a `{"error": {...}}` envelope to stderr on failure.
"""

from __future__ import annotations

import sys

# Force UTF-8 on stdout/stderr before anything else writes. Reddit post bodies
# regularly contain emoji and non-Latin characters; the default Windows cp1252
# codec crashes on them. errors='replace' guarantees we never raise on output.
for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, AttributeError):
            pass

import typer

from reddit_search import __version__
from reddit_search.cache import RedditCache
from reddit_search.client import RedditClient
from reddit_search.context import AppContext
from reddit_search.oauth import detect_auth_tier
from reddit_search.commands.about import about_command
from reddit_search.commands.auth import auth_command
from reddit_search.commands.cache_cmd import cache_command
from reddit_search.commands.comments import comments_command
from reddit_search.commands.discover import discover_command
from reddit_search.commands.pain_points import pain_points_command
from reddit_search.commands.post import post_command
from reddit_search.commands.research import research_command
from reddit_search.commands.search import search_command
from reddit_search.commands.skill_cmd import skill_command
from reddit_search.commands.subreddit import subreddit_command
from reddit_search.commands.trending import trending_command
from reddit_search.commands.user import user_command


app = typer.Typer(
    name="reddit-search",
    help=(
        "Agent-first Reddit research CLI. Uses Reddit's public JSON API "
        "(unauthenticated). Outputs JSON envelopes to stdout. "
        "Run `reddit-search skill` to print the bundled agent skill."
    ),
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"reddit-search {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    pretty: bool = typer.Option(
        False,
        "--pretty",
        help="Pretty-print JSON output with 2-space indent.",
    ),
    no_cache: bool = typer.Option(
        False,
        "--no-cache",
        help="Bypass the on-disk cache for this invocation.",
    ),
    verbose: bool = typer.Option(
        False,
        "--verbose",
        "-v",
        help="Log diagnostic info to stderr (cache hits, HTTP, retries).",
    ),
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Print version and exit.",
    ),
) -> None:
    """Initialise shared app context (HTTP client + cache + auth) for every subcommand."""
    cache = RedditCache(enabled=not no_cache)
    auth = detect_auth_tier(cache, verbose=verbose)
    if verbose and auth.warning:
        sys.stderr.write(f"[reddit-search] auth warning: {auth.warning}\n")
        sys.stderr.flush()
    client = RedditClient(cache=cache, verbose=verbose, auth=auth)
    ctx.obj = AppContext(
        client=client, cache=cache, pretty=pretty, verbose=verbose, auth=auth
    )


# Register subcommands.
# Each command function is imported above and bound here with a stable name.
app.command(name="search", help="Search Reddit (site-wide or subreddit-scoped).")(
    search_command
)
app.command(name="subreddit", help="List posts in a subreddit (hot/new/top/rising/controversial).")(
    subreddit_command
)
app.command(name="post", help="Fetch a post and its comment tree.")(post_command)
app.command(name="comments", help="Fetch just the comment tree for a post.")(comments_command)
app.command(name="user", help="Fetch a user's profile and recent activity.")(user_command)
app.command(name="about", help="Fetch subreddit metadata and rules.")(about_command)
app.command(name="discover", help="Discover subreddits matching a topic.")(discover_command)
app.command(
    name="trending", help="Velocity-sorted posts (engagement per minute) in a sub or site-wide."
)(trending_command)
app.command(
    name="research",
    help="Multi-subreddit topic aggregator: discover -> search -> aggregate.",
)(research_command)
app.command(
    name="pain-points",
    help="Surface posts/comments matching curated pain-keyword patterns.",
)(pain_points_command)
app.command(name="cache", help="Manage the on-disk cache (stats|clear|info).")(cache_command)
app.command(
    name="auth",
    help="Optional OAuth: status | test | login | logout (raises rate limit + enables comment-stub expansion).",
)(auth_command)
app.command(name="skill", help="Print the bundled agent SKILL.md (or a reference doc).")(
    skill_command
)


if __name__ == "__main__":
    app()
