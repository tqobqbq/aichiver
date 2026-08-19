from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from aichiver.execution_gates.url_policy import (
    URL_SAFETY_POLICY_FIELDS,
    load_url_safety_policy,
)
from aichiver.learning.discovery.policy import (
    TOPIC_LEARNING_POLICY_FIELDS,
    load_topic_learning_policy,
)
from aichiver.learning.topic.profile import load_topic_profile
from aichiver.settings import Settings, get_settings

_TOPIC_REQUIRED_LISTS = (
    "aliases",
    "transliterations",
    "negative_terms",
    "approved_terms",
)
_TOPIC_SEED_URL_FIELDS = frozenset({"url", "source", "priority", "language"})
_URL_SAFETY_REQUIRED_LISTS = (
    "allowed_schemes",
    "auth_path_tokens",
    "utility_path_tokens",
    "trap_path_tokens",
    "tracking_query_keys",
    "session_query_keys",
)
_URL_SAFETY_POSITIVE_INTS = (
    "max_url_length",
    "max_query_length",
    "query_trap_total_value_threshold",
    "query_trap_repeated_value_threshold",
    "max_repeated_path_segment",
    "page_admit_safety_limit",
)
_TOPIC_LEARNING_POSITIVE_INTS = ("admit_threshold",)
_TOPIC_LEARNING_NONNEGATIVE_INTS = (
    "admit_floor",
    "probabilistic_admit_per_page",
    "asset_cost_penalty",
)


