"""Tests for output.py: envelope shape, pretty vs compact, error rendering."""

from __future__ import annotations

import json

import pytest
import typer

from reddit_search import output
from reddit_search.errors import (
    BadRequestError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
)


def test_emit_compact(capsys) -> None:
    output.emit({"a": 1, "b": [2, 3]})
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload == {"a": 1, "b": [2, 3]}
    # compact = no extra spaces
    assert " " not in captured.out.replace("\n", "")


def test_emit_pretty(capsys) -> None:
    output.emit({"a": 1}, pretty=True)
    captured = capsys.readouterr()
    assert "  " in captured.out  # indented


def test_emit_handles_unicode(capsys) -> None:
    output.emit({"emoji": "🐍", "title": "Café"})
    captured = capsys.readouterr()
    # ensure_ascii=False -> direct UTF-8 in stdout
    assert "🐍" in captured.out
    assert "Café" in captured.out


def test_emit_error_envelope_shape(capsys) -> None:
    err = RateLimitedError(
        "rate limit",
        hint="Wait 60s",
        retry_after=60,
    )
    with pytest.raises(typer.Exit) as exc:
        output.emit_error(err)
    assert exc.value.exit_code == 2

    captured = capsys.readouterr()
    assert captured.out == ""  # nothing on stdout
    payload = json.loads(captured.err)
    assert payload["error"]["type"] == "rate_limited"
    assert payload["error"]["message"] == "rate limit"
    assert payload["error"]["hint"] == "Wait 60s"
    assert payload["error"]["retry_after"] == 60


def test_emit_error_exit_codes() -> None:
    for err_cls, expected_code in [
        (BadRequestError, 1),
        (RateLimitedError, 2),
        (NotFoundError, 3),
        (NetworkError, 4),
    ]:
        err = err_cls("test")
        with pytest.raises(typer.Exit) as exc:
            output.emit_error(err)
        assert exc.value.exit_code == expected_code


def test_stderr_hint(capsys) -> None:
    output.stderr_hint("0 results found")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "0 results found" in captured.err


def test_vlog_no_op_when_disabled(capsys) -> None:
    output.vlog(False, "should not appear")
    captured = capsys.readouterr()
    assert captured.err == ""


def test_vlog_writes_when_enabled(capsys) -> None:
    output.vlog(True, "diagnostic")
    captured = capsys.readouterr()
    assert "diagnostic" in captured.err
    assert "reddit-search" in captured.err
