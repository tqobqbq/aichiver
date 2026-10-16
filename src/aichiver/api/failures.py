from __future__ import annotations

from collections.abc import Mapping
from typing import NoReturn

from fastapi import HTTPException


def http_failure_detail(
    *, error_kind: str, reason: str, next_action: str, extras: Mapping[str, object] | None = None,
) -> dict[str, object]:
    return {"status": "error", "error_kind": error_kind, "reason": reason, "next_action": next_action, **(extras or {})}


def raise_http_failure(
    status_code: int, *, error_kind: str, reason: str, next_action: str, exc: Exception | None = None,
) -> NoReturn:
    raise HTTPException(
        status_code=status_code,
        detail=http_failure_detail(error_kind=error_kind, reason=reason, next_action=next_action),
    ) from exc
