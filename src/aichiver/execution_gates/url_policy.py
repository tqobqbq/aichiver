from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any


_DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[3] / "config" / "url-safety-policy.json"
)

URL_SAFETY_POLICY_FIELDS = frozenset(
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
        "page_admit_safety_limit",
    }
)


@dataclass(frozen=True, slots=True)
class UrlSafetyPolicy:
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
    page_admit_safety_limit: int


def load_url_safety_policy(path: str | Path | None = None) -> UrlSafetyPolicy:
    payload = json.loads(Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8"))
    return url_safety_policy_from_json(payload)


@lru_cache(maxsize=8)
def cached_url_safety_policy(path: str | None = None) -> UrlSafetyPolicy:
    return load_url_safety_policy(path)


def url_safety_policy_from_json(payload: dict[str, Any]) -> UrlSafetyPolicy:
    unknown = sorted(set(payload) - URL_SAFETY_POLICY_FIELDS)
    if unknown:
        raise ValueError("unknown URL safety policy fields: " + ", ".join(unknown))
    return UrlSafetyPolicy(
        version=_str(payload, "version", "url-safety-policy-v1"),
        allowed_schemes=frozenset(
            _str_list(payload, "allowed_schemes", ["http", "https"])
        ),
        auth_path_tokens=tuple(_lower_list(payload, "auth_path_tokens")),
        utility_path_tokens=tuple(_lower_list(payload, "utility_path_tokens")),
        trap_path_tokens=tuple(_lower_list(payload, "trap_path_tokens")),
        tracking_query_keys=frozenset(_lower_list(payload, "tracking_query_keys")),
        session_query_keys=frozenset(_lower_list(payload, "session_query_keys")),
        max_url_length=_positive_int(payload, "max_url_length", 2048),
        max_query_length=_positive_int(payload, "max_query_length", 200),
        query_trap_total_value_threshold=_positive_int(
            payload,
            "query_trap_total_value_threshold",
            8,
        ),
        query_trap_repeated_value_threshold=_positive_int(
            payload,
            "query_trap_repeated_value_threshold",
            4,
        ),
        max_repeated_path_segment=_positive_int(
            payload,
            "max_repeated_path_segment",
            3,
        ),
        page_admit_safety_limit=_positive_int(
            payload,
            "page_admit_safety_limit",
            300,
        ),
    )


def _str(payload: dict[str, Any], key: str, fallback: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _str_list(
    payload: dict[str, Any],
    key: str,
    fallback: list[str] | None = None,
) -> list[str]:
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


__all__ = [
    "URL_SAFETY_POLICY_FIELDS",
    "UrlSafetyPolicy",
    "cached_url_safety_policy",
    "load_url_safety_policy",
    "url_safety_policy_from_json",
]

