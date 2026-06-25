from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from webarchiver.candidate_discovery.config import load_url_filter_policy
from webarchiver.scoring.topic_profile import load_topic_profile
from webarchiver.settings import Settings, get_settings

_TOPIC_REQUIRED_LISTS = (
    "aliases",
    "transliterations",
    "negative_terms",
    "seed_urls",
    "approved_terms",
)
_POLICY_REQUIRED_LISTS = (
    "allowed_schemes",
    "asset_suffixes",
    "auth_path_tokens",
    "utility_path_tokens",
    "trap_path_tokens",
    "search_query_keys",
    "tracking_query_keys",
    "session_query_keys",
)
_POLICY_POSITIVE_INTS = (
    "max_url_length",
    "max_query_length",
    "query_trap_total_value_threshold",
    "query_trap_repeated_value_threshold",
    "max_repeated_path_segment",
    "accepted_per_page_limit",
    "probe_candidate_pool_limit",
    "probe_rejected_pool_limit",
    "probe_hard_rejected_pool_limit",
    "max_pending_probe_features",
    "max_pending_per_domain",
    "pending_ttl_seconds",
)
_POLICY_NONNEGATIVE_FLOATS = (
    "hard_rejected_weight_multiplier",
    "soft_rejected_weight_multiplier",
)


def validate_config(settings: Settings | None = None, *, url_filter_policy_path: str | Path | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    topic_path = Path(settings.topic_profile_path)
    policy_path = Path(url_filter_policy_path or "config/url-filter-policy.json")
    errors: list[dict[str, str]] = []

    topic_payload = _read_object(topic_path, "topic_profile", errors)
    if topic_payload is not None:
        errors.extend(_validate_topic_payload(topic_payload))
        if not any(error["scope"] == "topic_profile" for error in errors):
            load_topic_profile(settings)

    policy_payload = _read_object(policy_path, "url_filter_policy", errors)
    if policy_payload is not None:
        errors.extend(_validate_policy_payload(policy_payload))
        if not any(error["scope"] == "url_filter_policy" for error in errors):
            load_url_filter_policy(policy_path)

    return {
        "status": "valid" if not errors else "invalid",
        "single_active_topic_profile": True,
        "topic_profile_path": str(topic_path),
        "url_filter_policy_path": str(policy_path),
        "errors": errors,
    }


def _read_object(path: Path, scope: str, errors: list[dict[str, str]]) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        errors.append({"scope": scope, "field": str(path), "message": f"{type(exc).__name__}: {exc}"})
        return None
    if not isinstance(payload, dict):
        errors.append({"scope": scope, "field": "$", "message": "configuration must be a JSON object"})
        return None
    return payload


def _validate_topic_payload(payload: dict[str, Any]) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if "profiles" in payload or "topics" in payload:
        errors.append(
            {
                "scope": "topic_profile",
                "field": "$",
                "message": "only one active topic profile is supported; do not use profiles/topics registries",
            }
        )
    canonical_name = payload.get("canonical_name")
    if not isinstance(canonical_name, str) or not canonical_name.strip():
        errors.append({"scope": "topic_profile", "field": "canonical_name", "message": "must be a non-empty string"})
    for key in _TOPIC_REQUIRED_LISTS:
        values = payload.get(key)
        if not _is_string_list(values):
            errors.append({"scope": "topic_profile", "field": key, "message": "must be a list of strings"})
    for index, seed_url in enumerate(payload.get("seed_urls") or []):
        if not isinstance(seed_url, str):
            continue
        parsed = urlparse(seed_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            errors.append(
                {
                    "scope": "topic_profile",
                    "field": f"seed_urls[{index}]",
                    "message": "must be an absolute http(s) URL",
                }
            )
    return errors


def _validate_policy_payload(payload: dict[str, Any]) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    version = payload.get("version")
    if not isinstance(version, str) or not version.strip():
        errors.append({"scope": "url_filter_policy", "field": "version", "message": "must be a non-empty string"})
    for key in _POLICY_REQUIRED_LISTS:
        if not _is_string_list(payload.get(key)):
            errors.append({"scope": "url_filter_policy", "field": key, "message": "must be a list of strings"})
    allowed_schemes = payload.get("allowed_schemes")
    if isinstance(allowed_schemes, list) and set(allowed_schemes) - {"http", "https"}:
        errors.append({"scope": "url_filter_policy", "field": "allowed_schemes", "message": "only http/https are allowed"})
    for key in _POLICY_POSITIVE_INTS:
        if not _is_positive_int(payload.get(key)):
            errors.append({"scope": "url_filter_policy", "field": key, "message": "must be a positive integer"})
    if not _is_probability(payload.get("probe_probability")):
        errors.append({"scope": "url_filter_policy", "field": "probe_probability", "message": "must be between 0 and 1"})
    for key in _POLICY_NONNEGATIVE_FLOATS:
        if not _is_nonnegative_number(payload.get(key)):
            errors.append({"scope": "url_filter_policy", "field": key, "message": "must be a non-negative number"})
    return errors


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_nonnegative_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_probability(value: object) -> bool:
    return _is_nonnegative_number(value) and float(value) <= 1.0
