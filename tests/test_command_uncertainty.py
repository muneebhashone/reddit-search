"""Tests for command-layer uncertainty reporting."""

from __future__ import annotations

import pytest

from reddit_search.commands.pain_points import _filter_and_optionally_enrich


def _listing(*children: dict) -> dict:
    return {"kind": "Listing", "data": {"children": list(children), "after": None}}


def _post(id_: str, title: str, score: int = 20) -> dict:
    return {
        "kind": "t3",
        "data": {
            "id": id_,
            "name": f"t3_{id_}",
            "title": title,
            "score": score,
            "subreddit": "python",
        },
    }


@pytest.mark.asyncio
async def test_pain_points_surfaces_partial_source_failures() -> None:
    result = await _filter_and_optionally_enrich(
        [
            {"error": "rate limited"},
            _listing(_post("abc123", "I hate this broken workflow")),
        ],
        None,  # type: ignore[arg-type]
        sub_label="python",
        limit=10,
        min_score=0,
        include_comments=False,
        query_echo={},
    )

    assert len(result["results"]) == 1
    assert result["warnings"] == ["source fetch failed: rate limited"]
    assert result["stats"]["source_failures"] == 1
