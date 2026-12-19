"""Authoring job states, candidate identity and claim epochs."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.db.enums import LlmOperation, LlmState, STOPPED_LLM_STATES, TERMINAL_LLM_STATES

OP_SELECT = LlmOperation.SELECT
OP_CREATE = LlmOperation.CREATE
OP_REUSE = LlmOperation.REUSE
OP_CHANGE = LlmOperation.CHANGE
OP_REPAIR = LlmOperation.REPAIR
STATE_QUEUED = LlmState.QUEUED
STATE_GENERATING = LlmState.GENERATING
STATE_VALIDATING = LlmState.VALIDATING
STATE_PUBLISHING = LlmState.PUBLISHING
STATE_SUCCEEDED = LlmState.SUCCEEDED
STATE_FAILED = LlmState.FAILED
STATE_CANCELLED = LlmState.CANCELLED
STATE_DRAINING = LlmState.DRAINING
STATE_CANCELLING = LlmState.CANCELLING
STATE_WAITING_DEPENDENCY = LlmState.WAITING_DEPENDENCY
TERMINAL_JOB_STATES = TERMINAL_LLM_STATES
STOPPED_JOB_STATES = STOPPED_LLM_STATES
ACTIVE_JOB_STATES = frozenset(LlmState) - STOPPED_JOB_STATES
CLAIMABLE_JOB_STATES = ACTIVE_JOB_STATES - {STATE_CANCELLING, STATE_WAITING_DEPENDENCY}
WRITING_JOB_STATES = frozenset({STATE_GENERATING, STATE_VALIDATING, STATE_PUBLISHING, STATE_CANCELLING})


class WorkflowError(RuntimeError):
    """An authoring operation could not be completed."""


class WorkflowNotFound(WorkflowError):
    pass


class WorkflowConflict(WorkflowError):
    """A claim epoch, package binding or candidate identity changed."""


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
    instruction: str | None
    candidate_commit_oid: str | None
    claim_epoch: int
    activation_expected_current_package_id: int | None = None
    activation_expected_current_commit_oid: str | None = None
    runtime_error: str | None = None
    resolution: str | None = None
    generation_scene: str = "initial_generation"
    wait_for_apex_id: int | None = None
    apex_bindings: list[dict] | None = None
    conversation_id: int | None = None
    allow_answer: bool = False
    base_commit_oid: str | None = None
    llm_job_id: int | None = None
    validation_feedback: dict | None = None
    validation_failures: list | None = None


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


def normalize_instruction(instruction: str) -> str:
    value = instruction.strip()
    if not value:
        raise WorkflowInvariantError("instruction is required")
    return value
