"""Immutable candidate and activation source resolution for governance."""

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
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore


class GovernanceSnapshotResolver:
    """Resolve only the immutable identity frozen into a governance operation."""

    def __init__(
        self,
        *,
        candidates: CandidateStore,
        releases: PackageReleaseStore,
        frontend: FrontendActionResolver,
        activation_admission: Callable[[ActivationPrepareOperation], None],
        candidate_frontend_validator: Callable[[PackageSnapshot], None] | None = None,
    ) -> None:
        if not isinstance(candidates, CandidateStore):
            raise TypeError("candidates must be CandidateStore")
        if not isinstance(releases, PackageReleaseStore):
            raise TypeError("releases must be PackageReleaseStore")
        if not callable(getattr(frontend, "frontend_action", None)):
            raise TypeError("frontend resolver must define frontend_action(operation)")
        if not callable(activation_admission):
            raise TypeError("activation_admission must be callable")
        if candidate_frontend_validator is not None and not callable(
            candidate_frontend_validator
        ):
            raise TypeError("candidate_frontend_validator must be callable or None")
        self.candidates = candidates
        self.releases = releases
        self.frontend = frontend
        self.activation_admission = activation_admission
        self.candidate_frontend_validator = candidate_frontend_validator

    def validation(self, operation: ValidationOperation) -> PackageSnapshot:
        if type(operation) is not ValidationOperation:
            raise TypeError("operation must be ValidationOperation")
        seal = self.candidates.find(
            operation.candidate_id,
            operation.tree_digest,
        )
        tree = self.candidates.tree(seal)
        if tree.digest != operation.tree_digest:
            raise PackageSnapshotError(
                "sealed candidate digest changed during resolution"
            )
        return PackageSnapshot(
            package_id=self.candidates.package_hint(operation.candidate_id),
            source=self.candidates.snapshot_path(seal),
            digest=operation.tree_digest,
            kind="candidate",
            candidate_id=operation.candidate_id,
        )

    def activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> PackageSnapshot:
        if type(operation) is not ActivationPrepareOperation:
            raise TypeError("operation must be ActivationPrepareOperation")
        repository = self.releases.repository
        expected = operation.expected_commit
        publishing = repository.publishing_candidate(
            operation.package_id,
            operation.job_id,
        )
        accepted = repository.accepted_commit(operation.package_id)
        if publishing != expected or accepted != expected:
            raise PackageSnapshotError(
                "activation source is not the frozen publishing commit"
            )

        predecessor = operation.expected_pointer_predecessor
        pointer = self.releases.pointer_commit(operation.package_id)
        if pointer not in {predecessor, expected}:
            raise PackageSnapshotError(
                "activation runtime pointer left its frozen lineage"
            )
        if expected != predecessor:
            parents = repository.commit_parents(expected)
            expected_parents = () if predecessor is None else (predecessor,)
            if parents != expected_parents:
                raise PackageSnapshotError(
                    "activation commit is not the frozen single-parent update"
                )

        release = self.releases.verify_release(
            package_id=operation.package_id,
            commit_oid=expected,
            expected_digest=operation.reviewed_digest,
        )
        if (
            repository.publishing_candidate(
                operation.package_id,
                operation.job_id,
            )
            != publishing
            or repository.accepted_commit(operation.package_id) != accepted
            or self.releases.pointer_commit(operation.package_id) != pointer
        ):
            raise PackageSnapshotError(
                "activation publication identity changed while pinning"
            )
        self.activation_admission(operation)
        return PackageSnapshot(
            package_id=operation.package_id,
            source=release.source,
            digest=release.digest,
            kind="activation",
            commit_oid=release.commit_oid,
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
