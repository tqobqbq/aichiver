"""Validation, activation, and publication operation composition."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.db.enums import LlmState
from aichiver.db.models import (
    ApexDomain,
    FrontendRegistration,
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    FrontendReleaseRetention,
    LlmJob,
    SiteAiPackage,
)
from aichiver.db.session import DirectSessionLocal
from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
    materialize_frontend,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.context.controls import PeriodicMutationOverlay
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.frontend import (
    FrontendManifest,
    FrontendReleaseRepository,
    FrontendReleaseStorage,
)
from aichiver.site_ai.runtime.governance_snapshots import (
    GovernanceSnapshotResolver,
)
from aichiver.site_ai.runtime.operation_graph import (
    SessionFactory,
    build_operation_service_graph,
)
from aichiver.site_ai.runtime.package_registry import (
    PackageSnapshot,
    PackageSnapshotError,
)
from aichiver.site_ai.runtime.protocol.activation import (
    REVIEWABLE_OPERATIONS,
    activation_baseline_matches_operation,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    OperationEnvelope,
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.services import OperationServices
from aichiver.site_ai.runtime.recovery import (
    hold_activation_backend_fence,
    hold_validation_backend_fence,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.runtime.settlement.driver import (
    PostgresSettlementDriver,
    SettlementDriver,
)
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


_GOVERNANCE_OPERATIONS = {
    ValidationOperation,
    ActivationPrepareOperation,
}
ActivationSettler = Callable[[Session, ActivationPrepareOperation], None]


@dataclass(frozen=True, slots=True)
class ProductionGovernanceOperationRuntime:
    """Governance owner for candidate validation and activation publication."""

    layout: PackageLayout
    repository: PackageRepository
    releases: PackageReleaseStore
    candidates: CandidateStore
    session_factory: SessionFactory = DirectSessionLocal
    activation_settler: ActivationSettler | None = None
    _current_packages: CurrentPackageSnapshots = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.repository.layout != self.layout:
            raise ValueError("package repository and layout differ")
        if (
            self.releases.layout != self.layout
            or self.releases.repository is not self.repository
        ):
            raise ValueError("package release store and repository differ")
        if self.candidates.root != self.layout.candidates:
            raise ValueError("candidate store and package layout differ")
        if not callable(self.session_factory):
            raise TypeError("session_factory must be callable")
        if self.activation_settler is not None and not callable(
            self.activation_settler
        ):
            raise TypeError("activation_settler must be callable or None")
        object.__setattr__(
            self,
            "_current_packages",
            CurrentPackageSnapshots(
                CurrentReleaseReader(
                    self.layout,
                    AcceptedSourceReader(self.layout),
                )
            ),
        )

    def services(self, envelope: OperationEnvelope) -> OperationServices:
        if type(envelope) is not OperationEnvelope:
            raise TypeError("envelope must be OperationEnvelope")
        if type(envelope.request) not in _GOVERNANCE_OPERATIONS:
            raise TypeError("execution operation requires execution composition")
        return build_operation_service_graph(
            envelope,
            current_packages=self._current_packages,
            session_factory=self.session_factory,
            prepare_session=self._prepare_session,
            snapshot_resolver=lambda session, frontend: GovernanceSnapshotResolver(
                candidates=self.candidates,
                releases=self.releases,
                frontend=frontend,
                activation_admission=lambda operation: (
                    self._require_activation_admission(session, operation)
                ),
                candidate_frontend_validator=lambda snapshot: (
                    _validate_candidate_frontend(session, snapshot)
                ),
            ),
            settlement_driver=self._settlement_driver,
        )

    def _settlement_driver(
        self,
        session: Session,
        urls: DirectUrls,
        periodic_overlay: Callable[[], PeriodicMutationOverlay | None],
    ) -> SettlementDriver:
        return PostgresSettlementDriver(
            session,
            urls=urls,
            session_factory=self.session_factory,
            activation_settler=(self.activation_settler or self._settle_activation),
            periodic_overlay=periodic_overlay,
        )

    @staticmethod
    def _prepare_session(
        session: Session,
        envelope: OperationEnvelope,
    ) -> None:
        if type(envelope.request) is ActivationPrepareOperation:
            hold_activation_backend_fence(session, envelope.request)
        elif type(envelope.request) is ValidationOperation:
            hold_validation_backend_fence(session, envelope.request)

    def _settle_activation(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Publish browser identity and atomically activate the frozen job."""

        job_id = _activation_job_id(operation)
        self._require_activation_publication(operation)

        preliminary = session.get(LlmJob, job_id)
        if (
            preliminary is None
            or preliminary.apex_domain_id is None
            or preliminary.target_package_id is None
        ):
            raise RuntimeError("activation job no longer owns a target")

        package = session.execute(
            select(SiteAiPackage)
            .where(SiteAiPackage.id == preliminary.target_package_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        apex = session.execute(
            select(ApexDomain)
            .where(ApexDomain.id == preliminary.apex_domain_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        job = session.execute(
            select(LlmJob)
            .where(LlmJob.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if package is None or apex is None or job is None:
            raise RuntimeError("activation coordination row disappeared")
        if (
            job.state != LlmState.PUBLISHING
            or job.operation not in REVIEWABLE_OPERATIONS
            or job.target_package_id != operation.package_id
            or job.candidate_digest != operation.reviewed_digest
            or job.activation_expected_current_package_id
            != operation.expected_current_package_id
            or not activation_baseline_matches_operation(
                job.operation,
                job.target_package_id,
                operation.expected_current_package_id,
            )
            or job.apex_domain_id != apex.id
            or job.claim_owner != operation.expected_claim_owner
            or job.claim_epoch != operation.expected_claim_epoch
            or package.id != operation.package_id
            or package.is_active is not False
            or apex.site_ai_package_id != operation.expected_current_package_id
            or apex.pending_site_ai_package_id != operation.package_id
            or apex.site_ai_package_waiting is not True
        ):
            raise RuntimeError("activation coordination baseline changed")

        self._publish_frontend(session, operation)
        package.is_active = True
        apex.site_ai_package_id = operation.package_id
        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = False
        job.state = LlmState.ACTIVATED
        session.flush()

    def _require_activation_admission(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Linearize package-code admission against workflow/delete state."""

        job_id = _activation_job_id(operation)
        baseline = session.execute(
            select(
                LlmJob.state.label("job_state"),
                LlmJob.operation.label("job_operation"),
                LlmJob.target_package_id.label("job_package_id"),
                LlmJob.candidate_digest.label("job_candidate_digest"),
                LlmJob.activation_expected_current_package_id.label(
                    "job_activation_expected_current_package_id"
                ),
                LlmJob.apex_domain_id.label("job_apex_id"),
                LlmJob.claim_owner.label("job_claim_owner"),
                LlmJob.claim_epoch.label("job_claim_epoch"),
                SiteAiPackage.id.label("package_id"),
                SiteAiPackage.is_active.label("package_is_active"),
                ApexDomain.id.label("apex_id"),
                ApexDomain.site_ai_package_id.label("apex_current_package_id"),
                ApexDomain.pending_site_ai_package_id.label("apex_pending_package_id"),
                ApexDomain.site_ai_package_waiting.label("apex_waiting"),
            )
            .select_from(LlmJob)
            .join(
                SiteAiPackage,
                SiteAiPackage.id == LlmJob.target_package_id,
            )
            .join(ApexDomain, ApexDomain.id == LlmJob.apex_domain_id)
            .where(LlmJob.id == job_id)
        ).one_or_none()
        if (
            baseline is None
            or baseline.job_state != LlmState.PUBLISHING
            or baseline.job_operation not in REVIEWABLE_OPERATIONS
            or baseline.job_package_id != operation.package_id
            or baseline.job_candidate_digest != operation.reviewed_digest
            or baseline.job_activation_expected_current_package_id
            != operation.expected_current_package_id
            or not activation_baseline_matches_operation(
                baseline.job_operation,
                baseline.job_package_id,
                operation.expected_current_package_id,
            )
            or baseline.job_apex_id != baseline.apex_id
            or baseline.job_claim_owner != operation.expected_claim_owner
            or baseline.job_claim_epoch != operation.expected_claim_epoch
            or baseline.package_id != operation.package_id
            or baseline.package_is_active is not False
            or baseline.apex_current_package_id != operation.expected_current_package_id
            or baseline.apex_pending_package_id != operation.package_id
            or baseline.apex_waiting is not True
        ):
            raise PackageSnapshotError(
                "activation coordination baseline changed before package execution"
            )

    def _require_activation_publication(
        self,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Re-sample frozen publication storage immediately before DB CAS."""

        expected = operation.expected_commit
        first = (
            self.repository.publishing_candidate(
                operation.package_id,
                operation.job_id,
            ),
            self.repository.accepted_commit(operation.package_id),
            self.releases.pointer_commit(operation.package_id),
        )
        if first != (expected, expected, expected):
            raise RuntimeError("activation publication is not at the frozen target")

        predecessor = operation.expected_pointer_predecessor
        if expected != predecessor:
            expected_parents = () if predecessor is None else (predecessor,)
            if self.repository.commit_parents(expected) != expected_parents:
                raise RuntimeError("activation publication ancestry changed")

        release = self.releases.verify_release(
            package_id=operation.package_id,
            commit_oid=expected,
            expected_digest=operation.reviewed_digest,
        )
        if (
            release.commit_oid != expected
            or release.digest != operation.reviewed_digest
            or (
                self.repository.publishing_candidate(
                    operation.package_id,
                    operation.job_id,
                ),
                self.repository.accepted_commit(operation.package_id),
                self.releases.pointer_commit(operation.package_id),
            )
            != first
        ):
            raise RuntimeError("activation publication changed before settlement")

    def _publish_frontend(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        registration_row = session.get(FrontendRegistration, operation.package_id)
        registration = (
            None
            if registration_row is None
            else FrontendRegistrationIdentity(
                str(registration_row.registered_name),
                str(registration_row.static_root),
            )
        )
        revision = frontend_revision_token(
            package_id=operation.package_id,
            source_commit_oid=operation.expected_commit,
            source_digest=operation.reviewed_digest,
            registration=registration,
        )
        materialized_digest: str | None = None
        if registration is not None:
            release = self.releases.verify_release(
                package_id=operation.package_id,
                commit_oid=operation.expected_commit,
                expected_digest=operation.reviewed_digest,
            )
            storage = FrontendReleaseStorage(
                self.layout.state_root / "runtime" / "frontend" / "releases"
            )
            materialized = storage.materialize(
                source_root=release.source,
                registration=registration,
                package_revision=revision,
            )
            materialized_digest = materialized.materialized_digest

        manifest = FrontendManifest(
            package_id=operation.package_id,
            package_revision=revision,
            source_commit_oid=operation.expected_commit,
            source_digest=operation.reviewed_digest,
            registered_name=(None if registration is None else registration.name),
            static_root=(None if registration is None else registration.static_root),
            materialized_digest=materialized_digest,
        )
        current_rows = tuple(
            session.scalars(
                select(FrontendReleaseManifestRow.package_revision)
                .outerjoin(
                    FrontendReleaseRetention,
                    FrontendReleaseRetention.package_revision
                    == FrontendReleaseManifestRow.package_revision,
                )
                .where(
                    FrontendReleaseManifestRow.package_id == operation.package_id,
                    FrontendReleaseRetention.package_revision.is_(None),
                )
            )
        )
        if len(current_rows) > 1:
            raise RuntimeError("package has multiple current frontend manifests")
        predecessor = None if not current_rows else str(current_rows[0])
        now = session.scalar(select(func.clock_timestamp()))
        if not isinstance(now, datetime):
            raise RuntimeError("database clock returned an invalid timestamp")
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        FrontendReleaseRepository().publish(
            session,
            manifest,
            predecessor_revision=predecessor,
            superseded_until=now.astimezone(UTC) + timedelta(minutes=5),
        )


def _activation_job_id(operation: ActivationPrepareOperation) -> int:
    try:
        job_id = int(operation.job_id)
    except ValueError as exc:
        raise PackageSnapshotError(
            "activation job ID is not a database identity"
        ) from exc
    if str(job_id) != operation.job_id:
        raise PackageSnapshotError("activation job ID is not canonical")
    return job_id


def _validate_candidate_frontend(
    session: Session,
    snapshot: PackageSnapshot,
) -> None:
    session.flush()
    row = session.get(FrontendRegistration, snapshot.package_id)
    if row is None:
        return
    registration = FrontendRegistrationIdentity(
        str(row.registered_name),
        str(row.static_root),
    )
    revision = frontend_revision_token(
        package_id=snapshot.package_id,
        source_commit_oid=None,
        source_digest=snapshot.digest,
        registration=registration,
    )
    with TemporaryDirectory(prefix="aichiver-site-ai-frontend-validation-") as root:
        materialize_frontend(
            source_root=snapshot.source,
            registration=registration,
            package_revision=revision,
            destination=Path(root) / "release",
        )


__all__ = [
    "ProductionGovernanceOperationRuntime",
]
