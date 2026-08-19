from __future__ import annotations

from collections.abc import Mapping

from aichiver.site_ai.runtime.protocol.failure_kinds import (
    normalize_error_kind as _normalize_error_kind,
    normalize_failure_token as _normalize_failure_token,
)

_ALLOWED_NEXT_ACTIONS = {
    "fix_request",
    "inspect_logs",
    "no_action",
    "regenerate_package",
    "retry_capture",
    "retry_later",
    "review_failure",
    "review_package",
    "submit_valid_token",
}


def failure_payload(
    *,
    status: str,
    error_kind: object,
    reason: object,
    next_action: object,
    extras: Mapping[str, object] | None = None,
) -> dict[str, object]:
    payload = {
        "status": status,
        "error_kind": _normalize_error_kind(error_kind),
        "reason": _normalize_failure_token(reason, default="operation_failed"),
        "next_action": normalize_next_action(next_action),
    }
    if extras:
        payload.update(extras)
    return payload


def http_failure_detail(
    *,
    error_kind: object,
    reason: object,
    next_action: object,
    extras: Mapping[str, object] | None = None,
) -> dict[str, object]:
    return failure_payload(
        status="error",
        error_kind=error_kind,
        reason=reason,
        next_action=next_action,
        extras=extras,
    )


def normalize_next_action(value: object) -> str:
    token = _normalize_failure_token(value, default="inspect_logs")
    return token if token in _ALLOWED_NEXT_ACTIONS else "inspect_logs"


__all__ = [
    "failure_payload",
    "http_failure_detail",
    "normalize_next_action",
]
