"""Authoring job states, exact review identity and claim epochs."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.db.enums import LlmOperation, LlmState, TERMINAL_LLM_STATES

OP_SELECT = LlmOperation.SELECT
OP_CREATE = LlmOperation.CREATE
OP_REUSE = LlmOperation.REUSE
OP_CHANGE = LlmOperation.CHANGE
OP_REPAIR = LlmOperation.REPAIR
REVIEWABLE_OPERATIONS = frozenset({OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR})
STATE_QUEUED = LlmState.QUEUED
STATE_GENERATING = LlmState.GENERATING
STATE_VALIDATING = LlmState.VALIDATING
STATE_AWAITING_REVIEW = LlmState.AWAITING_REVIEW
STATE_PUBLISHING = LlmState.PUBLISHING
STATE_SUCCEEDED = LlmState.SUCCEEDED
STATE_FAILED = LlmState.FAILED
STATE_CANCELLED = LlmState.CANCELLED
STATE_REJECTED = LlmState.REJECTED
STATE_DRAINING = LlmState.DRAINING
STATE_CANCELLING = LlmState.CANCELLING
STATE_WAITING_DEPENDENCY = LlmState.WAITING_DEPENDENCY
STATE_AWAITING_HUMAN = LlmState.AWAITING_HUMAN
TERMINAL_JOB_STATES = TERMINAL_LLM_STATES
UNFINISHED_JOB_STATES = frozenset(LlmState) - TERMINAL_JOB_STATES
CLAIMABLE_JOB_STATES = UNFINISHED_JOB_STATES - {STATE_CANCELLING, STATE_WAITING_DEPENDENCY, STATE_AWAITING_HUMAN}
WRITING_JOB_STATES = frozenset({STATE_GENERATING, STATE_VALIDATING, STATE_AWAITING_REVIEW, STATE_PUBLISHING, STATE_CANCELLING})
ACTION_MODIFY = "modify"
ACTION_REJECT = "reject"
ACTION_ACCEPT = "accept"
REVIEW_ACTIONS = frozenset({ACTION_MODIFY, ACTION_REJECT, ACTION_ACCEPT})


class WorkflowError(RuntimeError):
    """An authoring operation could not be completed."""


class WorkflowNotFound(WorkflowError):
    pass


class WorkflowConflict(WorkflowError):
    """A claim epoch, package binding or exact review identity changed."""


class PackageWriterBusy(WorkflowConflict):
    """Another unfinished job currently owns the target package."""


class WorkflowInvariantError(WorkflowError):
    pass


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    job_id: int
    apex_domain_id: int | None
    target_package_id: int | None
    operation: LlmOperation
    state: LlmState
    review_instruction: str | None
    candidate_commit_oid: str | None
    claim_epoch: int
    activation_expected_current_package_id: int | None = None
    activation_expected_current_commit_oid: str | None = None
    runtime_error: str | None = None
    resolution: str | None = None
    generation_scene: str = "initial_generation"
    review_scene: str | None = None
    review_rounds: int = 0
    manual_review_required: bool = False
    wait_for_apex_id: int | None = None
    apex_bindings: list[dict] | None = None
    conversation_id: int | None = None
    conversation_mode: str | None = None
    allow_answer: bool = False
    base_commit_oid: str | None = None
    llm_job_id: int | None = None
    validation_feedback: dict | None = None
    validation_failures: list | None = None

    @property
    def moves_apexes(self) -> bool:
        """Whether its bindings take an apex from another generated package."""
        return any(entry["from_package_id"] != 0 for entry in self.apex_bindings or ())


@dataclass(frozen=True, slots=True)
class ClaimToken:
    """One run of a job; every transition of that run checks its epoch."""

    job_id: int
    epoch: int


def job_snapshot(row: object) -> JobSnapshot:
    return JobSnapshot(
        job_id=row.id,
        **{name: getattr(row, name) for name in JobSnapshot.__dataclass_fields__ if name != "job_id"},
    )


def allowed_review_actions(
    operation: LlmOperation, state: LlmState, candidate_commit_oid: str | None,
) -> frozenset[str]:
    if (
        operation in REVIEWABLE_OPERATIONS
        and state == STATE_AWAITING_REVIEW
        and candidate_commit_oid is not None
    ):
        return REVIEW_ACTIONS
    return frozenset()


def normalize_review_instruction(instruction: str) -> str:
    value = instruction.strip()
    if not value:
        raise WorkflowInvariantError("review instruction is required")
    return value
