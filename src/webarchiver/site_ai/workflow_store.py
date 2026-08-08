"""Transactional persistence boundary for the fresh Site-AI workflow.

Methods flush but never commit or roll back.  Callers therefore compose each
short state transition with their own transaction and external saga steps.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, Iterable

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from webarchiver.db.session import ensure_savepoint_parent_transaction
from webarchiver.site_ai.delete_intent import decode_replacement_intent
from webarchiver.site_ai.workflow_state import (
    CLAIMABLE_JOB_STATES,
    ClaimLease,
    ClaimToken,
    EXISTING_CHANGE_OPERATIONS,
    JobSnapshot,
    MAX_REVIEW_INSTRUCTION_BYTES,
    OP_CHANGE,
    OP_CREATE,
    OP_DELETE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_STATES,
    PACKAGE_UPDATING,
    REVIEWABLE_OPERATIONS,
    STATE_ABORTING,
    STATE_ACTIVATED,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    STATE_CANCELING,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_REJECTING,
    STATE_VALIDATING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    normalize_review_instruction,
    require_candidate_digest,
    require_job_state,
    require_package_id,
    require_review_epoch,
)


@dataclass(frozen=True, slots=True)
class WorkflowModels:
    job: type
    apex: type
    package: type


@dataclass(frozen=True, slots=True)
class ActivationObservation:
    job: JobSnapshot
    apex_current_package_id: int
    apex_pending_package_id: int | None
    apex_waiting: bool
    package_status: str


@dataclass(frozen=True, slots=True)
class BindingObservation:
    apex_current_package_id: int
    apex_pending_package_id: int | None
    apex_waiting: bool
    package_status: str | None


@dataclass(frozen=True, slots=True)
class PackageCoordination:
    package_id: int
    status: str
    writer_job_ids: tuple[int, ...]


@lru_cache(maxsize=1)
def default_workflow_models() -> WorkflowModels:
    # Kept lazy so the pure workflow modules remain usable while a fresh schema
    # is assembled or in tests that inject a minimal declarative model set.
    from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage

    return WorkflowModels(job=LlmJob, apex=ApexDomain, package=SiteAiPackage)


def require_package_not_reserved_for_delete(
    db: Session,
    models: WorkflowModels,
    package_id: int,
    *,
    excluding_job_id: int | None = None,
) -> None:
    """Reject a writer while a delete owns this replacement.

    The caller must first lock the package row.  Delete planning takes the
    same lock before publishing either a fencing intent or pending bindings,
    which closes both sides of the delete-versus-writer race without another
    coordination table.
    """

    package_id = require_package_id(package_id, allow_default=True)
    # Never let an unknown delete vocabulary disappear behind the valid-state
    # filters below.  Every writer/reservation decision first validates all
    # durable delete coordinators.
    delete_rows = (
        db.execute(
            select(models.job)
            .where(
                or_(
                    models.job.operation == OP_DELETE,
                    models.job.state.in_((STATE_FENCING, STATE_DRAINING)),
                )
            )
            .order_by(models.job.id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    for row in delete_rows:
        snapshot = job_snapshot(row)
        assert snapshot.target_package_id is not None
        decode_replacement_intent(
            snapshot.review_instruction,
            snapshot.target_package_id,
        )
    if package_id == 0:
        return
    job = models.job
    apex = models.apex
    reservation = (
        select(job.id)
        .join(
            apex,
            and_(
                apex.site_ai_package_id == job.target_package_id,
                apex.site_ai_package_waiting.is_(True),
            ),
        )
        .where(
            job.operation == OP_DELETE,
            job.state == STATE_DRAINING,
            apex.pending_site_ai_package_id == package_id,
        )
        .limit(1)
    )
    if excluding_job_id is not None:
        reservation = reservation.where(job.id != excluding_job_id)
    if db.execute(reservation).scalar_one_or_none() is not None:
        raise WorkflowConflict(
            "package is reserved as a draining delete replacement"
        )

    fencing_statement = select(
        job.target_package_id,
        job.review_instruction,
    ).where(
        job.operation == OP_DELETE,
        job.state == STATE_FENCING,
    )
    if excluding_job_id is not None:
        fencing_statement = fencing_statement.where(job.id != excluding_job_id)
    fencing = db.execute(fencing_statement).all()
    for target_package_id, encoded in fencing:
        if target_package_id is None:
            raise WorkflowInvariantError("delete coordinator has no target package")
        replacements = decode_replacement_intent(
            encoded,
            require_package_id(int(target_package_id)),
        )
        if package_id in replacements.values():
            raise WorkflowConflict(
                "package is reserved as a fencing delete replacement"
            )


class WorkflowStore:
    """The only supported writer of apex/package/job coordination state."""

    def __init__(
        self,
        db: Session,
        *,
        models: WorkflowModels | None = None,
    ) -> None:
        self.db = db
        self.models = models or default_workflow_models()

    # -- Workflow creation and target selection ---------------------------------

    def begin_apex_workflow(
        self,
        apex_domain_id: int,
        *,
        instruction: str | None = None,
    ) -> JobSnapshot:
        """Fence one apex while its LLM decides none/create/reuse/change."""

        self._prepare_write()
        apex = self._lock_apex(apex_domain_id)
        self._require_apex_available(apex)
        self._require_no_apex_job(apex_domain_id)
        self._require_not_delete_fenced(int(apex.site_ai_package_id))

        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = True
        row = self.models.job(
            apex_domain_id=int(apex.id),
            target_package_id=None,
            operation=OP_SELECT,
            state=STATE_GENERATING,
            review_instruction=_optional_instruction(instruction),
            candidate_digest=None,
            claim_owner=None,
            claim_epoch=0,
            claim_expires_at=None,
        )
        self.db.add(row)
        self.db.flush()
        return job_snapshot(row)

    def begin_repair(
        self,
        apex_domain_id: int,
        package_id: int,
        *,
        instruction: str | None = None,
    ) -> JobSnapshot:
        """Start fail-closed repair of a reproducibly broken live package."""

        package_id = require_package_id(package_id)
        self._prepare_write()
        package = self._lock_package(package_id)
        apex = self._lock_apex(apex_domain_id)
        self._require_apex_available(apex)
        if int(apex.site_ai_package_id) != package_id:
            raise WorkflowInvariantError(
                "repair target is not the apex current package"
            )
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowInvariantError("repair target has an unknown status")
        self._require_no_apex_job(apex_domain_id)
        self._require_no_package_writer(package_id)
        self._require_not_delete_fenced(package_id)
        self._require_not_delete_replacement(package_id)

        package.status = PACKAGE_UPDATING
        apex.pending_site_ai_package_id = package_id
        apex.site_ai_package_waiting = True
        row = self.models.job(
            apex_domain_id=int(apex.id),
            target_package_id=package_id,
            operation=OP_REPAIR,
            state=STATE_GENERATING,
            review_instruction=_optional_instruction(instruction),
            candidate_digest=None,
            claim_owner=None,
            claim_epoch=0,
            claim_expires_at=None,
        )
        self.db.add(row)
        self.db.flush()
        return job_snapshot(row)

    def create_target(self, token: ClaimToken) -> JobSnapshot:
        """Allocate a never-reused package row after the LLM chooses create."""

        self._prepare_write()
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("create workflow has no apex")
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_GENERATING)
        self._require_unselected(row)
        self._require_pending_open(apex)
        # The workflow may have started just before a package-wide delete
        # fence committed.  Recheck the apex binding before creating a new
        # pending target so an old selection claim cannot reopen that apex.
        self._require_not_delete_fenced(int(apex.site_ai_package_id))

        package = self.models.package(status=PACKAGE_UPDATING)
        self.db.add(package)
        self.db.flush()
        package_id = require_package_id(int(package.id))
        row.operation = OP_CREATE
        row.target_package_id = package_id
        apex.pending_site_ai_package_id = package_id
        self.db.flush()
        return job_snapshot(row)

    def select_existing_target(
        self,
        token: ClaimToken,
        package_id: int,
    ) -> JobSnapshot:
        """Freeze an active nonzero target as reuse or in-place change."""

        package_id = require_package_id(package_id)
        self._prepare_write()
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("package selection workflow has no apex")
        package = self._lock_package(package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_GENERATING)
        self._require_unselected(row)
        self._require_pending_open(apex)
        self._require_not_delete_fenced(int(apex.site_ai_package_id))
        if package.status != PACKAGE_ACTIVE:
            raise WorkflowConflict("only an active package can be selected")
        self._require_no_package_writer(package_id, excluding_job_id=token.job_id)
        self._require_not_delete_fenced(package_id, excluding_job_id=token.job_id)
        self._require_not_delete_replacement(package_id)

        row.target_package_id = package_id
        row.operation = (
            OP_CHANGE if int(apex.site_ai_package_id) == package_id else OP_REUSE
        )
        apex.pending_site_ai_package_id = package_id
        self.db.flush()
        return job_snapshot(row)

    def fence_runtime_change(self, token: ClaimToken) -> JobSnapshot:
        """Close live admission after the first non-lifecycle source change."""

        preliminary = self.get_job(token.job_id)
        if preliminary.target_package_id is None:
            raise WorkflowInvariantError("workflow target is not selected")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_GENERATING)
        if row.operation == OP_SELECT:
            raise WorkflowInvariantError("workflow target is not frozen")
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowInvariantError("package has an unknown status")
        package.status = PACKAGE_UPDATING
        self.db.flush()
        return job_snapshot(row)

    # -- Worker claims and validation -------------------------------------------

    def take_claim(
        self,
        job_id: int,
        *,
        owner: str,
        now: datetime,
        expires_at: datetime,
        states: Iterable[str],
    ) -> ClaimLease:
        owner = _normalize_owner(owner)
        state_values = tuple(
            dict.fromkeys(require_job_state(state) for state in states)
        )
        if not state_values:
            raise ValueError("at least one claimable state is required")
        if any(state not in CLAIMABLE_JOB_STATES for state in state_values):
            raise WorkflowInvariantError(
                "activation-failed and delete states cannot be claimed"
            )
        if expires_at <= now:
            raise ValueError("claim expiry must be later than now")
        # Validate the complete persisted shape before the CAS can normalize a
        # malformed owner/expiry pair into an apparently valid claim.
        self.get_job(job_id)
        self._prepare_write()
        job = self.models.job
        result = self.db.execute(
            update(job)
            .where(
                job.id == job_id,
                job.state.in_(state_values),
                job.claim_epoch >= 0,
                or_(
                    job.claim_owner.is_(None),
                    job.claim_expires_at.is_(None),
                    job.claim_expires_at <= now,
                ),
            )
            .values(
                claim_owner=owner,
                claim_epoch=job.claim_epoch + 1,
                claim_expires_at=expires_at,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise WorkflowConflict("job claim was lost or is not available")
        self.db.flush()
        snapshot = self.get_job(job_id)
        token = ClaimToken(job_id=job_id, owner=owner, epoch=snapshot.claim_epoch)
        return ClaimLease(
            token=token, previous_epoch=snapshot.claim_epoch - 1, job=snapshot
        )

    def renew_claim(self, token: ClaimToken, *, expires_at: datetime) -> JobSnapshot:
        if not isinstance(expires_at, datetime):
            raise ValueError("claim expiry must be a datetime")
        self.get_job(token.job_id)
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=None,
            values={"claim_expires_at": expires_at},
            message="job claim is stale",
        )

    def release_claim(self, token: ClaimToken) -> JobSnapshot:
        self.get_job(token.job_id)
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=None,
            values={"claim_owner": None, "claim_expires_at": None},
            message="job claim is stale",
        )

    def mark_validating(self, token: ClaimToken, digest: str) -> JobSnapshot:
        digest = require_candidate_digest(digest)
        current = self.get_job(token.job_id)
        if current.target_package_id is None or current.operation == OP_SELECT:
            raise WorkflowInvariantError("validation requires a frozen target")
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING,),
            expected_digest=None,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_VALIDATING,
                "candidate_digest": digest,
            },
            message="job cannot enter validation",
        )

    def mark_validation_failed(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> JobSnapshot:
        digest = require_candidate_digest(expected_digest)
        current = self.get_job(token.job_id)
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=(STATE_VALIDATING,),
            expected_digest=digest,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_GENERATING,
                "candidate_digest": None,
            },
            message="validation result is stale",
        )

    def mark_awaiting_review(self, token: ClaimToken, digest: str) -> JobSnapshot:
        digest = require_candidate_digest(digest)
        current = self.get_job(token.job_id)
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=(STATE_VALIDATING,),
            expected_digest=digest,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_AWAITING_REVIEW,
                "candidate_digest": digest,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="validated candidate is stale",
        )

    def resume_review_validation(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> JobSnapshot:
        """Revalidate a sealed review after the process-local proof was lost."""

        digest = require_candidate_digest(expected_digest)
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("review validation target is missing")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_AWAITING_REVIEW)
        locked = job_snapshot(row)
        if (
            locked.apex_domain_id != preliminary.apex_domain_id
            or locked.target_package_id != preliminary.target_package_id
            or locked.operation != preliminary.operation
            or locked.candidate_digest != digest
        ):
            raise WorkflowConflict("review candidate changed before revalidation")
        self._require_pending_target(apex, preliminary.target_package_id)
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowConflict("review package has an unknown status")
        row.state = STATE_VALIDATING
        self.db.flush()
        return job_snapshot(row)

    def request_publication_revision(self, token: ClaimToken) -> JobSnapshot:
        """Return a deterministically broken accepted snapshot to generation."""

        current = self.get_job(token.job_id)
        if current.target_package_id is None:
            raise WorkflowInvariantError("publishing workflow target is missing")
        self._prepare_write()
        package = self._lock_package(current.target_package_id)
        if package.status != PACKAGE_UPDATING:
            raise WorkflowConflict("publishing package is not fenced")
        return self._cas_claimed(
            token,
            expected_states=(STATE_PUBLISHING,),
            expected_digest=current.candidate_digest,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_GENERATING,
                "candidate_digest": None,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="publication revision request is stale",
        )

    def request_no_target_cancel(self, token: ClaimToken) -> JobSnapshot:
        current = self.get_job(token.job_id)
        if current.operation != OP_SELECT or current.target_package_id is not None:
            raise WorkflowInvariantError("job has already frozen a package target")
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING,),
            expected_digest=None,
            expected_operation=OP_SELECT,
            expected_target=None,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_CANCELING,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="no-target decision is stale",
        )

    def request_abort(self, token: ClaimToken) -> JobSnapshot:
        current = self.get_job(token.job_id)
        if current.operation == OP_SELECT or current.target_package_id is None:
            raise WorkflowInvariantError("abort requires a frozen package target")
        self._prepare_write()
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING, STATE_VALIDATING),
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_ABORTING,
                "candidate_digest": None,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="abort request is stale",
        )

    def request_user_cancel(self, job_id: int) -> JobSnapshot:
        """Fence an unclaimed generation/review job for asynchronous cleanup."""

        current = self.get_job(job_id)
        if current.state not in {
            STATE_GENERATING,
            STATE_VALIDATING,
            STATE_AWAITING_REVIEW,
        }:
            raise WorkflowConflict("job is already settling")
        next_state = (
            STATE_CANCELING if current.target_package_id is None else STATE_ABORTING
        )
        self._prepare_write()
        job = self.models.job
        digest_condition = (
            job.candidate_digest.is_(None)
            if current.candidate_digest is None
            else job.candidate_digest == current.candidate_digest
        )
        target_condition = (
            job.target_package_id.is_(None)
            if current.target_package_id is None
            else job.target_package_id == current.target_package_id
        )
        return self._execute_job_cas(
            job_id,
            conditions=[
                job.id == job_id,
                job.state == current.state,
                job.claim_epoch == current.claim_epoch,
                job.operation == current.operation,
                digest_condition,
                target_condition,
            ],
            values={
                "state": next_state,
                "candidate_digest": None,
                "claim_owner": None,
                "claim_epoch": current.claim_epoch + 1,
                "claim_expires_at": None,
            },
            message="job changed before cancellation",
        )

    # -- Human review CAS --------------------------------------------------------

    def request_review_modify(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
        instruction: str,
        max_instruction_bytes: int,
    ) -> JobSnapshot:
        if not 0 < max_instruction_bytes <= MAX_REVIEW_INSTRUCTION_BYTES:
            raise ValueError("invalid review instruction byte limit")
        digest = require_candidate_digest(expected_digest)
        epoch = require_review_epoch(expected_review_epoch)
        instruction = normalize_review_instruction(
            instruction,
            max_bytes=max_instruction_bytes,
        )
        current = self.get_job(job_id)
        if current.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not reviewable")
        self._prepare_write()
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_digest=digest,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={
                "state": STATE_GENERATING,
                "review_instruction": instruction,
                "candidate_digest": None,
            },
            message="review candidate changed or was already decided",
        )

    def request_activation_failed_modify(
        self,
        job_id: int,
        *,
        expected_review_epoch: int,
        instruction: str,
        max_instruction_bytes: int,
    ) -> JobSnapshot:
        if not 0 < max_instruction_bytes <= MAX_REVIEW_INSTRUCTION_BYTES:
            raise ValueError("invalid review instruction byte limit")
        epoch = require_review_epoch(expected_review_epoch)
        instruction = normalize_review_instruction(
            instruction,
            max_bytes=max_instruction_bytes,
        )
        current = self.get_job(job_id)
        if current.operation not in {*EXISTING_CHANGE_OPERATIONS, OP_REPAIR}:
            raise WorkflowInvariantError(
                "activation_failed is only valid for an existing package"
            )
        self._prepare_write()
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_ACTIVATION_FAILED,
            expected_digest=None,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={
                "state": STATE_GENERATING,
                "review_instruction": instruction,
            },
            message="activation failure was already taken over",
        )

    def request_review_reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        digest = require_candidate_digest(expected_digest)
        epoch = require_review_epoch(expected_review_epoch)
        current = self.get_job(job_id)
        if current.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not reviewable")
        self._prepare_write()
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_digest=digest,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={
                "state": STATE_REJECTING,
                "candidate_digest": digest,
            },
            message="review candidate changed or was already decided",
        )

    def fence_indeterminate_review(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        """Keep an unclassifiable existing-package review fail-closed."""

        digest = require_candidate_digest(expected_digest)
        epoch = require_review_epoch(expected_review_epoch)
        preliminary = self.get_job(job_id)
        if preliminary.target_package_id is None:
            raise WorkflowInvariantError("review target is missing")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowInvariantError("package has an unknown status")
        row = self._lock_job(job_id)
        if (
            row.state != STATE_AWAITING_REVIEW
            or row.candidate_digest != digest
            or int(row.claim_epoch) != epoch
            or row.claim_owner is not None
            or row.operation != preliminary.operation
            or row.target_package_id is None
            or int(row.target_package_id) != preliminary.target_package_id
        ):
            raise WorkflowConflict("review changed before fail-closed fencing")
        package.status = PACKAGE_UPDATING
        self.db.flush()
        return job_snapshot(row)

    def request_review_accept(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        digest = require_candidate_digest(expected_digest)
        epoch = require_review_epoch(expected_review_epoch)
        preliminary = self.get_job(job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("review job has no apex or target")
        if preliminary.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not publishable")

        optimistic_current = self.db.execute(
            select(self.models.apex.site_ai_package_id).where(
                self.models.apex.id == preliminary.apex_domain_id
            )
        ).scalar_one_or_none()
        if optimistic_current is None:
            raise WorkflowInvariantError("review apex is missing")
        current_package_id = require_package_id(
            int(optimistic_current),
            allow_default=True,
        )
        self._prepare_write()
        packages = {
            package_id: self._lock_package(package_id)
            for package_id in sorted(
                {current_package_id, preliminary.target_package_id}
            )
        }
        apex = self._lock_apex(preliminary.apex_domain_id)
        if int(apex.site_ai_package_id) != current_package_id:
            raise WorkflowConflict("apex current package changed before review")
        self._require_pending_target(apex, preliminary.target_package_id)
        package = packages[preliminary.target_package_id]
        if preliminary.operation == OP_CREATE:
            if current_package_id == preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "created review target must differ from its source"
                )
            if packages[current_package_id].status != PACKAGE_ACTIVE:
                raise WorkflowConflict(
                    "create review source is not active"
                )
            if package.status != PACKAGE_UPDATING:
                raise WorkflowConflict(
                    "created review target is not updating"
                )
        elif preliminary.operation == OP_REUSE:
            if current_package_id == preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "reused review target must differ from its source"
                )
            if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
                raise WorkflowInvariantError(
                    "reused review target has an unknown status"
                )
            if packages[current_package_id].status != PACKAGE_ACTIVE:
                raise WorkflowConflict(
                    "cross-package review source is not active"
                )
            self._require_no_package_writer(
                preliminary.target_package_id,
                excluding_job_id=job_id,
            )
        elif preliminary.operation in {OP_CHANGE, OP_REPAIR}:
            if current_package_id != preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "in-place review target differs from its source"
                )
            if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
                raise WorkflowInvariantError("package has an unknown status")
        else:
            raise WorkflowInvariantError("review operation shape is invalid")
        result = self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_digest=digest,
            expected_claim_epoch=epoch,
            expected_operation=preliminary.operation,
            expected_target=preliminary.target_package_id,
            values={"state": STATE_PUBLISHING},
            message="review candidate changed or was already decided",
        )
        package.status = PACKAGE_UPDATING
        self.db.flush()
        return result

    # -- Idempotent settlement after external cleanup/hooks ---------------------

    def settle_rejection(
        self,
        token: ClaimToken,
    ) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_REJECTING)

    def settle_cancel(self, token: ClaimToken) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_CANCELING)

    def settle_abort(
        self,
        token: ClaimToken,
    ) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_ABORTING)

    def settle_abort_after_accepted_advance(
        self,
        token: ClaimToken,
    ) -> JobSnapshot:
        return self._enter_activation_failed(token, expected_state=STATE_ABORTING)

    def settle_cancel_after_accepted_advance(
        self,
        token: ClaimToken,
    ) -> JobSnapshot:
        return self._enter_activation_failed(token, expected_state=STATE_CANCELING)

    def settle_rejection_after_accepted_advance(
        self,
        token: ClaimToken,
    ) -> JobSnapshot:
        return self._enter_activation_failed(token, expected_state=STATE_REJECTING)

    def fence_indeterminate_cleanup(
        self,
        token: ClaimToken,
        *,
        expected_state: str,
    ) -> JobSnapshot:
        """Keep a cleanup saga closed when its accepted-ref truth is unknown."""

        expected_state = require_job_state(expected_state)
        current = self.get_job(token.job_id)
        if current.target_package_id is None:
            raise WorkflowInvariantError("cleanup target is missing")
        self._prepare_write()
        package = self._lock_package(current.target_package_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=expected_state)
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowInvariantError("package has an unknown status")
        package.status = PACKAGE_UPDATING
        self.db.flush()
        return job_snapshot(row)

    def activate(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
        expected_current_package_id: int,
    ) -> JobSnapshot:
        """Commit the binding/status portion after formal prepare is clean."""

        digest = require_candidate_digest(expected_digest)
        expected_current_package_id = require_package_id(
            expected_current_package_id,
            allow_default=True,
        )
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("publishing job has no apex or target")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_PUBLISHING)
        if row.candidate_digest != digest:
            raise WorkflowConflict("publishing candidate digest changed")
        if (
            row.operation != preliminary.operation
            or int(row.target_package_id) != preliminary.target_package_id
        ):
            raise WorkflowConflict("publishing target changed")
        self._require_pending_target(apex, preliminary.target_package_id)
        if int(apex.site_ai_package_id) != expected_current_package_id:
            raise WorkflowConflict("apex current binding changed")
        if package.status != PACKAGE_UPDATING:
            raise WorkflowConflict("publishing package is not fenced")

        package.status = PACKAGE_ACTIVE
        apex.site_ai_package_id = preliminary.target_package_id
        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = False
        row.state = STATE_ACTIVATED
        self.db.flush()
        return job_snapshot(row)

    def finish_activation(self, token: ClaimToken) -> JobSnapshot:
        """Hard-delete a fully activated job after external cleanup succeeds."""

        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("activated job has no apex or target")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_ACTIVATED)
        if package.status != PACKAGE_ACTIVE:
            raise WorkflowConflict("activated package is not active")
        if (
            int(apex.site_ai_package_id) != preliminary.target_package_id
            or apex.pending_site_ai_package_id is not None
            or bool(apex.site_ai_package_waiting)
        ):
            raise WorkflowConflict("activated binding is not settled")
        snapshot = job_snapshot(row)
        self.db.delete(row)
        self.db.flush()
        return snapshot

    def lock_publishing_journal_owner(
        self,
        package_id: int,
        job_id: int | None,
    ) -> bool:
        """Lock a package and freshly prove that a job owns its Git journal.

        Callers may inspect or delete the corresponding external refs before
        committing this transaction.  Target selection and repair creation
        take the same package-row lock before exposing a journal, so this
        closes their intentional Git-before-COMMIT window.
        """

        package_id = require_package_id(package_id)
        if job_id is not None and (
            isinstance(job_id, bool)
            or not isinstance(job_id, int)
            or job_id <= 0
        ):
            raise WorkflowInvariantError("job id must be a positive integer")
        self._prepare_write()
        package = self.db.execute(
            select(self.models.package)
            .where(self.models.package.id == package_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if package is None:
            return False
        if str(package.status) not in PACKAGE_STATES:
            raise WorkflowInvariantError("package has an unknown status")
        if job_id is None:
            return False
        row = self.db.execute(
            select(self.models.job)
            .where(self.models.job.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        return (
            row is not None
            and row.target_package_id is not None
            and int(row.target_package_id) == package_id
        )

    # -- Reads -------------------------------------------------------------------

    def get_job(self, job_id: int) -> JobSnapshot:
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
        return tuple(
            PackageCoordination(
                package_id=int(package.id),
                status=str(package.status),
                writer_job_ids=tuple(writers.get(int(package.id), ())),
            )
            for package in packages
            if int(package.id) > 0
        )

    def lock_package_coordination(
        self,
        package_id: int,
    ) -> PackageCoordination | None:
        """Freeze one package's DB ownership while external assets are checked."""

        package_id = require_package_id(package_id)
        self._prepare_write()
        package = (
            self.db.execute(
                select(self.models.package)
                .where(self.models.package.id == package_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            .scalar_one_or_none()
        )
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
            status=str(package.status),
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
        job = self.get_job(job_id)
        if job.apex_domain_id is None or job.target_package_id is None:
            raise WorkflowInvariantError("activation job has no apex or target")
        apex = self.db.execute(
            select(self.models.apex).where(self.models.apex.id == job.apex_domain_id)
        ).scalar_one_or_none()
        package = self.db.execute(
            select(self.models.package).where(
                self.models.package.id == job.target_package_id
            )
        ).scalar_one_or_none()
        if apex is None or package is None:
            raise WorkflowInvariantError("activation coordination rows are missing")
        return ActivationObservation(
            job=job,
            apex_current_package_id=int(apex.site_ai_package_id),
            apex_pending_package_id=(
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            ),
            apex_waiting=bool(apex.site_ai_package_waiting),
            package_status=str(package.status),
        )

    def observe_binding(
        self,
        *,
        apex_domain_id: int,
        package_id: int,
    ) -> BindingObservation:
        apex = self.db.execute(
            select(self.models.apex).where(self.models.apex.id == apex_domain_id)
        ).scalar_one_or_none()
        if apex is None:
            raise WorkflowInvariantError("activation apex is missing")
        package = self.db.execute(
            select(self.models.package).where(self.models.package.id == package_id)
        ).scalar_one_or_none()
        return BindingObservation(
            apex_current_package_id=int(apex.site_ai_package_id),
            apex_pending_package_id=(
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            ),
            apex_waiting=bool(apex.site_ai_package_waiting),
            package_status=None if package is None else str(package.status),
        )

    def assert_validation_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> JobSnapshot:
        digest = require_candidate_digest(expected_digest)
        preliminary = self.get_job(token.job_id)
        if preliminary.target_package_id is None or preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("validation target is missing")
        self._prepare_write()
        # Package first matches the package-delete fence and every settlement
        # path; apex then job gives one global order and avoids ABBA.
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_VALIDATING)
        if row.candidate_digest != digest:
            raise WorkflowConflict("validation candidate digest changed")
        if (
            row.target_package_id is None
            or int(row.target_package_id) != preliminary.target_package_id
            or row.apex_domain_id is None
            or int(row.apex_domain_id) != preliminary.apex_domain_id
        ):
            raise WorkflowConflict("validation target changed")
        snapshot = job_snapshot(row)
        self._require_pending_target(apex, preliminary.target_package_id)
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
            raise WorkflowConflict("validation package has an unknown status")
        return snapshot

    def assert_generation_fence(self, token: ClaimToken) -> JobSnapshot:
        """Freshly prove package ownership before authoring touches assets."""

        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("generation target is missing")
        if preliminary.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not authoring a package")
        self._prepare_write()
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
        if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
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
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=expected_state)
        snapshot = job_snapshot(row)
        if (
            snapshot.apex_domain_id != preliminary.apex_domain_id
            or snapshot.target_package_id != preliminary.target_package_id
            or snapshot.operation != preliminary.operation
            or snapshot.candidate_digest != preliminary.candidate_digest
        ):
            raise WorkflowConflict("workflow identity changed before settlement")
        if (
            snapshot.operation != preliminary.operation
            or snapshot.target_package_id != preliminary.target_package_id
            or snapshot.apex_domain_id != preliminary.apex_domain_id
        ):
            raise WorkflowConflict("package asset fence is stale")
        if expected_state == STATE_ACTIVATED:
            if (
                int(apex.site_ai_package_id) != preliminary.target_package_id
                or apex.pending_site_ai_package_id is not None
                or bool(apex.site_ai_package_waiting)
                or package.status != PACKAGE_ACTIVE
            ):
                raise WorkflowConflict("activated package ownership changed")
        else:
            self._require_pending_target(apex, preliminary.target_package_id)
            if package.status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}:
                raise WorkflowConflict("package asset owner has an unknown status")
        return snapshot

    def assert_publication_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> ActivationObservation:
        digest = require_candidate_digest(expected_digest)
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("publication target is missing")
        self._prepare_write()
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        job = job_snapshot(row)
        observed = ActivationObservation(
            job=job,
            apex_current_package_id=int(apex.site_ai_package_id),
            apex_pending_package_id=(
                None
                if apex.pending_site_ai_package_id is None
                else int(apex.pending_site_ai_package_id)
            ),
            apex_waiting=bool(apex.site_ai_package_waiting),
            package_status=str(package.status),
        )
        if (
            job.state != STATE_PUBLISHING
            or job.candidate_digest != digest
            or job.claim_owner != token.owner
            or job.claim_epoch != token.epoch
            or job.target_package_id != preliminary.target_package_id
            or job.apex_domain_id != preliminary.apex_domain_id
            or observed.apex_pending_package_id != job.target_package_id
            or not observed.apex_waiting
            or observed.package_status != PACKAGE_UPDATING
        ):
            raise WorkflowConflict("publication fence is stale")
        return observed

    # -- Private locking, CAS, and invariants ------------------------------------

    def _prepare_write(self) -> None:
        ensure_savepoint_parent_transaction(self.db)

    def _lock_apex(self, apex_domain_id: int) -> Any:
        return self._lock_one(
            self.models.apex,
            apex_domain_id,
            label="apex",
        )

    def _lock_package(self, package_id: int) -> Any:
        return self._lock_one(
            self.models.package,
            package_id,
            label="package",
        )

    def _lock_job(self, job_id: int) -> Any:
        return self._lock_one(self.models.job, job_id, label="job")

    def _lock_one(self, model: type, row_id: int, *, label: str) -> Any:
        row = self.db.execute(
            select(model)
            .where(model.id == row_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            if label == "job":
                raise WorkflowNotFound(f"Site-AI job {row_id} does not exist")
            raise WorkflowInvariantError(f"Site-AI {label} {row_id} does not exist")
        return row

    def _cas_claimed(
        self,
        token: ClaimToken,
        *,
        expected_states: tuple[str, ...] | None,
        values: dict[str, object],
        message: str,
        expected_digest: str | None | object = ...,
        expected_operation: str | object = ...,
        expected_target: int | None | object = ...,
        expected_apex: int | None | object = ...,
    ) -> JobSnapshot:
        job = self.models.job
        conditions = [
            job.id == token.job_id,
            job.claim_owner == token.owner,
            job.claim_epoch == token.epoch,
        ]
        if expected_states is not None:
            conditions.append(job.state.in_(expected_states))
        if expected_digest is not ...:
            conditions.append(
                job.candidate_digest.is_(None)
                if expected_digest is None
                else job.candidate_digest == expected_digest
            )
        if expected_operation is not ...:
            conditions.append(job.operation == expected_operation)
        if expected_target is not ...:
            conditions.append(
                job.target_package_id.is_(None)
                if expected_target is None
                else job.target_package_id == expected_target
            )
        if expected_apex is not ...:
            conditions.append(
                job.apex_domain_id.is_(None)
                if expected_apex is None
                else job.apex_domain_id == expected_apex
            )
        return self._execute_job_cas(
            token.job_id,
            conditions=conditions,
            values=values,
            message=message,
        )

    def _cas_unclaimed_job(
        self,
        job_id: int,
        *,
        expected_state: str,
        expected_digest: str | None,
        expected_claim_epoch: int,
        values: dict[str, object],
        message: str,
        expected_operation: str | object = ...,
        expected_target: int | None | object = ...,
    ) -> JobSnapshot:
        epoch = require_review_epoch(expected_claim_epoch)
        job = self.models.job
        conditions = [
            job.id == job_id,
            job.state == expected_state,
            job.claim_owner.is_(None),
            job.claim_epoch == epoch,
            (
                job.candidate_digest.is_(None)
                if expected_digest is None
                else job.candidate_digest == expected_digest
            ),
        ]
        if expected_operation is not ...:
            conditions.append(job.operation == expected_operation)
        if expected_target is not ...:
            conditions.append(
                job.target_package_id.is_(None)
                if expected_target is None
                else job.target_package_id == expected_target
            )
        return self._execute_job_cas(
            job_id,
            conditions=conditions,
            values=values,
            message=message,
        )

    def _execute_job_cas(
        self,
        job_id: int,
        *,
        conditions: list[object],
        values: dict[str, object],
        message: str,
    ) -> JobSnapshot:
        result = self.db.execute(
            update(self.models.job)
            .where(*conditions)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise WorkflowConflict(message)
        self.db.flush()
        return self.get_job(job_id)

    def _settle_without_activation(
        self,
        token: ClaimToken,
        *,
        expected_state: str,
    ) -> JobSnapshot:
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("workflow settlement has no apex")
        self._prepare_write()
        package = (
            self._lock_package(preliminary.target_package_id)
            if preliminary.target_package_id is not None
            else None
        )
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=expected_state)
        snapshot = job_snapshot(row)
        if package is not None and package.status not in {
            PACKAGE_ACTIVE,
            PACKAGE_UPDATING,
        }:
            raise WorkflowInvariantError("package has an unknown status")
        if bool(apex.site_ai_package_waiting) is not True:
            raise WorkflowConflict("apex waiting fence was already changed")
        if apex.pending_site_ai_package_id != preliminary.target_package_id:
            raise WorkflowConflict("apex pending target changed")

        operation = str(row.operation)
        if operation == OP_SELECT:
            if package is not None:
                raise WorkflowInvariantError(
                    "unselected job unexpectedly has a package"
                )
        elif operation == OP_CREATE:
            if package is None:
                raise WorkflowInvariantError("created package is missing")
        elif operation in EXISTING_CHANGE_OPERATIONS:
            if package is None:
                raise WorkflowInvariantError("existing package is missing")
            package.status = PACKAGE_ACTIVE
        elif operation == OP_REPAIR:
            if package is None:
                raise WorkflowInvariantError("repair package is missing")
            package.status = PACKAGE_UPDATING
        else:
            raise WorkflowInvariantError(f"cannot settle operation {operation!r}")

        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = False
        self.db.delete(row)
        self.db.flush()
        if operation == OP_CREATE:
            # Clearing pending and deleting the job first releases both RESTRICT
            # references before the package row is hard-deleted.
            self.db.delete(package)
            self.db.flush()
        return snapshot

    def _enter_activation_failed(
        self,
        token: ClaimToken,
        *,
        expected_state: str,
    ) -> JobSnapshot:
        current = self.get_job(token.job_id)
        self._prepare_write()
        if current.target_package_id is None:
            raise WorkflowInvariantError("workflow target is missing")
        package = self._lock_package(current.target_package_id)
        if package.status != PACKAGE_UPDATING:
            raise WorkflowConflict("activation recovery package is not fenced")
        return self._cas_claimed(
            token,
            expected_states=(expected_state,),
            expected_digest=current.candidate_digest,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_ACTIVATION_FAILED,
                "candidate_digest": None,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="activation recovery settlement is stale",
        )

    def _require_apex_available(self, apex: Any) -> None:
        if bool(getattr(apex, "is_deleted", False)):
            raise WorkflowConflict("apex is deleted")
        if bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex already has an unfinished workflow")
        if apex.pending_site_ai_package_id is not None:
            raise WorkflowInvariantError("idle apex unexpectedly has a pending package")

    def _require_pending_open(self, apex: Any) -> None:
        if not bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex is no longer waiting")
        if apex.pending_site_ai_package_id is not None:
            raise WorkflowConflict("apex target is already selected")

    def _require_pending_target(self, apex: Any, package_id: int) -> None:
        if not bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex is no longer waiting")
        if apex.pending_site_ai_package_id != package_id:
            raise WorkflowConflict("apex pending target changed")

    def _require_unselected(self, row: Any) -> None:
        if row.operation != OP_SELECT or row.target_package_id is not None:
            raise WorkflowConflict("job target is already frozen")

    def _require_claimed_row(
        self,
        row: Any,
        token: ClaimToken,
        *,
        state: str,
    ) -> None:
        if (
            int(row.id) != token.job_id
            or row.claim_owner != token.owner
            or int(row.claim_epoch) != token.epoch
            or row.state != state
        ):
            raise WorkflowConflict("job claim or state is stale")

    def _require_no_apex_job(self, apex_domain_id: int) -> None:
        ids = (
            self.db.execute(
                select(self.models.job.id)
                .where(self.models.job.apex_domain_id == apex_domain_id)
                .limit(2)
            )
            .scalars()
            .all()
        )
        if ids:
            raise WorkflowConflict("apex already has an unfinished job")

    def _require_no_package_writer(
        self,
        package_id: int,
        *,
        excluding_job_id: int | None = None,
    ) -> None:
        statement = select(self.models.job.id).where(
            self.models.job.target_package_id == package_id
        )
        if excluding_job_id is not None:
            statement = statement.where(self.models.job.id != excluding_job_id)
        if self.db.execute(statement.limit(1)).scalar_one_or_none() is not None:
            raise WorkflowConflict("package already has an unfinished writer")

    def _require_not_delete_fenced(
        self,
        package_id: int,
        *,
        excluding_job_id: int | None = None,
    ) -> None:
        statement = select(self.models.job).where(
            self.models.job.target_package_id == package_id,
            or_(
                self.models.job.operation == OP_DELETE,
                self.models.job.state.in_((STATE_FENCING, STATE_DRAINING)),
            ),
        )
        if excluding_job_id is not None:
            statement = statement.where(self.models.job.id != excluding_job_id)
        rows = (
            self.db.execute(
                statement.order_by(self.models.job.id).execution_options(
                    populate_existing=True
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            snapshot = job_snapshot(row)
            if snapshot.operation != OP_DELETE:
                raise WorkflowInvariantError("delete fence vocabulary is invalid")
        if rows:
            raise WorkflowConflict("package is fenced for deletion")

    def _require_not_delete_replacement(self, package_id: int) -> None:
        require_package_not_reserved_for_delete(
            self.db,
            self.models,
            package_id,
        )


def _normalize_owner(owner: str) -> str:
    if not isinstance(owner, str):
        raise ValueError("claim owner must be text")
    value = owner.strip()
    if not value or len(value) > 120:
        raise ValueError("claim owner must contain 1 to 120 characters")
    return value


def _optional_instruction(instruction: str | None) -> str | None:
    if instruction is None:
        return None
    return normalize_review_instruction(instruction)


__all__ = [
    "ActivationObservation",
    "BindingObservation",
    "PackageCoordination",
    "WorkflowModels",
    "WorkflowStore",
    "default_workflow_models",
    "require_package_not_reserved_for_delete",
]
