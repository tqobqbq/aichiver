"""Narrow host-side ports for dispatch and recovery observation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ValidationOperation,
)


class OperationExecutor(Protocol):
    """Execute one strict operation envelope outside the application layer."""

    def execute(self, envelope: Mapping[str, object]) -> object: ...


@runtime_checkable
class RemoteOperationFailure(Protocol):
    """Stable failure facts exposed by a remote operation executor."""

    error_kind: str
    worker_message: str


class ProcessUrlRolloverFence(Protocol):
    def __call__(self, session: Session) -> None: ...


class ValidationBackendProbe(Protocol):
    def __call__(
        self,
        session: Session,
        operation: ValidationOperation,
    ) -> bool: ...


class ActivationBackendProbe(Protocol):
    def __call__(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> bool: ...


__all__ = [
    "ActivationBackendProbe",
    "OperationExecutor",
    "ProcessUrlRolloverFence",
    "RemoteOperationFailure",
    "ValidationBackendProbe",
]
