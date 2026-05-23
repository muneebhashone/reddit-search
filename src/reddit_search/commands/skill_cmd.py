"""`reddit-search skill [<which>]` - print the bundled SKILL.md (or a reference)."""

from __future__ import annotations

import sys
from importlib import resources

import typer

from reddit_search.context import AppContext
from reddit_search.errors import NotFoundError, RedditError
from reddit_search.output import emit_error


_VALID_REFS = {
    "skill": ("reddit_search", "SKILL.md"),
    "api-quirks": ("reddit_search.references", "api-quirks.md"),
    "research-strategies": ("reddit_search.references", "research-strategies.md"),
    "oauth-setup": ("reddit_search.references", "oauth-setup.md"),
}


def skill_command(
    ctx: typer.Context,
    which: str = typer.Argument(
        "skill",
        help="What to print: skill | api-quirks | research-strategies | oauth-setup.",
    ),
    list_all: bool = typer.Option(
        False,
        "--list",
        help="List the available documents and where to install them.",
    ),
) -> None:
    """Print the bundled SKILL.md (or a reference doc) to stdout.

    Install as a Claude Code skill:

        reddit-search skill > ~/.claude/skills/reddit-search.md

    Or print references for progressive disclosure:

        reddit-search skill api-quirks
        reddit-search skill research-strategies
    """
    app_ctx: AppContext = ctx.obj
    try:
        if list_all:
            sys.stdout.write(
                "Available docs (pass as argument to print):\n"
                "  skill                - the main SKILL.md\n"
                "  api-quirks           - Reddit JSON shape, t1/t3 prefixes, more-stubs\n"
                "  research-strategies  - recipes for SaaS discovery, niche research\n"
                "  oauth-setup          - optional OAuth setup (Reddit app + env vars)\n"
                "\n"
                "Install as a Claude Code skill:\n"
                "  reddit-search skill > ~/.claude/skills/reddit-search.md\n"
            )
            sys.stdout.flush()
            return

        if which not in _VALID_REFS:
            raise NotFoundError(
                f"Unknown doc {which!r}.",
                hint=f"Choose one of: {', '.join(_VALID_REFS)}",
            )
        pkg, filename = _VALID_REFS[which]
        try:
            text = resources.files(pkg).joinpath(filename).read_text(encoding="utf-8")
        except (FileNotFoundError, ModuleNotFoundError) as e:
            raise NotFoundError(
                f"Bundled doc {filename!r} not found in package: {e!s}",
                hint="Reinstall reddit-search (the doc may have been stripped from the wheel).",
            ) from e
        sys.stdout.write(text)
        if not text.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
    except RedditError as e:
        emit_error(e, pretty=app_ctx.pretty)
