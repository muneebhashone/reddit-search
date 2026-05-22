"""Tests for velocity.py: engagement scoring, ranking, window parsing."""

from __future__ import annotations

import pytest

from reddit_search import velocity


NOW = 1_000_000.0  # arbitrary deterministic "now"


def _post(*, score: int, num_comments: int, age_min: float) -> dict:
    return {
        "id": f"id_{score}_{num_comments}",
        "score": score,
        "num_comments": num_comments,
        "created_utc": NOW - age_min * 60.0,
    }


# ---- score_post -------------------------------------------------------


def test_score_post_basic() -> None:
    p = _post(score=60, num_comments=30, age_min=60)
    v = velocity.score_post(p, now=NOW)
    assert v["age_minutes"] == 60.0
    assert v["score_per_minute"] == 1.0
    assert v["comments_per_minute"] == 0.5
    # velocity = 1.0 + 2 * 0.5 = 2.0
    assert v["velocity"] == 2.0


def test_score_post_minimum_age() -> None:
    # 0-minute-old posts shouldn't divide by zero
    p = _post(score=10, num_comments=2, age_min=0)
    v = velocity.score_post(p, now=NOW)
    assert v["age_minutes"] >= 1.0
    assert v["velocity"] > 0


# ---- annotate_and_rank ------------------------------------------------


def test_annotate_and_rank_sorts_desc_by_velocity() -> None:
    posts = [
        _post(score=10, num_comments=1, age_min=120),    # low velocity
        _post(score=100, num_comments=50, age_min=10),   # high velocity
        _post(score=50, num_comments=10, age_min=60),    # medium
    ]
    ranked = velocity.annotate_and_rank(posts, now=NOW)
    assert len(ranked) == 3
    assert ranked[0]["score"] == 100
    assert ranked[-1]["score"] == 10
    assert all("velocity" in p for p in ranked)


def test_annotate_and_rank_filters_window() -> None:
    posts = [
        _post(score=100, num_comments=10, age_min=60),       # 1h ago
        _post(score=100, num_comments=10, age_min=60 * 25),  # 25h ago
    ]
    ranked = velocity.annotate_and_rank(posts, window_seconds=86400, now=NOW)
    assert len(ranked) == 1
    assert ranked[0]["velocity"]["age_minutes"] == 60.0


def test_annotate_and_rank_filters_min_score() -> None:
    posts = [
        _post(score=5, num_comments=10, age_min=10),
        _post(score=50, num_comments=10, age_min=10),
    ]
    ranked = velocity.annotate_and_rank(posts, min_score=10, now=NOW)
    assert len(ranked) == 1
    assert ranked[0]["score"] == 50


def test_annotate_and_rank_skips_missing_created_utc() -> None:
    posts = [
        {"id": "a", "score": 100, "num_comments": 10},  # no created_utc
        _post(score=50, num_comments=10, age_min=10),
    ]
    ranked = velocity.annotate_and_rank(posts, now=NOW)
    assert len(ranked) == 1
    assert ranked[0]["id"] == "id_50_10"


# ---- parse_window -----------------------------------------------------


@pytest.mark.parametrize(
    "given,expected",
    [
        ("30s", 30),
        ("90m", 90 * 60),
        ("6h", 6 * 3600),
        ("1d", 86400),
        ("7d", 7 * 86400),
        ("2w", 2 * 604800),
        ("3600", 3600),  # plain integer = seconds
    ],
)
def test_parse_window(given: str, expected: int) -> None:
    assert velocity.parse_window(given) == expected


def test_parse_window_bad() -> None:
    with pytest.raises(ValueError):
        velocity.parse_window("badwindow")
    with pytest.raises(ValueError):
        velocity.parse_window("")
