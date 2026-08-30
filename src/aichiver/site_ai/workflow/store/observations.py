"""Workflow readback, coordination observations, and ownership fences."""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import select

from aichiver.site_ai.runtime.protocol.activation import REVIEWABLE_OPERATIONS
from aichiver.site_ai.workflow.state import (
    ClaimToken,
    JobSnapshot,
    PACKAGE_UPDATING,
    STATE_ACTIVATED,
    STATE_AWAITING_REVIEW,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_VALIDATING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    require_commit_oid,
    require_job_state,
    require_package_id,
    require_review_epoch,
)

from .claims import _job_id
from .models import (
    ActivationObservation,
    PackageCoordination,
    _package_current_commit_oid,
    _package_status,
)


class _ObservationOperations:
    def get_job(self, job_id: int) -> JobSnapshot:
        job_id = _job_id(job_id)
        row = self.db.execute(
            select(self.models.job)
            .where(self.models.job.id == job_id)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            raise WorkflowNotFound(f"Site-AI job {job_id} does not exist")
        return job_snapshot(row)

    def list_jobs(
        self, *, states: Iterable[str] | None = None
    ) -> tuple[JobSnapshot, ...]:
        statement = select(self.models.job).order_by(self.models.job.id)
        if states is not None:
            values = tuple(dict.fromkeys(require_job_state(state) for state in states))
            if not values:
                return ()
            statement = statement.where(self.models.job.state.in_(values))
        rows = self.db.execute(statement).scalars().all()
        return tuple(job_snapshot(row) for row in rows)

    def assert_review_fence(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        """Lock and prove the exact still-open human-review identity."""

        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        epoch = require_review_epoch(expected_review_epoch)
        snapshot = job_snapshot(self._lock_job(job_id))
        if (
            snapshot.state != STATE_AWAITING_REVIEW
            or snapshot.candidate_commit_oid != commit_oid
            or snapshot.claim_epoch != epoch
            or snapshot.claim_owner is not None
        ):
            raise WorkflowConflict("review identity is stale")
        return snapshot

    def list_package_coordination(self) -> tuple[PackageCoordination, ...]:
        packages = (
            self.db.execute(
                select(self.models.package).order_by(self.models.package.id)
            )
            .scalars()
            .all()
        )
        job_rows = self.db.execute(
            select(self.models.job.id, self.models.job.target_package_id)
            .where(self.models.job.target_package_id.is_not(None))
            .order_by(self.models.job.id)
        ).all()
        writers: dict[int, list[int]] = {}
        for job_id, package_id in job_rows:
            writers.setdefault(int(package_id), []).append(int(job_id))
        coordination: list[PackageCoordination] = []
        for package in packages:
            package_id = int(package.id)
            current_commit_oid = _package_current_commit_oid(package)
            if package_id == 0:
                continue
            coordination.append(
                PackageCoordination(
                    package_id=package_id,
                    status=_package_status(package),
                    current_commit_oid=current_commit_oid,
                    writer_job_ids=tuple(writers.get(package_id, ())),
                )
            )
        return tuple(coordination)

    def lock_package_coordination(
        self,
        package_id: int,
    ) -> PackageCoordination | None:
        """Freeze one package's DB ownership while external assets are checked."""

        package_id = require_package_id(package_id)
        package = self.db.execute(
            select(self.models.package)
            .where(self.models.package.id == package_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if package is None:
            return None
        jobs = (
            self.db.execute(
                select(self.models.job)
                .where(self.models.job.target_package_id == package_id)
                .order_by(self.models.job.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        snapshots = tuple(job_snapshot(row) for row in jobs)
        return PackageCoordination(
            package_id=package_id,
            status=_package_status(package),
            current_commit_oid=_package_current_commit_oid(package),
            writer_job_ids=tuple(snapshot.job_id for snapshot in snapshots),
        )

    def package_exists(self, package_id: int) -> bool:
        package_id = require_package_id(package_id)
        return (
            self.db.execute(
                select(self.models.package.id).where(
                    self.models.package.id == package_id
                )
            ).scalar_one_or_none()
            is not None
        )

    def observe_activation(self, job_id: int) -> ActivationObservation:
        job_id = _job_id(job_id)
        job_model = self.models.job
        apex_model = self.models.apex
        package_model = self.models.package
        rows = self.db.execute(
            select(job_model, apex_model, package_model)
            .join(apex_model, apex_model.id == job_model.apex_domain_id)
            .join(package_model, package_model.id == job_model.target_package_id)
            .where(job_model.id == job_id)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if rows is None:
            raise WorkflowNotFound(f"Site-AI job {job_id} does not exist")
        job_row, apex, package = rows
        job = job_snapshot(job_row)
        if job.apex_domain_id is None or job.target_package_id is None:
            raise WorkflowInvariantError("activation job has no apex or target")
        package_current_commit_oid = _package_current_commit_oid(package)
        return ActivationObservation(
            job=job,
            apex_current_package_id=int(apex.site_ai_package_id),
            apex_pending_package_id=(
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            ),
            apex_waiting=bool(apex.site_ai_package_waiting),
            package_status=_package_status(package),
            package_current_commit_oid=package_current_commit_oid,
        )

    def assert_validation_fence(
        self,
        token: ClaimToken,
        *,
        expected_commit_oid: str,
    ) -> JobSnapshot:
        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        preliminary = self.get_job(token.job_id)
        if preliminary.target_package_id is None or preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("validation target is missing")
        # Package first matches the package-delete fence and every settlement
        # path; apex then job gives one global order and avoids ABBA.
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_VALIDATING)
        if row.candidate_commit_oid != commit_oid:
            raise WorkflowConflict("validation candidate commit changed")
        if (
            row.target_package_id is None
            or int(row.target_package_id) != preliminary.target_package_id
            or row.apex_domain_id is None
            or int(row.apex_domain_id) != preliminary.apex_domain_id
        ):
            raise WorkflowConflict("validation target changed")
        snapshot = job_snapshot(row)
        self._require_pending_target(apex, preliminary.target_package_id)
        if package.is_active not in {True, False}:
            raise WorkflowConflict("validation package has an unknown status")
        return snapshot

    def assert_generation_fence(self, token: ClaimToken) -> JobSnapshot:
        """Freshly prove package ownership before authoring touches assets."""

        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("generation target is missing")
        if preliminary.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not authoring a package")
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        snapshot = job_snapshot(row)
        if (
            snapshot.state not in {STATE_GENERATING, STATE_VALIDATING}
            or snapshot.claim_owner != token.owner
            or snapshot.claim_epoch != token.epoch
            or snapshot.operation != preliminary.operation
            or snapshot.target_package_id != preliminary.target_package_id
            or snapshot.apex_domain_id != preliminary.apex_domain_id
        ):
            raise WorkflowConflict("generation fence is stale")
        self._require_pending_target(apex, preliminary.target_package_id)
        if package.is_active not in {True, False}:
            raise WorkflowConflict("generation package has an unknown status")
        return snapshot

    def assert_asset_fence(
        self,
        token: ClaimToken,
        *,
        expected_state: str,
    ) -> JobSnapshot:
        """Prove a claimed job still owns its package before asset mutation."""

        expected_state = require_job_state(expected_state)
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("package asset target is missing")
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=expected_state)
        snapshot = job_snapshot(row)
        if (
            snapshot.apex_domain_id != preliminary.apex_domain_id
            or snapshot.target_package_id != preliminary.target_package_id
            or snapshot.operation != preliminary.operation
            or snapshot.candidate_commit_oid
            != preliminary.candidate_commit_oid
        ):
            raise WorkflowConflict("package asset fence is stale")
        if expected_state == STATE_ACTIVATED:
            if (
                int(apex.site_ai_package_id) != preliminary.target_package_id
                or apex.pending_site_ai_package_id is not None
                or bool(apex.site_ai_package_waiting)
                or package.is_active is not True
            ):
                raise WorkflowConflict("activated package ownership changed")
        else:
            self._require_pending_target(apex, preliminary.target_package_id)
            if package.is_active not in {True, False}:
                raise WorkflowConflict("package asset owner has an unknown status")
        return snapshot

    def assert_publication_fence(
        self,
        token: ClaimToken,
        *,
        expected_commit_oid: str,
    ) -> ActivationObservation:
        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("publication target is missing")
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        job = job_snapshot(row)
        package_current_commit_oid = _package_current_commit_oid(package)
        observed = ActivationObservation(
            job=job,
            apex_current_package_id=int(apex.site_ai_package_id),
            apex_pending_package_id=(
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            ),
            apex_waiting=bool(apex.site_ai_package_waiting),
            package_status=_package_status(package),
            package_current_commit_oid=package_current_commit_oid,
        )
        if (
            job.state != STATE_PUBLISHING
            or job.operation != preliminary.operation
            or job.candidate_commit_oid != commit_oid
            or job.claim_owner != token.owner
            or job.claim_epoch != token.epoch
            or job.target_package_id != preliminary.target_package_id
            or job.apex_domain_id != preliminary.apex_domain_id
            or job.activation_expected_current_package_id
            != preliminary.activation_expected_current_package_id
            or job.activation_expected_current_commit_oid
            != preliminary.activation_expected_current_commit_oid
            or job.activation_expected_current_package_id
            != observed.apex_current_package_id
            or job.activation_expected_current_commit_oid
            != observed.package_current_commit_oid
            or observed.apex_pending_package_id != job.target_package_id
            or not observed.apex_waiting
            or observed.package_status != PACKAGE_UPDATING
        ):
            raise WorkflowConflict("publication fence is stale")
        return observed
