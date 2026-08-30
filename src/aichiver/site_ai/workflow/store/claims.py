"""Claim acquisition, renewal, release, and compare-and-swap primitives."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable

from sqlalchemy import or_, update

from aichiver.integer_limits import SIGNED_INT32_MAX, validate_signed_int32
from aichiver.site_ai.workflow.state import (
    CLAIMABLE_JOB_STATES,
    ClaimLease,
    ClaimToken,
    JobSnapshot,
    STATE_PUBLISHING,
    WorkflowConflict,
    WorkflowInvariantError,
    require_job_state,
    require_review_epoch,
)


class _ClaimOperations:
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
        job = self.models.job
        result = self.db.execute(
            update(job)
            .where(
                job.id == job_id,
                job.state.in_(state_values),
                job.claim_epoch >= 0,
                job.claim_epoch < SIGNED_INT32_MAX,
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

    def resume_publishing_claim(
        self,
        job_id: int,
        *,
        now: datetime,
        expires_at: datetime,
    ) -> ClaimLease | None:
        """Renew an existing publishing token without changing its envelope."""

        if expires_at <= now:
            raise ValueError("claim expiry must be later than now")
        current = self.get_job(job_id)
        if current.state != STATE_PUBLISHING or current.claim_owner is None:
            return None
        token = ClaimToken(
            job_id=current.job_id,
            owner=current.claim_owner,
            epoch=current.claim_epoch,
        )
        renewed = self._cas_claimed(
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
            values={"claim_expires_at": expires_at},
            message="publishing claim changed before exact recovery",
        )
        return ClaimLease(
            token=token,
            previous_epoch=token.epoch - 1,
            job=renewed,
            resumed=True,
        )

    def renew_claim(self, token: ClaimToken, *, expires_at: datetime) -> JobSnapshot:
        if not isinstance(expires_at, datetime):
            raise ValueError("claim expiry must be a datetime")
        self.get_job(token.job_id)
        return self._cas_claimed(
            token,
            expected_states=None,
            values={"claim_expires_at": expires_at},
            message="job claim is stale",
        )

    def release_claim(self, token: ClaimToken) -> JobSnapshot:
        self.get_job(token.job_id)
        return self._cas_claimed(
            token,
            expected_states=None,
            values={"claim_owner": None, "claim_expires_at": None},
            message="job claim is stale",
        )

    def _cas_claimed(
        self,
        token: ClaimToken,
        *,
        expected_states: tuple[str, ...] | None,
        values: dict[str, object],
        message: str,
        expected_commit_oid: str | None | object = ...,
        expected_operation: str | object = ...,
        expected_target: int | None | object = ...,
        expected_apex: int | None | object = ...,
        expected_activation_current_package_id: int | None | object = ...,
        expected_activation_current_commit_oid: str | None | object = ...,
    ) -> JobSnapshot:
        job = self.models.job
        conditions = [
            job.id == token.job_id,
            job.claim_owner == token.owner,
            job.claim_epoch == token.epoch,
        ]
        if expected_states is not None:
            conditions.append(job.state.in_(expected_states))
        if expected_commit_oid is not ...:
            conditions.append(
                job.candidate_commit_oid.is_(None)
                if expected_commit_oid is None
                else job.candidate_commit_oid == expected_commit_oid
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
        if expected_activation_current_package_id is not ...:
            conditions.append(
                job.activation_expected_current_package_id.is_(None)
                if expected_activation_current_package_id is None
                else job.activation_expected_current_package_id
                == expected_activation_current_package_id
            )
        if expected_activation_current_commit_oid is not ...:
            conditions.append(
                job.activation_expected_current_commit_oid.is_(None)
                if expected_activation_current_commit_oid is None
                else job.activation_expected_current_commit_oid
                == expected_activation_current_commit_oid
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
        expected_commit_oid: str | None,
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
                job.candidate_commit_oid.is_(None)
                if expected_commit_oid is None
                else job.candidate_commit_oid == expected_commit_oid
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


def _normalize_owner(owner: str) -> str:
    if not isinstance(owner, str):
        raise ValueError("claim owner must be text")
    value = owner.strip()
    if not value or len(value) > 120:
        raise ValueError("claim owner must contain 1 to 120 characters")
    return value


def _job_id(value: object) -> int:
    try:
        return validate_signed_int32(value, label="job id")
    except ValueError as exc:
        raise WorkflowInvariantError(str(exc)) from exc


def _next_claim_epoch(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value < SIGNED_INT32_MAX
    ):
        raise WorkflowInvariantError("claim epoch is exhausted or invalid")
    return value + 1
