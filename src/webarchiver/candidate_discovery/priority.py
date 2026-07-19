from __future__ import annotations

from webarchiver.scoring.scale import clamp_score


NEUTRAL_EXPECTED_REWARD = 0.5


def ml_priority_adjustment(
    expected_reward: float,
    *,
    scale: float,
) -> float:
    """Center an expected reward around the untrained model prediction."""

    prediction = max(0.0, min(1.0, float(expected_reward)))
    return (prediction - NEUTRAL_EXPECTED_REWARD) * max(0.0, float(scale))


def fuse_priority(
    rule_score: int | float,
    expected_reward: float,
    *,
    scale: float,
) -> int:
    """Combine the deterministic prior and learned expected reward."""

    return clamp_score(float(rule_score) + ml_priority_adjustment(expected_reward, scale=scale))


__all__ = [
    "NEUTRAL_EXPECTED_REWARD",
    "fuse_priority",
    "ml_priority_adjustment",
]
