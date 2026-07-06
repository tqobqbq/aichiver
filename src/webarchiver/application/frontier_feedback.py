from __future__ import annotations


def int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def training_reward(page_topic_score: int) -> float:
    """Map a 0-100 page topic score onto the FTRL reward scale."""
    if page_topic_score >= 70:
        return 1.0
    if page_topic_score >= 40:
        return 0.4
    return 0.0


__all__ = ["int_or_default", "training_reward"]
