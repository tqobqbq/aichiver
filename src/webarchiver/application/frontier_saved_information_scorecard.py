from __future__ import annotations

from typing import Any


def discovered_count(attempt: Any) -> int:
    result = _attempt_result(attempt)
    if "discovered_count" in result:
        return max(0, _int_or_default(result.get("discovered_count"), 0))
    summary = result.get("saved_information_summary")
    if isinstance(summary, dict):
        return max(0, _int_or_default(summary.get("discovered_count"), 0))
    return 0


def has_discovery_evidence(attempt: Any) -> bool:
    result = _attempt_result(attempt)
    if "discovered_count" in result:
        return True
    summary = result.get("saved_information_summary")
    return isinstance(summary, dict) and "discovered_count" in summary


def has_saved_information_summary(attempt: Any) -> bool:
    return isinstance(_attempt_result(attempt).get("saved_information_summary"), dict)


def saved_information_summary(attempt: Any) -> dict[str, object]:
    summary = _attempt_result(attempt).get("saved_information_summary")
    return summary if isinstance(summary, dict) else {}


def saved_record_count(attempt: Any) -> int:
    return max(0, _int_or_default(saved_information_summary(attempt).get("saved_record_count"), 0))


def structured_field_count(attempt: Any) -> int:
    return max(0, _int_or_default(saved_information_summary(attempt).get("structured_field_count"), 0))


def has_saved_identity_evidence(attempt: Any) -> bool:
    summary = saved_information_summary(attempt)
    return isinstance(summary.get("record_identity_evidence"), dict)


def saved_identity_digest_count(attempt: Any) -> int:
    evidence = saved_information_summary(attempt).get("record_identity_evidence")
    if not isinstance(evidence, dict):
        return 0
    return max(0, _int_or_default(evidence.get("identity_digest_count"), 0))


def _attempt_result(attempt: Any) -> dict[str, object]:
    result = getattr(attempt, "result_json", None)
    return result if isinstance(result, dict) else {}


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
