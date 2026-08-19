"""Bounded topic-score scaling."""

from __future__ import annotations


def clamp_score(value: float) -> int:
    """Clamp any topic/priority score onto the canonical 0-100 scale."""
    return max(0, min(100, round(value)))
