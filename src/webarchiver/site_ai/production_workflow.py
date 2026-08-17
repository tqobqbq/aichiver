"""Production-only composition pieces for the fresh Site-AI workflow."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from webarchiver.db.enums import LlmOperation, LlmState
from webarchiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction
from webarchiver.site_ai.workflow_state import (
    ClaimToken,
    JobSnapshot,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    REVIEWABLE_OPERATIONS,
    STATE_ACTIVATED,
    STATE_PUBLISHING,
    STATE_VALIDATING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    require_candidate_digest,
    require_job_snapshot,
)
from webarchiver.site_ai.workflow_store import ActivationObservation
from webarchiver.time import decode_project_second, encode_project_second


class ProductionWorkflowConfigurationError(RuntimeError):
    """The production workflow boundary is missing or internally inconsistent."""


class PostgresWorkflowStore:
    """Workflow fences and activation CAS on the lifecycle transaction.

    This deliberately is not a ``WorkflowStore`` and never opens an ORM
    Session. Validation fences, candidate hooks, and formal activation therefore
    share the exact same physical PostgreSQL transaction. ``control_execute``
    itself admits only the pre-endpoint and fully-settled transaction phases.
    """

    def __init__(self, transaction: BrokeredTransaction) -> None:
        if not isinstance(transaction, BrokeredTransaction):
            raise TypeError("workflow store requires the brokered transaction")
        self._transaction = transaction

    def assert_validation_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> JobSnapshot:
        digest = require_candidate_digest(expected_digest)
        observed = self._lock_coordination(token)
        job = observed.job
        if (
            job.state != STATE_VALIDATING
            or job.operation not in REVIEWABLE_OPERATIONS
            or job.candidate_digest != digest
            or job.claim_owner != token.owner
            or job.claim_epoch != token.epoch
            or observed.apex_pending_package_id != job.target_package_id
            or not observed.apex_waiting
            or observed.package_status not in {PACKAGE_ACTIVE, PACKAGE_UPDATING}
        ):
            raise WorkflowConflict("validation fence is stale")
        return job

    def assert_publication_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> ActivationObservation:
        digest = require_candidate_digest(expected_digest)
        observed = self._lock_coordination(token)
        job = observed.job
        if (
            job.state != STATE_PUBLISHING
            or job.operation not in REVIEWABLE_OPERATIONS
            or job.candidate_digest != digest
            or job.claim_owner != token.owner
            or job.claim_epoch != token.epoch
            or observed.apex_pending_package_id != job.target_package_id
            or not observed.apex_waiting
            or observed.package_status != PACKAGE_UPDATING
        ):
            raise WorkflowConflict("publication fence is stale")
        return ActivationObservation(
            job=job,
            apex_current_package_id=observed.apex_current_package_id,
            apex_pending_package_id=observed.apex_pending_package_id,
            apex_waiting=observed.apex_waiting,
            package_status=observed.package_status,
        )

    def _lock_coordination(
        self,
        token: ClaimToken,
    ) -> _LockedCoordination:
        preliminary = _one(
            self._transaction.control_execute(
                "SELECT apex_domain_id, target_package_id "
                "FROM ONLY public.llm_jobs WHERE id = %s",
                (token.job_id,),
            ),
            missing=WorkflowNotFound(f"Site-AI job {token.job_id} does not exist"),
        )
        apex_id = _apex_domain_id(preliminary[0], label="publication apex")
        package_id = _nonzero_id(preliminary[1], label="publication package")

        package_row = _one(
            self._transaction.control_execute(
                "SELECT is_active FROM ONLY public.site_ai_packages "
                "WHERE id = %s FOR UPDATE",
                (package_id,),
            ),
            missing=WorkflowInvariantError("publication package is missing"),
        )
        apex_row = _one(
            self._transaction.control_execute(
                "SELECT site_ai_package_id, pending_site_ai_package_id, "
                "site_ai_package_waiting "
                "FROM ONLY public.apex_domains WHERE id = %s FOR UPDATE",
                (apex_id,),
            ),
            missing=WorkflowInvariantError("publication apex is missing"),
        )
        job_row = _one(
            self._transaction.control_execute(
                "SELECT id, apex_domain_id, target_package_id, operation, state, "
                "review_instruction, candidate_digest, claim_owner, claim_epoch, "
                "claim_expires_at FROM ONLY public.llm_jobs "
                "WHERE id = %s FOR UPDATE",
                (token.job_id,),
            ),
            missing=WorkflowNotFound(f"Site-AI job {token.job_id} does not exist"),
        )
        job = _job_snapshot(job_row)
        current = _signed_id(apex_row[0], label="current package")
        pending = (
            None
            if apex_row[1] is None
            else _nonzero_id(apex_row[1], label="pending package")
        )
        waiting = apex_row[2] is True
        if package_row[0] is True:
            package_status = PACKAGE_ACTIVE
        elif package_row[0] is False:
            package_status = PACKAGE_UPDATING
        else:
            raise WorkflowInvariantError("publication package active flag is invalid")
        if job.apex_domain_id != apex_id or job.target_package_id != package_id:
            raise WorkflowConflict("workflow coordination target changed")
        return _LockedCoordination(
            job=job,
            apex_current_package_id=current,
            apex_pending_package_id=pending,
            apex_waiting=waiting,
            package_status=package_status,
        )

    def activate(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
        expected_current_package_id: int,
    ) -> JobSnapshot:
        observed = self.assert_publication_fence(
            token,
            expected_digest=expected_digest,
        )
        job = observed.job
        if job.apex_domain_id is None or job.target_package_id is None:
            raise WorkflowInvariantError("publication target is missing")
        expected_current = _signed_id(
            expected_current_package_id,
            label="expected current package",
        )
        if observed.apex_current_package_id != expected_current:
            raise WorkflowConflict("apex current binding changed")
        updated_at = encode_project_second(datetime.now(UTC))

        _changed_one(
            self._transaction.control_execute(
                "UPDATE ONLY public.site_ai_packages SET is_active = true, "
                "updated_at = %s "
                "WHERE id = %s AND is_active = false RETURNING id",
                (updated_at, job.target_package_id),
            ),
            message="publishing package fence changed",
        )
        _changed_one(
            self._transaction.control_execute(
                "UPDATE ONLY public.apex_domains SET site_ai_package_id = %s, "
                "pending_site_ai_package_id = NULL, "
                "site_ai_package_waiting = false, "
                "updated_at = %s "
                "WHERE id = %s "
                "AND site_ai_package_id = %s "
                "AND pending_site_ai_package_id = %s "
                "AND site_ai_package_waiting = true RETURNING id",
                (
                    job.target_package_id,
                    updated_at,
                    job.apex_domain_id,
                    expected_current,
                    job.target_package_id,
                ),
            ),
            message="publishing apex fence changed",
        )
        _changed_one(
            self._transaction.control_execute(
                "UPDATE ONLY public.llm_jobs SET state = %s, "
                "updated_at = %s "
                "WHERE id = %s AND state = %s "
                "AND candidate_digest = %s AND claim_owner = %s "
                "AND claim_epoch = %s AND apex_domain_id = %s "
                "AND target_package_id = %s AND operation = %s RETURNING id",
                (
                    STATE_ACTIVATED.code,
                    updated_at,
                    token.job_id,
                    STATE_PUBLISHING.code,
                    expected_digest,
                    token.owner,
                    token.epoch,
                    job.apex_domain_id,
                    job.target_package_id,
                    job.operation.code,
                ),
            ),
            message="publishing job fence changed",
        )
        return replace(job, state=STATE_ACTIVATED)


@dataclass(frozen=True, slots=True)
class _LockedCoordination:
    job: JobSnapshot
    apex_current_package_id: int
    apex_pending_package_id: int | None
    apex_waiting: bool
    package_status: str


def _one(result: PlatformResult, *, missing: BaseException) -> tuple[object, ...]:
    if len(result.rows) != 1:
        if not result.rows:
            raise missing
        raise WorkflowInvariantError("platform control query returned multiple rows")
    return result.rows[0]


def _changed_one(result: PlatformResult, *, message: str) -> None:
    if result.rowcount != 1 or len(result.rows) != 1:
        raise WorkflowConflict(message)


def _job_snapshot(row: tuple[object, ...]) -> JobSnapshot:
    if len(row) != 10:
        raise WorkflowInvariantError("publication job row shape is invalid")
    try:
        operation = LlmOperation.from_code(row[3])
        state = LlmState.from_code(row[4])
    except ValueError as exc:
        raise WorkflowInvariantError(
            "publication job operation/state code is invalid"
        ) from exc
    return require_job_snapshot(
        JobSnapshot(
            job_id=_signed_id(row[0], label="job id"),
            apex_domain_id=_apex_domain_id(row[1], label="job apex"),
            target_package_id=_nonzero_id(row[2], label="job package"),
            operation=operation,
            state=state,
            review_instruction=None if row[5] is None else str(row[5]),
            candidate_digest=None if row[6] is None else str(row[6]),
            claim_owner=None if row[7] is None else str(row[7]),
            claim_epoch=_nonnegative_id(row[8], label="claim epoch"),
            claim_expires_at=(
                None
                if row[9] is None
                else decode_project_second(
                    _nonnegative_id(row[9], label="claim expiry")
                )
            ),
        )
    )


def _signed_id(value: object, *, label: str) -> int:
    try:
        return validate_signed_int32(value, label=label)
    except ValueError as exc:
        raise WorkflowInvariantError(str(exc)) from exc


def _nonzero_id(value: object, *, label: str) -> int:
    try:
        return validate_nonzero_signed_int32(value, label=label)
    except ValueError as exc:
        raise WorkflowInvariantError(str(exc)) from exc


def _apex_domain_id(value: object, *, label: str) -> int:
    if type(value) is not int or not -(1 << 31) <= value <= (1 << 31) - 1:
        raise WorkflowInvariantError(f"{label} is invalid")
    return value


def _nonnegative_id(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WorkflowInvariantError(f"{label} is invalid")
    return value


__all__ = [
    "PostgresWorkflowStore",
    "ProductionWorkflowConfigurationError",
]
