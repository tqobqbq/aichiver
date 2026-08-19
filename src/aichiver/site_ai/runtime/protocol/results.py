"""Typed results returned by trusted package operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from site_package_sdk import (
    FrontendActionResult,
    ProcessUrlResult,
    RenderResult,
)


@dataclass(frozen=True, slots=True)
class ValidationRolledBack:
    pass


@dataclass(frozen=True, slots=True)
class ActivationPrepareCommitted:
    pass


@dataclass(frozen=True, slots=True)
class PeriodicResult:
    outcome: Literal["committed", "stale"]

    def __post_init__(self) -> None:
        if self.outcome not in {"committed", "stale"}:
            raise ValueError("unsupported periodic outcome")


OperationResult: TypeAlias = (
    ProcessUrlResult
    | RenderResult
    | ValidationRolledBack
    | ActivationPrepareCommitted
    | PeriodicResult
    | FrontendActionResult
)


__all__ = [
    "ActivationPrepareCommitted",
    "OperationResult",
    "PeriodicResult",
    "ValidationRolledBack",
]
