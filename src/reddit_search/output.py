"""Output formatting: standard JSON envelope to stdout, errors to stderr.

All commands produce one JSON object to stdout on success. Errors are emitted
as a `{"error": {...}}` envelope on stderr with a non-zero exit code.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import typer

from reddit_search.errors import RedditError


def emit(payload: dict[str, Any], *, pretty: bool = False) -> None:
    """Write the success envelope to stdout as a single JSON object."""
    if pretty:
        text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False)
    else:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(text)
    sys.stdout.write("\n")
    sys.stdout.flush()


def emit_error(err: RedditError, *, pretty: bool = False) -> None:
    """Write an error envelope to stderr and raise typer.Exit with the err's code."""
    payload = err.envelope()
    if pretty:
        text = json.dumps(payload, indent=2, ensure_ascii=False)
    else:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    sys.stderr.write(text)
    sys.stderr.write("\n")
    sys.stderr.flush()
    raise typer.Exit(code=err.exit_code)


def stderr_hint(message: str) -> None:
    """Emit a plain-text hint to stderr without affecting the exit code.

    Used for non-error situations like empty results.
    """
    sys.stderr.write(message)
    if not message.endswith("\n"):
        sys.stderr.write("\n")
    sys.stderr.flush()


def vlog(verbose: bool, message: str) -> None:
    """Verbose log line to stderr. No-op if verbose=False."""
    if verbose:
        sys.stderr.write(f"[reddit-search] {message}\n")
        sys.stderr.flush()
