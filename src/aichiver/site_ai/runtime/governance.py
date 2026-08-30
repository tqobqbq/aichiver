"""Validation and DB-authoritative activation operation composition."""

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
    FrontendReleaseManifest as FrontendReleaseManifestRow,
    LlmJob,
    SiteAiPackage,
)
from aichiver.db.session import DirectSessionLocal
from aichiver.site_ai.extensions.frontend import (
    frontend_revision_token,
    materialize_frontend,
)
from aichiver.site_ai.package.contract import parse_package_contract
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.context.controls import PeriodicMutationOverlay
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.frontend import (
    FrontendReleaseRepository,
    FrontendReleaseStorage,
)
from aichiver.site_ai.runtime.governance_snapshots import GovernanceSnapshotResolver
from aichiver.site_ai.runtime.governance_frontend import (
    activation_frontend_manifest,
    require_prepared_frontend,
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
from aichiver.site_ai.runtime.settlement.driver import (
    PostgresSettlementDriver,
    SettlementDriver,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.workflow.state import ClaimToken
from aichiver.site_ai.workflow.store.store import WorkflowStore


_GOVERNANCE_OPERATIONS = {ValidationOperation, ActivationPrepareOperation}
ActivationSettler = Callable[[Session, ActivationPrepareOperation], None]


@dataclass(frozen=True, slots=True)
class ProductionGovernanceOperationRuntime:
    """Governance worker bound only to Git commits, exports, and workflow DB."""

    layout: PackageLayout
    repository: PackageRepository
    exports: CommitExportStore
    application_deployment_revision: str
    url_blacklist: object
    session_factory: SessionFactory = DirectSessionLocal
    activation_settler: ActivationSettler | None = None
    _current_packages: CurrentPackageSnapshots = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if self.repository.layout is not self.layout:
            raise ValueError("package repository and layout differ")
        if (
            self.exports.layout is not self.layout
            or self.exports.repository is not self.repository
        ):
            raise ValueError("package export store and repository differ")
        if not callable(self.session_factory):
            raise TypeError("session_factory must be callable")
        if not callable(getattr(self.url_blacklist, "matches", None)):
            raise TypeError("url_blacklist must define matches()")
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
                    self.exports,
                    self.session_factory,
                    application_deployment_revision=(
                        self.application_deployment_revision
                    ),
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
                repository=self.repository,
                exports=self.exports,
                frontend=frontend,
                validation_admission=lambda operation: (
                    self._require_validation_admission(session, operation)
                ),
                activation_admission=lambda operation: (
                    self._require_activation_admission(session, operation)
                ),
                candidate_frontend_validator=lambda snapshot: (
                    _validate_candidate_frontend(session, snapshot)
                ),
            ),
            settlement_driver=self._settlement_driver,
            url_blacklist=self.url_blacklist,
            resource_layout=self.layout,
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

    def _require_validation_admission(
        self,
        session: Session,
        operation: ValidationOperation,
    ) -> int:
        job_id = _operation_job_id(operation.job_id, operation="validation")
        row = session.execute(
            select(
                LlmJob.state,
                LlmJob.target_package_id,
                LlmJob.candidate_commit_oid,
            ).where(LlmJob.id == job_id)
        ).one_or_none()
        if (
            row is None
            or job_id != operation.candidate_id
            or row.state != LlmState.VALIDATING
            or row.target_package_id is None
            or row.candidate_commit_oid != operation.candidate_commit_oid
        ):
            raise PackageSnapshotError("validation candidate is no longer current")
        return int(row.target_package_id)

    def _require_activation_admission(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Admit candidate code only while the exact DB baseline is publishing."""

        job_id = _operation_job_id(operation.job_id, operation="activation")
        baseline = session.execute(
            select(
                LlmJob.state.label("job_state"),
                LlmJob.operation.label("job_operation"),
                LlmJob.target_package_id.label("job_package_id"),
                LlmJob.candidate_commit_oid.label("job_candidate_commit_oid"),
                LlmJob.activation_expected_current_package_id.label(
                    "job_expected_current_package_id"
                ),
                LlmJob.activation_expected_current_commit_oid.label(
                    "job_expected_current_commit_oid"
                ),
                LlmJob.apex_domain_id.label("job_apex_id"),
                LlmJob.claim_owner.label("job_claim_owner"),
                LlmJob.claim_epoch.label("job_claim_epoch"),
                SiteAiPackage.id.label("package_id"),
                SiteAiPackage.is_active.label("package_is_active"),
                SiteAiPackage.current_commit_oid.label("package_current_commit_oid"),
                ApexDomain.id.label("apex_id"),
                ApexDomain.site_ai_package_id.label("apex_current_package_id"),
                ApexDomain.pending_site_ai_package_id.label(
                    "apex_pending_package_id"
                ),
                ApexDomain.site_ai_package_waiting.label("apex_waiting"),
            )
            .select_from(LlmJob)
            .join(SiteAiPackage, SiteAiPackage.id == LlmJob.target_package_id)
            .join(ApexDomain, ApexDomain.id == LlmJob.apex_domain_id)
            .where(LlmJob.id == job_id)
        ).one_or_none()
        if (
            baseline is None
            or baseline.job_state != LlmState.PUBLISHING
            or baseline.job_operation not in REVIEWABLE_OPERATIONS
            or baseline.job_package_id != operation.package_id
            or baseline.job_candidate_commit_oid != operation.candidate_commit_oid
            or baseline.job_expected_current_package_id
            != operation.expected_current_package_id
            or baseline.job_expected_current_commit_oid
            != operation.expected_current_commit_oid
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
            or baseline.package_current_commit_oid
            != operation.expected_current_commit_oid
            or baseline.apex_current_package_id
            != operation.expected_current_package_id
            or baseline.apex_pending_package_id != operation.package_id
            or baseline.apex_waiting is not True
        ):
            raise PackageSnapshotError(
                "activation coordination baseline changed before package execution"
            )

    def _settle_activation(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Publish frontend identity and cut current commit in one root transaction."""

        self._require_activation_publication(operation)
        self._publish_frontend(session, operation)
        WorkflowStore(session).settle_activation(
            ClaimToken(
                job_id=_operation_job_id(operation.job_id, operation="activation"),
                owner=operation.expected_claim_owner,
                epoch=operation.expected_claim_epoch,
            ),
            target_commit_oid=operation.candidate_commit_oid,
            expected_current_package_id=operation.expected_current_package_id,
            expected_current_commit_oid=operation.expected_current_commit_oid,
        )

    def _require_activation_publication(
        self,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Re-sample immutable Git/export preparation immediately before DB CAS."""

        commit = self.repository.require_commit(operation.candidate_commit_oid)
        ref = self.layout.revision_ref(operation.package_id, commit)
        if self.repository.read_ref(ref, require_commit=True) != commit:
            raise RuntimeError("activation revision is not retained")
        release = self.exports.locate(
            package_id=operation.package_id,
            commit_oid=commit,
        )
        if (
            release.revision != commit
            or self.repository.read_ref(ref, require_commit=True) != commit
        ):
            raise RuntimeError("activation publication changed before settlement")

    def _publish_frontend(
        self,
        session: Session,
        operation: ActivationPrepareOperation,
    ) -> None:
        manifest = activation_frontend_manifest(operation)
        storage = FrontendReleaseStorage(
            self.layout.state_root / "runtime" / "frontend" / "releases"
        )
        require_prepared_frontend(storage, manifest)
        _settle_frontend_registration(session, operation)
        current_rows = tuple(
            session.scalars(
                select(FrontendReleaseManifestRow.package_revision).where(
                    FrontendReleaseManifestRow.package_id == operation.package_id,
                    FrontendReleaseManifestRow.superseded_until.is_(None),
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


def _operation_job_id(value: str, *, operation: str) -> int:
    try:
        job_id = int(value)
    except ValueError as exc:
        raise PackageSnapshotError(
            f"{operation} job ID is not a database identity"
        ) from exc
    if str(job_id) != value:
        raise PackageSnapshotError(
            f"{operation} job ID is not canonical"
        )
    return job_id


def _validate_candidate_frontend(
    session: Session,
    snapshot: PackageSnapshot,
) -> None:
    del session
    registration = parse_package_contract(snapshot.source).frontend_registration
    if registration is None:
        return
    revision = frontend_revision_token(
        package_id=snapshot.package_id,
        source_revision=snapshot.revision,
        registration=registration,
    )
    with TemporaryDirectory(prefix="aichiver-site-ai-frontend-validation-") as root:
        materialize_frontend(
            source_root=snapshot.source,
            registration=registration,
            package_revision=revision,
            destination=Path(root) / "release",
        )


def _settle_frontend_registration(
    session: Session,
    operation: ActivationPrepareOperation,
) -> None:
    """Project the commit's declarative registration into current DB state."""

    package = session.get(SiteAiPackage, operation.package_id)
    if package is None:
        raise RuntimeError("frontend target package disappeared")
    registration = operation.frontend_registration
    package.frontend_registered_name = (
        None if registration is None else registration.name
    )
    package.frontend_static_root = (
        None if registration is None else registration.static_root
    )


__all__ = ["ProductionGovernanceOperationRuntime"]
