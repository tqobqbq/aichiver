from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException

from aichiver.application.platform.failure_payloads import http_failure_detail


def http_failure(
    status_code: int,
    *,
    error_kind: str,
    reason: str,
    next_action: str,
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=http_failure_detail(
            error_kind=error_kind,
            reason=reason,
            next_action=next_action,
        ),
    )


def raise_http_failure(
    status_code: int,
    *,
    error_kind: str,
    reason: str,
    next_action: str,
    exc: Exception | None = None,
) -> NoReturn:
    error = http_failure(
        status_code,
        error_kind=error_kind,
        reason=reason,
        next_action=next_action,
    )
    if exc is None:
        raise error
    raise error from exc

