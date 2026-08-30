"""Read-only current source capabilities for accepted-package execution."""

from __future__ import annotations

from typing import Protocol

from aichiver.site_ai.runtime.package_registry import (
    PackageSnapshot,
    PackageSnapshotError,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    ValidationOperation,
)
from aichiver.site_ai.source.contracts import RuntimeSnapshot


class CurrentSnapshotReader(Protocol):
    def current(self, package_id: object) -> RuntimeSnapshot: ...

    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot: ...


class FrontendActionResolver(Protocol):
    def frontend_action(
        self,
        operation: FrontendActionOperation,
    ) -> PackageSnapshot: ...


class CurrentPackageSnapshots:
    """Narrow current-release reader exposed to the execution plane."""

    __slots__ = ("__reader",)

    def __init__(
        self,
        reader: CurrentSnapshotReader,
    ) -> None:
        if not callable(getattr(reader, "current", None)) or not callable(
            getattr(reader, "resolve", None)
        ):
            raise TypeError("reader must define current() and resolve()")
        self.__reader = reader

    def current(self, package_id: object) -> RuntimeSnapshot:
        snapshot = self.__reader.current(package_id)
        if type(snapshot) is not RuntimeSnapshot:
            raise PackageSnapshotError(
                "current package reader returned the wrong snapshot type"
            )
        return snapshot

    def resolve(
        self,
        package_id: object,
        current_commit_oid: object | None,
    ) -> RuntimeSnapshot:
        snapshot = self.__reader.resolve(package_id, current_commit_oid)
        if type(snapshot) is not RuntimeSnapshot:
            raise PackageSnapshotError(
                "current package reader returned the wrong snapshot type"
            )
        return snapshot


class ExecutionSnapshotResolver:
    """Exact-snapshot surface available to accepted-package operations."""

    def __init__(self, frontend: FrontendActionResolver) -> None:
        if not callable(getattr(frontend, "frontend_action", None)):
            raise TypeError("frontend resolver must define frontend_action(operation)")
        self.frontend = frontend

    def validation(self, operation: ValidationOperation) -> PackageSnapshot:
        raise PackageSnapshotError("validation requires governance composition")

    def activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> PackageSnapshot:
        raise PackageSnapshotError("activation requires governance composition")

    def validate_candidate_frontend(self, snapshot: PackageSnapshot) -> None:
        raise PackageSnapshotError("candidate validation requires governance composition")

    def frontend_action(
        self,
        operation: FrontendActionOperation,
    ) -> PackageSnapshot:
        if type(operation) is not FrontendActionOperation:
            raise TypeError("operation must be FrontendActionOperation")
        return self.frontend.frontend_action(operation)


__all__ = [
    "CurrentSnapshotReader",
    "CurrentPackageSnapshots",
    "ExecutionSnapshotResolver",
    "FrontendActionResolver",
]
