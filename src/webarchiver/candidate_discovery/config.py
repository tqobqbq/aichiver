from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


_DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "config" / "url-filter-policy.json"

URL_FILTER_POLICY_FIELDS = frozenset(
    {
        "version",
        "allowed_schemes",
        "auth_path_tokens",
        "utility_path_tokens",
        "trap_path_tokens",
        "tracking_query_keys",
        "session_query_keys",
        "max_url_length",
        "max_query_length",
        "query_trap_total_value_threshold",
        "query_trap_repeated_value_threshold",
        "max_repeated_path_segment",
        "admit_threshold",
        "admit_floor",
        "probabilistic_admit_per_page",
        "page_admit_safety_limit",
        "asset_cost_penalty",
        "ml_priority_scale",
        "fast_feedback_probabilities",
        "fast_feedback_uncertainty_weighting",
        "max_pending_training_features",
        "pending_training_ttl_seconds",
    }
)


@dataclass(frozen=True, slots=True)
class FastFeedbackProbabilities:
    """Per-history-class gates for the hard-priority fast-feedback selector."""

    existing_unfetched: float = 0.9
    new: float = 0.9
    existing_fetched: float = 0.9

    def __post_init__(self) -> None:
        for name, value in self.as_dict().items():
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0.0 <= float(value) <= 1.0
            ):
                raise ValueError(f"{name} must be in [0, 1]")
            object.__setattr__(self, name, float(value))

    def as_dict(self) -> dict[str, float]:
        return {
            "existing_unfetched": self.existing_unfetched,
            "new": self.new,
            "existing_fetched": self.existing_fetched,
        }


@dataclass(frozen=True, slots=True)
class UrlFilterPolicy:
    version: str
    allowed_schemes: frozenset[str]
    auth_path_tokens: tuple[str, ...]
    utility_path_tokens: tuple[str, ...]
    trap_path_tokens: tuple[str, ...]
    tracking_query_keys: frozenset[str]
    session_query_keys: frozenset[str]
    max_url_length: int
    max_query_length: int
    query_trap_total_value_threshold: int
    query_trap_repeated_value_threshold: int
    max_repeated_path_segment: int
    admit_threshold: int
    admit_floor: int
    probabilistic_admit_per_page: int
    page_admit_safety_limit: int
    asset_cost_penalty: int
    ml_priority_scale: float
    fast_feedback_probabilities: FastFeedbackProbabilities
    fast_feedback_uncertainty_weighting: bool
    max_pending_training_features: int
    pending_training_ttl_seconds: int


def load_url_filter_policy(path: str | Path | None = None) -> UrlFilterPolicy:
    payload = json.loads(Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8"))
    return policy_from_json(payload)


@lru_cache(maxsize=8)
def cached_url_filter_policy(path: str | None = None) -> UrlFilterPolicy:
    return load_url_filter_policy(path)


def policy_from_json(payload: dict[str, Any]) -> UrlFilterPolicy:
    unknown = sorted(set(payload) - URL_FILTER_POLICY_FIELDS)
    if unknown:
        raise ValueError("unknown URL filter policy fields: " + ", ".join(unknown))
    admit_threshold = _positive_int(payload, "admit_threshold", 60)
    admit_floor = _nonnegative_int(payload, "admit_floor", 20)
    return UrlFilterPolicy(
        version=_str(payload, "version", "url-filter-policy-v4"),
        allowed_schemes=frozenset(_str_list(payload, "allowed_schemes", ["http", "https"])),
        auth_path_tokens=tuple(_lower_list(payload, "auth_path_tokens")),
        utility_path_tokens=tuple(_lower_list(payload, "utility_path_tokens")),
        trap_path_tokens=tuple(_lower_list(payload, "trap_path_tokens")),
        tracking_query_keys=frozenset(_lower_list(payload, "tracking_query_keys")),
        session_query_keys=frozenset(_lower_list(payload, "session_query_keys")),
        max_url_length=_positive_int(payload, "max_url_length", 2048),
        max_query_length=_positive_int(payload, "max_query_length", 200),
        query_trap_total_value_threshold=_positive_int(payload, "query_trap_total_value_threshold", 8),
        query_trap_repeated_value_threshold=_positive_int(payload, "query_trap_repeated_value_threshold", 4),
        max_repeated_path_segment=_positive_int(payload, "max_repeated_path_segment", 3),
        admit_threshold=admit_threshold,
        admit_floor=min(admit_floor, admit_threshold - 1),  # floor 0 = every accepted URL gets some probability
        probabilistic_admit_per_page=_nonnegative_int(payload, "probabilistic_admit_per_page", 2),
        page_admit_safety_limit=_positive_int(payload, "page_admit_safety_limit", 300),
        asset_cost_penalty=_nonnegative_int(payload, "asset_cost_penalty", 10),
        ml_priority_scale=_nonnegative_float(payload, "ml_priority_scale", 40.0),
        fast_feedback_probabilities=_fast_feedback_probabilities(payload.get("fast_feedback_probabilities")),
        fast_feedback_uncertainty_weighting=_bool(payload, "fast_feedback_uncertainty_weighting", False),
        max_pending_training_features=_positive_int(payload, "max_pending_training_features", 1024),
        pending_training_ttl_seconds=_positive_int(payload, "pending_training_ttl_seconds", 300),
    )


def _str(payload: dict[str, Any], key: str, fallback: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _bool(payload: dict[str, Any], key: str, fallback: bool) -> bool:
    value = payload.get(key)
    return value if isinstance(value, bool) else fallback


def _str_list(payload: dict[str, Any], key: str, fallback: list[str] | None = None) -> list[str]:
    value = payload.get(key, fallback or [])
    if not isinstance(value, list):
        return list(fallback or [])
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _lower_list(payload: dict[str, Any], key: str) -> list[str]:
    return [item.lower() for item in _str_list(payload, key)]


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


def _fast_feedback_probabilities(value: object) -> FastFeedbackProbabilities:
    if value is None:
        return FastFeedbackProbabilities()
    if not isinstance(value, dict):
        raise ValueError("fast_feedback_probabilities must be an object")
    fields = {"existing_unfetched", "new", "existing_fetched"}
    unexpected = sorted(set(value) - fields)
    missing = sorted(fields - set(value))
    if unexpected or missing:
        details = []
        if unexpected:
            details.append("unknown fields: " + ", ".join(unexpected))
        if missing:
            details.append("missing fields: " + ", ".join(missing))
        raise ValueError(
            "invalid fast-feedback probabilities (" + "; ".join(details) + ")"
        )
    return FastFeedbackProbabilities(
        existing_unfetched=value["existing_unfetched"],
        new=value["new"],
        existing_fetched=value["existing_fetched"],
    )


def _nonnegative_float(payload: dict[str, Any], key: str, fallback: float) -> float:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0.0 else fallback
