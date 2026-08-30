"""Workflow target selection, review, activation, and cleanup transitions."""

from __future__ import annotations

from sqlalchemy import select

from aichiver.site_ai.console.contracts import MAX_REVIEW_INSTRUCTION_BYTES
from aichiver.site_ai.runtime.protocol.activation import REVIEWABLE_OPERATIONS
from aichiver.site_ai.workflow.state import (
    ClaimToken,
    EXISTING_CHANGE_OPERATIONS,
    JobSnapshot,
    OP_CHANGE,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    STATE_ABORTING,
    STATE_ACTIVATED,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    STATE_CANCELING,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_REJECTING,
    STATE_VALIDATING,
    WorkflowConflict,
    WorkflowInvariantError,
    job_snapshot,
    normalize_review_instruction,
    require_commit_oid,
    require_package_id,
    require_review_epoch,
)

from .claims import _next_claim_epoch
from .models import _package_current_commit_oid


class _TransitionOperations:
    def begin_apex_workflow(
        self,
        apex_domain_id: int,
        *,
        instruction: str | None = None,
    ) -> JobSnapshot:
        """Fence one apex while its LLM decides none/create/reuse/change."""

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
            candidate_commit_oid=None,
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
        package = self._lock_package(package_id)
        apex = self._lock_apex(apex_domain_id)
        self._require_apex_available(apex)
        if int(apex.site_ai_package_id) != package_id:
            raise WorkflowInvariantError(
                "repair target is not the apex current package"
            )
        if package.is_active not in {True, False}:
            raise WorkflowInvariantError("repair target has an unknown status")
        if _package_current_commit_oid(package) is None:
            raise WorkflowInvariantError("repair target has no current commit")
        self._require_no_apex_job(apex_domain_id)
        self._require_no_package_writer(package_id)
        self._require_not_delete_fenced(package_id)
        self._require_not_delete_replacement(package_id)

        package.is_active = False
        apex.pending_site_ai_package_id = package_id
        apex.site_ai_package_waiting = True
        row = self.models.job(
            apex_domain_id=int(apex.id),
            target_package_id=package_id,
            operation=OP_REPAIR,
            state=STATE_GENERATING,
            review_instruction=_optional_instruction(instruction),
            candidate_commit_oid=None,
            claim_owner=None,
            claim_epoch=0,
            claim_expires_at=None,
        )
        self.db.add(row)
        self.db.flush()
        return job_snapshot(row)

    def create_target(self, token: ClaimToken) -> JobSnapshot:
        """Allocate a never-reused package row after the LLM chooses create."""

        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("create workflow has no apex")
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_GENERATING)
        self._require_unselected(row)
        self._require_pending_open(apex)
        # The workflow may have started just before a package-wide delete
        # fence committed. Recheck before exposing a pending target.
        self._require_not_delete_fenced(int(apex.site_ai_package_id))

        package = self.models.package(is_active=False)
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
        if package.is_active is not True:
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
        package = self._lock_package(preliminary.target_package_id)
        row = self._lock_job(token.job_id)
        if (
            int(row.id) != token.job_id
            or row.claim_owner != token.owner
            or int(row.claim_epoch) != token.epoch
            or row.state not in {STATE_GENERATING, STATE_VALIDATING}
        ):
            raise WorkflowConflict("job claim or state is stale")
        if row.operation == OP_SELECT:
            raise WorkflowInvariantError("workflow target is not frozen")
        if package.is_active not in {True, False}:
            raise WorkflowInvariantError("package has an unknown status")
        package.is_active = False
        self.db.flush()
        return job_snapshot(row)

    def mark_validating(
        self,
        token: ClaimToken,
        commit_oid: str,
    ) -> JobSnapshot:
        commit_oid = require_commit_oid(commit_oid, label="candidate commit OID")
        current = self.get_job(token.job_id)
        if current.target_package_id is None or current.operation == OP_SELECT:
            raise WorkflowInvariantError("validation requires a frozen target")
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING,),
            expected_commit_oid=current.candidate_commit_oid,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            expected_activation_current_package_id=(
                current.activation_expected_current_package_id
            ),
            expected_activation_current_commit_oid=(
                current.activation_expected_current_commit_oid
            ),
            values={
                "state": STATE_VALIDATING,
                "candidate_commit_oid": commit_oid,
            },
            message="job cannot enter validation",
        )

    def replace_validating_candidate(
        self,
        token: ClaimToken,
        *,
        expected_commit_oid: str,
        replacement_commit_oid: str,
    ) -> JobSnapshot:
        """Atomically advance one validated revision without dropping its fence."""

        expected = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        replacement = require_commit_oid(
            replacement_commit_oid,
            label="replacement candidate commit OID",
        )
        current = self.get_job(token.job_id)
        return self._cas_claimed(
            token,
            expected_states=(STATE_VALIDATING,),
            expected_commit_oid=expected,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_VALIDATING,
                "candidate_commit_oid": replacement,
            },
            message="validation revision is stale",
        )

    def mark_awaiting_review(
        self,
        token: ClaimToken,
        commit_oid: str,
    ) -> JobSnapshot:
        commit_oid = require_commit_oid(commit_oid, label="candidate commit OID")
        current = self.get_job(token.job_id)
        return self._cas_claimed(
            token,
            expected_states=(STATE_VALIDATING,),
            expected_commit_oid=commit_oid,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            values={
                "state": STATE_AWAITING_REVIEW,
                "candidate_commit_oid": commit_oid,
                "claim_owner": None,
                "claim_expires_at": None,
            },
            message="validated candidate is stale",
        )

    def resume_review_validation(
        self,
        token: ClaimToken,
        *,
        expected_commit_oid: str,
    ) -> JobSnapshot:
        """Revalidate a sealed review after the process-local proof was lost."""

        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("review validation target is missing")
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_AWAITING_REVIEW)
        locked = job_snapshot(row)
        if (
            locked.apex_domain_id != preliminary.apex_domain_id
            or locked.target_package_id != preliminary.target_package_id
            or locked.operation != preliminary.operation
            or locked.candidate_commit_oid != commit_oid
        ):
            raise WorkflowConflict("review candidate changed before revalidation")
        self._require_pending_target(apex, preliminary.target_package_id)
        if package.is_active not in {True, False}:
            raise WorkflowConflict("review package has an unknown status")
        row.state = STATE_VALIDATING
        self.db.flush()
        return job_snapshot(row)

    def request_publication_revision(self, token: ClaimToken) -> JobSnapshot:
        """Return a deterministically broken publishing candidate to generation."""

        current = self.get_job(token.job_id)
        if current.target_package_id is None:
            raise WorkflowInvariantError("publishing workflow target is missing")
        package = self._lock_package(current.target_package_id)
        if package.is_active is not False:
            raise WorkflowConflict("publishing package is not fenced")
        return self._cas_claimed(
            token,
            expected_states=(STATE_PUBLISHING,),
            expected_commit_oid=current.candidate_commit_oid,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            expected_activation_current_package_id=(
                current.activation_expected_current_package_id
            ),
            expected_activation_current_commit_oid=(
                current.activation_expected_current_commit_oid
            ),
            values={
                "state": STATE_GENERATING,
                "claim_owner": None,
                "claim_expires_at": None,
                "activation_expected_current_package_id": None,
                "activation_expected_current_commit_oid": None,
            },
            message="publication revision request is stale",
        )

    def request_no_target_cancel(self, token: ClaimToken) -> JobSnapshot:
        current = self.get_job(token.job_id)
        if current.operation != OP_SELECT or current.target_package_id is not None:
            raise WorkflowInvariantError("job has already frozen a package target")
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING,),
            expected_commit_oid=None,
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
        return self._cas_claimed(
            token,
            expected_states=(STATE_GENERATING, STATE_VALIDATING),
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            expected_apex=current.apex_domain_id,
            expected_commit_oid=current.candidate_commit_oid,
            values={
                "state": STATE_ABORTING,
                "candidate_commit_oid": None,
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
        job = self.models.job
        commit_condition = (
            job.candidate_commit_oid.is_(None)
            if current.candidate_commit_oid is None
            else job.candidate_commit_oid == current.candidate_commit_oid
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
                commit_condition,
                target_condition,
            ],
            values={
                "state": next_state,
                "candidate_commit_oid": None,
                "claim_owner": None,
                "claim_epoch": _next_claim_epoch(current.claim_epoch),
                "claim_expires_at": None,
            },
            message="job changed before cancellation",
        )

    def request_review_modify(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
        instruction: str,
        max_instruction_bytes: int,
    ) -> JobSnapshot:
        if not 0 < max_instruction_bytes <= MAX_REVIEW_INSTRUCTION_BYTES:
            raise ValueError("invalid review instruction byte limit")
        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        epoch = require_review_epoch(expected_review_epoch)
        instruction = normalize_review_instruction(
            instruction,
            max_bytes=max_instruction_bytes,
        )
        current = self.get_job(job_id)
        if current.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not reviewable")
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_commit_oid=commit_oid,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={
                "state": STATE_GENERATING,
                "review_instruction": instruction,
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
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_ACTIVATION_FAILED,
            expected_commit_oid=None,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={"state": STATE_GENERATING, "review_instruction": instruction},
            message="activation failure was already taken over",
        )

    def request_review_reject(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
        epoch = require_review_epoch(expected_review_epoch)
        current = self.get_job(job_id)
        if current.operation not in REVIEWABLE_OPERATIONS:
            raise WorkflowInvariantError("job is not reviewable")
        return self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_commit_oid=commit_oid,
            expected_claim_epoch=epoch,
            expected_operation=current.operation,
            expected_target=current.target_package_id,
            values={
                "state": STATE_REJECTING,
                "candidate_commit_oid": commit_oid,
            },
            message="review candidate changed or was already decided",
        )

    def request_review_accept(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        commit_oid = require_commit_oid(
            expected_commit_oid,
            label="expected candidate commit OID",
        )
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
        packages = {
            package_id: self._lock_package(package_id)
            for package_id in sorted(
                {current_package_id, preliminary.target_package_id}
            )
        }
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(job_id)
        locked = job_snapshot(row)
        if (
            locked.state != STATE_AWAITING_REVIEW
            or locked.claim_owner is not None
            or locked.claim_epoch != epoch
            or locked.candidate_commit_oid != commit_oid
            or locked.operation != preliminary.operation
            or locked.target_package_id != preliminary.target_package_id
            or locked.apex_domain_id != preliminary.apex_domain_id
        ):
            raise WorkflowConflict("review candidate changed before acceptance")
        if int(apex.site_ai_package_id) != current_package_id:
            raise WorkflowConflict("apex current package changed before review")
        self._require_pending_target(apex, preliminary.target_package_id)
        package = packages[preliminary.target_package_id]
        _package_current_commit_oid(packages[current_package_id])
        current_commit_oid = _package_current_commit_oid(package)
        if preliminary.operation == OP_CREATE:
            if current_package_id == preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "created review target must differ from its source"
                )
            if packages[current_package_id].is_active is not True:
                raise WorkflowConflict("create review source is not active")
            if package.is_active is not False:
                raise WorkflowConflict("created review target is not updating")
            if current_commit_oid is not None:
                raise WorkflowInvariantError(
                    "created review target already has a current commit"
                )
        elif preliminary.operation == OP_REUSE:
            if current_package_id == preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "reused review target must differ from its source"
                )
            if package.is_active not in {True, False}:
                raise WorkflowInvariantError(
                    "reused review target has an unknown status"
                )
            if packages[current_package_id].is_active is not True:
                raise WorkflowConflict("cross-package review source is not active")
            self._require_no_package_writer(
                preliminary.target_package_id,
                excluding_job_id=job_id,
            )
        elif preliminary.operation in {OP_CHANGE, OP_REPAIR}:
            if current_package_id != preliminary.target_package_id:
                raise WorkflowInvariantError(
                    "in-place review target differs from its source"
                )
            if package.is_active not in {True, False}:
                raise WorkflowInvariantError("package has an unknown status")
        else:
            raise WorkflowInvariantError("review operation shape is invalid")
        if preliminary.operation != OP_CREATE and current_commit_oid is None:
            raise WorkflowInvariantError(
                "existing review target has no current commit"
            )
        result = self._cas_unclaimed_job(
            job_id,
            expected_state=STATE_AWAITING_REVIEW,
            expected_commit_oid=commit_oid,
            expected_claim_epoch=epoch,
            expected_operation=preliminary.operation,
            expected_target=preliminary.target_package_id,
            values={
                "state": STATE_PUBLISHING,
                "activation_expected_current_package_id": current_package_id,
                "activation_expected_current_commit_oid": current_commit_oid,
            },
            message="review candidate changed or was already decided",
        )
        package.is_active = False
        self.db.flush()
        return result

    def settle_rejection(self, token: ClaimToken) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_REJECTING)

    def settle_cancel(self, token: ClaimToken) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_CANCELING)

    def settle_abort(self, token: ClaimToken) -> JobSnapshot:
        return self._settle_without_activation(token, expected_state=STATE_ABORTING)

    def settle_activation(
        self,
        token: ClaimToken,
        *,
        target_commit_oid: str,
        expected_current_package_id: int,
        expected_current_commit_oid: str | None,
    ) -> JobSnapshot:
        """Atomically cut the DB-authoritative package revision and binding."""

        target_commit_oid = require_commit_oid(
            target_commit_oid,
            label="target candidate commit OID",
        )
        expected_current_package_id = require_package_id(
            expected_current_package_id,
            allow_default=True,
        )
        if expected_current_commit_oid is not None:
            expected_current_commit_oid = require_commit_oid(
                expected_current_commit_oid,
                label="expected package commit OID",
            )
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None or preliminary.target_package_id is None:
            raise WorkflowInvariantError("publishing job has no apex or target")
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_PUBLISHING)
        locked = job_snapshot(row)
        if (
            locked.operation != preliminary.operation
            or locked.target_package_id != preliminary.target_package_id
            or locked.apex_domain_id != preliminary.apex_domain_id
            or locked.candidate_commit_oid != target_commit_oid
            or locked.activation_expected_current_package_id
            != expected_current_package_id
            or locked.activation_expected_current_commit_oid
            != expected_current_commit_oid
        ):
            raise WorkflowConflict("publishing identity changed")
        self._require_pending_target(apex, preliminary.target_package_id)
        if int(apex.site_ai_package_id) != expected_current_package_id:
            raise WorkflowConflict("apex current binding changed")
        if package.is_active is not False:
            raise WorkflowConflict("publishing package is not fenced")
        if _package_current_commit_oid(package) != expected_current_commit_oid:
            raise WorkflowConflict("package current commit changed")

        package.current_commit_oid = target_commit_oid
        package.is_active = True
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
        package = self._lock_package(preliminary.target_package_id)
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=STATE_ACTIVATED)
        if package.is_active is not True:
            raise WorkflowConflict("activated package is not active")
        if (
            _package_current_commit_oid(package)
            != preliminary.candidate_commit_oid
        ):
            raise WorkflowConflict("activated package commit changed")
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

    def _settle_without_activation(
        self,
        token: ClaimToken,
        *,
        expected_state: str,
    ) -> JobSnapshot:
        preliminary = self.get_job(token.job_id)
        if preliminary.apex_domain_id is None:
            raise WorkflowInvariantError("workflow settlement has no apex")
        package = (
            self._lock_package(preliminary.target_package_id)
            if preliminary.target_package_id is not None
            else None
        )
        apex = self._lock_apex(preliminary.apex_domain_id)
        row = self._lock_job(token.job_id)
        self._require_claimed_row(row, token, state=expected_state)
        snapshot = job_snapshot(row)
        package_current_commit_oid = (
            _package_current_commit_oid(package) if package is not None else None
        )
        if package is not None:
            if package.is_active not in {True, False}:
                raise WorkflowInvariantError("package has an unknown status")
        if bool(apex.site_ai_package_waiting) is not True:
            raise WorkflowConflict("apex waiting fence was already changed")
        if apex.pending_site_ai_package_id != preliminary.target_package_id:
            raise WorkflowConflict("apex pending target changed")

        operation = row.operation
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
            if package_current_commit_oid is None:
                raise WorkflowInvariantError("existing package has no current commit")
            package.is_active = True
        elif operation == OP_REPAIR:
            if package is None:
                raise WorkflowInvariantError("repair package is missing")
            if package_current_commit_oid is None:
                raise WorkflowInvariantError("repair package has no current commit")
            package.is_active = False
        else:
            raise WorkflowInvariantError(f"cannot settle operation {operation!r}")

        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = False
        self.db.delete(row)
        self.db.flush()
        if operation == OP_CREATE:
            # Release both RESTRICT references before hard-deleting the package.
            self.db.delete(package)
            self.db.flush()
        return snapshot

def _optional_instruction(instruction: str | None) -> str | None:
    if instruction is None:
        return None
    return normalize_review_instruction(instruction)
