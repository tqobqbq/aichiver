"""Commit-addressed source resolution for governance operations."""

from __future__ import annotations

from collections.abc import Callable

from aichiver.site_ai.runtime.package_registry import (
    PackageSnapshot,
    PackageSnapshotError,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.snapshots import FrontendActionResolver
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository


class GovernanceSnapshotResolver:
    """Resolve the exact Git commit frozen into a governance operation."""

    def __init__(
        self,
        *,
        repository: PackageRepository,
        exports: CommitExportStore,
        frontend: FrontendActionResolver,
        validation_admission: Callable[[ValidationOperation], int],
        activation_admission: Callable[[ActivationPrepareOperation], None],
        candidate_frontend_validator: Callable[[PackageSnapshot], None] | None = None,
    ) -> None:
        if not isinstance(repository, PackageRepository):
            raise TypeError("repository must be PackageRepository")
        if not isinstance(exports, CommitExportStore):
            raise TypeError("exports must be CommitExportStore")
        if exports.repository is not repository:
            raise ValueError("repository and export store differ")
        if not callable(getattr(frontend, "frontend_action", None)):
            raise TypeError("frontend resolver must define frontend_action(operation)")
        if not callable(validation_admission):
            raise TypeError("validation_admission must be callable")
        if not callable(activation_admission):
            raise TypeError("activation_admission must be callable")
        if candidate_frontend_validator is not None and not callable(
            candidate_frontend_validator
        ):
            raise TypeError("candidate_frontend_validator must be callable or None")
        self.repository = repository
        self.exports = exports
        self.frontend = frontend
        self.validation_admission = validation_admission
        self.activation_admission = activation_admission
        self.candidate_frontend_validator = candidate_frontend_validator

    def validation(self, operation: ValidationOperation) -> PackageSnapshot:
        if type(operation) is not ValidationOperation:
            raise TypeError("operation must be ValidationOperation")
        commit = self.repository.require_commit(operation.candidate_commit_oid)
        package_id = self.validation_admission(operation)
        exported = self.exports.materialize(
            package_id=package_id,
            commit_oid=commit,
        )
        return PackageSnapshot(
            package_id=package_id,
            source=exported.source,
            revision=commit,
            kind="candidate",
            candidate_id=operation.candidate_id,
        )

    def activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> PackageSnapshot:
        if type(operation) is not ActivationPrepareOperation:
            raise TypeError("operation must be ActivationPrepareOperation")
        commit = self.repository.require_commit(operation.candidate_commit_oid)
        revision_ref = self.repository.layout.revision_ref(
            operation.package_id,
            commit,
        )
        if self.repository.read_ref(revision_ref, require_commit=True) != commit:
            raise PackageSnapshotError("activation revision is not retained")
        exported = self.exports.locate(
            package_id=operation.package_id,
            commit_oid=commit,
        )
        self.activation_admission(operation)
        if self.repository.read_ref(revision_ref, require_commit=True) != commit:
            raise PackageSnapshotError("activation revision changed while pinning")
        return PackageSnapshot(
            package_id=operation.package_id,
            source=exported.source,
            revision=commit,
            kind="activation",
        )

    def validate_candidate_frontend(self, snapshot: PackageSnapshot) -> None:
        if type(snapshot) is not PackageSnapshot or snapshot.kind != "candidate":
            raise TypeError(
                "candidate frontend validation requires a candidate snapshot"
            )
        validator = self.candidate_frontend_validator
        if validator is not None:
            validator(snapshot)

    def frontend_action(
        self,
        operation: FrontendActionOperation,
    ) -> PackageSnapshot:
        if type(operation) is not FrontendActionOperation:
            raise TypeError("operation must be FrontendActionOperation")
        return self.frontend.frontend_action(operation)


__all__ = ["GovernanceSnapshotResolver"]
