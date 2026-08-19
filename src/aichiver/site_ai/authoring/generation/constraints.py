"""Validation of host-owned generation invocation constraints."""

from __future__ import annotations

import math
import re
from typing import Literal, TypeAlias

from aichiver.integer_limits import validate_nonzero_signed_int32
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
)

from .errors import AgentGenerationError


PackageOperation: TypeAlias = Literal["create", "reuse", "repair"]


def nondefault_package_id(value: object) -> int:
    try:
        return validate_nonzero_signed_int32(value, label="target_package_id")
    except ValueError as exc:
        raise AgentGenerationError(
            "target_package_id must be a nonzero PostgreSQL INTEGER"
        ) from exc


def optional_sha256(value: object, *, name: str) -> str | None:
    if value is None:
        return None
    digest = str(value).strip()
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise AgentGenerationError(f"{name} is invalid")
    return digest


def positive_tool_call_limit(value: object) -> int:
    if type(value) is not int or value <= 0 or value > AUTHORING_TOOL_AUDIT_MAX_EVENTS:
        raise AgentGenerationError(
            "authoring_tool_call_limit must be a positive integer within "
            "the authoring audit event bound"
        )
    return value


def positive_uncached_token_limit(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise AgentGenerationError(
            "authoring_uncached_token_limit must be a positive integer"
        )
    return value


def optional_positive_wall_time_limit(value: object) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise AgentGenerationError(
            "authoring_wall_time_limit_seconds must be finite and positive"
        )
    return float(value)


__all__ = [
    "PackageOperation",
    "nondefault_package_id",
    "optional_positive_wall_time_limit",
    "optional_sha256",
    "positive_tool_call_limit",
    "positive_uncached_token_limit",
]