def validate_config(
    settings: Settings | None = None,
    *,
    url_safety_policy_path: str | Path | None = None,
    topic_learning_policy_path: str | Path | None = None,
) -> dict[str, object]:
    settings = settings or get_settings()
    topic_path = Path(settings.topic_profile_path)
    url_safety_path = Path(
        url_safety_policy_path or "config/url-safety-policy.json"
    )
    topic_learning_path = Path(
        topic_learning_policy_path or "config/topic-learning-policy.json"
    )
    errors: list[dict[str, str]] = []

    topic_payload = _read_object(topic_path, "topic_profile", errors)
    if topic_payload is not None:
        errors.extend(_validate_topic_payload(topic_payload))
        if not any(error["scope"] == "topic_profile" for error in errors):
            load_topic_profile(settings)

    url_safety_payload = _read_object(
        url_safety_path,
        "url_safety_policy",
        errors,
    )
    if url_safety_payload is not None:
        errors.extend(_validate_url_safety_payload(url_safety_payload))
        if not any(error["scope"] == "url_safety_policy" for error in errors):
            load_url_safety_policy(url_safety_path)

    topic_learning_payload = _read_object(
        topic_learning_path,
        "topic_learning_policy",
        errors,
    )
    if topic_learning_payload is not None:
        errors.extend(_validate_topic_learning_payload(topic_learning_payload))
        if not any(
            error["scope"] == "topic_learning_policy" for error in errors
        ):
            load_topic_learning_policy(topic_learning_path)

    return {
        "status": "valid" if not errors else "invalid",
        "single_active_topic_profile": True,
        "topic_profile_path": str(topic_path),
        "url_safety_policy_path": str(url_safety_path),
        "topic_learning_policy_path": str(topic_learning_path),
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
    errors.extend(_validate_seed_urls(payload.get("seed_urls")))
    return errors


def _validate_seed_urls(value: object) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if not isinstance(value, list) or not value:
        return [{"scope": "topic_profile", "field": "seed_urls", "message": "must be a non-empty list of seed URL objects"}]
    for index, seed_url in enumerate(value):
        field = f"seed_urls[{index}]"
        if not isinstance(seed_url, dict):
            errors.append({"scope": "topic_profile", "field": field, "message": "must be an object with url"})
            continue
        unknown = sorted(set(seed_url) - _TOPIC_SEED_URL_FIELDS)
        if unknown:
            errors.append({"scope": "topic_profile", "field": field, "message": f"unknown fields: {', '.join(unknown)}"})
        url = seed_url.get("url")
        if not isinstance(url, str) or not url.strip():
            errors.append({"scope": "topic_profile", "field": f"{field}.url", "message": "must be a non-empty string"})
        elif not _is_http_url(url):
            errors.append({"scope": "topic_profile", "field": f"{field}.url", "message": "must be an absolute http(s) URL"})
        for key in ("source", "language"):
            metadata = seed_url.get(key)
            if metadata is not None and (not isinstance(metadata, str) or not metadata.strip()):
                errors.append({"scope": "topic_profile", "field": f"{field}.{key}", "message": "must be a non-empty string when present"})
        priority = seed_url.get("priority")
        if priority is not None and (not isinstance(priority, int) or isinstance(priority, bool) or priority < 0):
            errors.append({"scope": "topic_profile", "field": f"{field}.priority", "message": "must be a non-negative integer when present"})
    return errors


def _validate_url_safety_payload(
    payload: dict[str, Any],
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    unknown = sorted(set(payload) - URL_SAFETY_POLICY_FIELDS)
    if unknown:
        errors.append(
            {
                "scope": "url_safety_policy",
                "field": "$",
                "message": "unknown fields: " + ", ".join(unknown),
            }
        )
    version = payload.get("version")
    if not isinstance(version, str) or not version.strip():
        errors.append(
            {
                "scope": "url_safety_policy",
                "field": "version",
                "message": "must be a non-empty string",
            }
        )
    for key in _URL_SAFETY_REQUIRED_LISTS:
        if not _is_string_list(payload.get(key)):
            errors.append(
                {
                    "scope": "url_safety_policy",
                    "field": key,
                    "message": "must be a list of strings",
                }
            )
    allowed_schemes = payload.get("allowed_schemes")
    if isinstance(allowed_schemes, list) and set(allowed_schemes) - {"http", "https"}:
        errors.append(
            {
                "scope": "url_safety_policy",
                "field": "allowed_schemes",
                "message": "only http/https are allowed",
            }
        )
    for key in _URL_SAFETY_POSITIVE_INTS:
        if not _is_positive_int(payload.get(key)):
            errors.append(
                {
                    "scope": "url_safety_policy",
                    "field": key,
                    "message": "must be a positive integer",
                }
            )
    return errors


def _validate_topic_learning_payload(
    payload: dict[str, Any],
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    unknown = sorted(set(payload) - TOPIC_LEARNING_POLICY_FIELDS)
    if unknown:
        errors.append(
            {
                "scope": "topic_learning_policy",
                "field": "$",
                "message": "unknown fields: " + ", ".join(unknown),
            }
        )
    version = payload.get("version")
    if not isinstance(version, str) or not version.strip():
        errors.append(
            {
                "scope": "topic_learning_policy",
                "field": "version",
                "message": "must be a non-empty string",
            }
        )
    for key in _TOPIC_LEARNING_POSITIVE_INTS:
        if not _is_positive_int(payload.get(key)):
            errors.append(
                {
                    "scope": "topic_learning_policy",
                    "field": key,
                    "message": "must be a positive integer",
                }
            )
    for key in _TOPIC_LEARNING_NONNEGATIVE_INTS:
        if not _is_nonnegative_int(payload.get(key)):
            errors.append(
                {
                    "scope": "topic_learning_policy",
                    "field": key,
                    "message": "must be a non-negative integer",
                }
            )
    if not _is_nonnegative_number(payload.get("ml_priority_scale")):
        errors.append(
            {
                "scope": "topic_learning_policy",
                "field": "ml_priority_scale",
                "message": "must be a non-negative number",
            }
        )
    if not _is_probability(payload.get("fast_feedback_probability")):
        errors.append(
            {
                "scope": "topic_learning_policy",
                "field": "fast_feedback_probability",
                "message": "must be a number in [0, 1]",
            }
        )
    admit_threshold = payload.get("admit_threshold")
    admit_floor = payload.get("admit_floor")
    if _is_positive_int(admit_threshold) and _is_nonnegative_int(admit_floor) and admit_floor >= admit_threshold:
        errors.append(
            {
                "scope": "topic_learning_policy",
                "field": "admit_floor",
                "message": "must be lower than admit_threshold",
            }
        )
    return errors


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def _is_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_nonnegative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_nonnegative_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_probability(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= 1
    )
