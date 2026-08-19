from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


_DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[4] / "config" / "topic-learning-policy.json"
)

TOPIC_LEARNING_POLICY_FIELDS = frozenset(
    {
        "version",
        "admit_threshold",
        "admit_floor",
        "probabilistic_admit_per_page",
        "asset_cost_penalty",
        "ml_priority_scale",
        "fast_feedback_probability",
    }
)


@dataclass(frozen=True, slots=True)
class TopicLearningPolicy:
    version: str
    admit_threshold: int
    admit_floor: int
    probabilistic_admit_per_page: int
    asset_cost_penalty: int
    ml_priority_scale: float
    fast_feedback_probability: float


def load_topic_learning_policy(
    path: str | Path | None = None,
) -> TopicLearningPolicy:
    payload = json.loads(Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8"))
    return topic_learning_policy_from_json(payload)


@lru_cache(maxsize=8)
def cached_topic_learning_policy(path: str | None = None) -> TopicLearningPolicy:
    return load_topic_learning_policy(path)


def topic_learning_policy_from_json(
    payload: dict[str, Any],
) -> TopicLearningPolicy:
    unknown = sorted(set(payload) - TOPIC_LEARNING_POLICY_FIELDS)
    if unknown:
        raise ValueError(
            "unknown topic learning policy fields: " + ", ".join(unknown)
        )
    admit_threshold = _positive_int(payload, "admit_threshold", 60)
    admit_floor = _nonnegative_int(payload, "admit_floor", 20)
    return TopicLearningPolicy(
        version=_str(payload, "version", "topic-learning-policy-v1"),
        admit_threshold=admit_threshold,
        admit_floor=min(admit_floor, admit_threshold - 1),
        probabilistic_admit_per_page=_nonnegative_int(
            payload,
            "probabilistic_admit_per_page",
            2,
        ),
        asset_cost_penalty=_nonnegative_int(payload, "asset_cost_penalty", 10),
        ml_priority_scale=_nonnegative_float(payload, "ml_priority_scale", 40.0),
        fast_feedback_probability=_probability(
            payload,
            "fast_feedback_probability",
            0.0,
        ),
    )


def _str(payload: dict[str, Any], key: str, fallback: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _positive_int(payload: dict[str, Any], key: str, fallback: int) -> int:
    parsed = _nonnegative_int(payload, key, fallback)
    return parsed if parsed > 0 else fallback


def _nonnegative_int(payload: dict[str, Any], key: str, fallback: int) -> int:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0 else fallback


def _nonnegative_float(payload: dict[str, Any], key: str, fallback: float) -> float:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0.0 else fallback


def _probability(payload: dict[str, Any], key: str, fallback: float) -> float:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if math.isfinite(parsed) and 0.0 <= parsed <= 1.0 else fallback


__all__ = [
    "TOPIC_LEARNING_POLICY_FIELDS",
    "TopicLearningPolicy",
    "cached_topic_learning_policy",
    "load_topic_learning_policy",
    "topic_learning_policy_from_json",
]

