from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


_DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "config" / "url-filter-policy.json"


@dataclass(frozen=True, slots=True)
class UrlFilterPolicy:
    version: str
    allowed_schemes: frozenset[str]
    asset_suffixes: tuple[str, ...]
    auth_path_tokens: tuple[str, ...]
    utility_path_tokens: tuple[str, ...]
    trap_path_tokens: tuple[str, ...]
    search_query_keys: frozenset[str]
    tracking_query_keys: frozenset[str]
    session_query_keys: frozenset[str]
    max_url_length: int
    max_query_length: int
    query_trap_total_value_threshold: int
    query_trap_repeated_value_threshold: int
    max_repeated_path_segment: int
    accepted_per_page_limit: int
    probe_probability: float
    probe_candidate_pool_limit: int
    probe_rejected_pool_limit: int
    probe_hard_rejected_pool_limit: int
    hard_rejected_weight_multiplier: float
    soft_rejected_weight_multiplier: float
    max_pending_probe_features: int
    max_pending_per_domain: int
    pending_ttl_seconds: int


def load_url_filter_policy(path: str | Path | None = None) -> UrlFilterPolicy:
    payload = json.loads(Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8"))
    return policy_from_json(payload)


@lru_cache(maxsize=8)
def cached_url_filter_policy(path: str | None = None) -> UrlFilterPolicy:
    return load_url_filter_policy(path)


def policy_from_json(payload: dict[str, Any]) -> UrlFilterPolicy:
    return UrlFilterPolicy(
        version=_str(payload, "version", "url-hard-filter-policy-v1"),
        allowed_schemes=frozenset(_str_list(payload, "allowed_schemes", ["http", "https"])),
        asset_suffixes=tuple(_lower_list(payload, "asset_suffixes")),
        auth_path_tokens=tuple(_lower_list(payload, "auth_path_tokens")),
        utility_path_tokens=tuple(_lower_list(payload, "utility_path_tokens")),
        trap_path_tokens=tuple(_lower_list(payload, "trap_path_tokens")),
        search_query_keys=frozenset(_lower_list(payload, "search_query_keys")),
        tracking_query_keys=frozenset(_lower_list(payload, "tracking_query_keys")),
        session_query_keys=frozenset(_lower_list(payload, "session_query_keys")),
        max_url_length=_positive_int(payload, "max_url_length", 2048),
        max_query_length=_positive_int(payload, "max_query_length", 200),
        query_trap_total_value_threshold=_positive_int(payload, "query_trap_total_value_threshold", 8),
        query_trap_repeated_value_threshold=_positive_int(payload, "query_trap_repeated_value_threshold", 4),
        max_repeated_path_segment=_positive_int(payload, "max_repeated_path_segment", 3),
        accepted_per_page_limit=_positive_int(payload, "accepted_per_page_limit", 100),
        probe_probability=_probability(payload, "probe_probability", 0.9),
        probe_candidate_pool_limit=_positive_int(payload, "probe_candidate_pool_limit", 500),
        probe_rejected_pool_limit=_positive_int(payload, "probe_rejected_pool_limit", 100),
        probe_hard_rejected_pool_limit=_positive_int(payload, "probe_hard_rejected_pool_limit", 25),
        hard_rejected_weight_multiplier=_nonnegative_float(payload, "hard_rejected_weight_multiplier", 0.01),
        soft_rejected_weight_multiplier=_nonnegative_float(payload, "soft_rejected_weight_multiplier", 0.1),
        max_pending_probe_features=_positive_int(payload, "max_pending_probe_features", 10_000),
        max_pending_per_domain=_positive_int(payload, "max_pending_per_domain", 100),
        pending_ttl_seconds=_positive_int(payload, "pending_ttl_seconds", 3600),
    )


def _str(payload: dict[str, Any], key: str, fallback: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _str_list(payload: dict[str, Any], key: str, fallback: list[str] | None = None) -> list[str]:
    value = payload.get(key, fallback or [])
    if not isinstance(value, list):
        return list(fallback or [])
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _lower_list(payload: dict[str, Any], key: str) -> list[str]:
    return [item.lower() for item in _str_list(payload, key)]


def _positive_int(payload: dict[str, Any], key: str, fallback: int) -> int:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _probability(payload: dict[str, Any], key: str, fallback: float) -> float:
    return max(0.0, min(1.0, _nonnegative_float(payload, key, fallback)))


def _nonnegative_float(payload: dict[str, Any], key: str, fallback: float) -> float:
    value = payload.get(key)
    if isinstance(value, bool):
        return fallback
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed >= 0.0 else fallback
