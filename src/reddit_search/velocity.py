"""Engagement velocity scoring for the `trending` command.

Reddit doesn't expose a built-in "trending" feed per subreddit. We approximate
it by pulling `new` (and optionally `hot`/`rising`) and scoring posts by
engagement-per-minute since posting, with a minimum-score floor to filter noise.

Score components (additive):
    score_per_minute    = score / max(age_min, 1)
    comments_per_minute = num_comments / max(age_min, 1)
    velocity            = score_per_minute + 2 * comments_per_minute
                          (comments weigh 2x because they're a higher-effort signal)
"""

from __future__ import annotations

import time
from typing import Any


def _age_minutes(created_utc: float, now: float | None = None) -> float:
    n = now if now is not None else time.time()
    age_sec = max(n - float(created_utc or n), 0.0)
    return max(age_sec / 60.0, 1.0)


def score_post(post: dict[str, Any], *, now: float | None = None) -> dict[str, float]:
    age = _age_minutes(post.get("created_utc") or 0, now=now)
    score = float(post.get("score") or 0)
    num_comments = float(post.get("num_comments") or 0)
    score_per_min = score / age
    comments_per_min = num_comments / age
    velocity = score_per_min + 2.0 * comments_per_min
    return {
        "age_minutes": round(age, 2),
        "score_per_minute": round(score_per_min, 3),
        "comments_per_minute": round(comments_per_min, 3),
        "velocity": round(velocity, 3),
    }


def annotate_and_rank(
    posts: list[dict[str, Any]],
    *,
    window_seconds: int | None = None,
    min_score: int = 0,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Add a `velocity` block to each post and return them sorted desc by velocity.

    If window_seconds is set, posts older than `window_seconds` are dropped.
    If min_score is set, posts with score < min_score are dropped.
    """
    n = now if now is not None else time.time()
    out: list[dict[str, Any]] = []
    for p in posts:
        created = p.get("created_utc")
        if created is None:
            continue
        if window_seconds is not None:
            if (n - float(created)) > window_seconds:
                continue
        if (p.get("score") or 0) < min_score:
            continue
        v = score_post(p, now=n)
        p2 = dict(p)
        p2["velocity"] = v
        out.append(p2)
    out.sort(key=lambda x: x["velocity"]["velocity"], reverse=True)
    return out


def parse_window(window: str) -> int:
    """Parse '6h', '24h', '90m', '1d', '7d' -> seconds."""
    s = window.strip().lower()
    if not s:
        raise ValueError("empty window")
    unit_map = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    unit = s[-1]
    if unit not in unit_map:
        # Plain integer = seconds
        try:
            return int(s)
        except ValueError as e:
            raise ValueError(f"bad window: {window!r}") from e
    try:
        n = int(s[:-1])
    except ValueError as e:
        raise ValueError(f"bad window: {window!r}") from e
    return n * unit_map[unit]
