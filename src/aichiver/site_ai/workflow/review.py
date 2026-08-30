"""Human review commands over the narrow workflow-store CAS surface."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.site_ai.console.contracts import MAX_REVIEW_INSTRUCTION_BYTES
from aichiver.site_ai.workflow.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    JobSnapshot,
    WorkflowConflict,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore


@dataclass(frozen=True, slots=True)
class ReviewResult:
    action: str
    before: JobSnapshot
    after: JobSnapshot


class ReviewWorkflow:
    """No filesystem or Git side effects occur until the review CAS wins."""

    def __init__(
        self,
        store: WorkflowStore,
        *,
        max_instruction_bytes: int = MAX_REVIEW_INSTRUCTION_BYTES,
    ) -> None:
        if not 0 < max_instruction_bytes <= MAX_REVIEW_INSTRUCTION_BYTES:
            raise ValueError(
                "max_instruction_bytes exceeds the persisted instruction limit"
            )
        self.store = store
        self.max_instruction_bytes = max_instruction_bytes

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_commit_oid: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult:
        before = self.store.get_job(job_id)
        if before.state == STATE_ACTIVATION_FAILED:
            if expected_commit_oid is not None:
                raise WorkflowConflict(
                    "activation_failed modification has no candidate commit"
                )
            after = self.store.request_activation_failed_modify(
                job_id,
                expected_review_epoch=expected_review_epoch,
                instruction=instruction,
                max_instruction_bytes=self.max_instruction_bytes,
            )
        elif before.state == STATE_AWAITING_REVIEW:
            if expected_commit_oid is None:
                raise WorkflowConflict(
                    "review modification requires the candidate commit"
                )
            after = self.store.request_review_modify(
                job_id,
                expected_commit_oid=expected_commit_oid,
                expected_review_epoch=expected_review_epoch,
                instruction=instruction,
                max_instruction_bytes=self.max_instruction_bytes,
            )
        else:
            raise WorkflowConflict("job is not open for modification")
        return ReviewResult(action=ACTION_MODIFY, before=before, after=after)

    def reject(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        before = self.store.get_job(job_id)
        if before.state != STATE_AWAITING_REVIEW:
            raise WorkflowConflict("job is not open for rejection")
        after = self.store.request_review_reject(
            job_id,
            expected_commit_oid=expected_commit_oid,
            expected_review_epoch=expected_review_epoch,
        )
        return ReviewResult(action=ACTION_REJECT, before=before, after=after)

    def accept(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        before = self.store.get_job(job_id)
        if before.state != STATE_AWAITING_REVIEW:
            raise WorkflowConflict("job is not open for acceptance")
        after = self.store.request_review_accept(
            job_id,
            expected_commit_oid=expected_commit_oid,
            expected_review_epoch=expected_review_epoch,
        )
        return ReviewResult(action=ACTION_ACCEPT, before=before, after=after)


__all__ = ["ReviewResult", "ReviewWorkflow"]
