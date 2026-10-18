"""Transaction-bound authoring jobs and package governance facts.

Methods flush without committing. The caller owns each short transaction;
package lifecycle activation uses this repository in the lifecycle Session.
"""

from __future__ import annotations

import json
from typing import Any, Iterable
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.db.enums import ApexDomainStatus
from aichiver.authoring.state import (
    CLAIMABLE_JOB_STATES,
    TERMINAL_JOB_STATES,
    UNFINISHED_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    OP_SELECT,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
    OP_CHANGE,
    STATE_QUEUED,
    STATE_GENERATING,
    STATE_VALIDATING,
    STATE_AWAITING_REVIEW,
    STATE_PUBLISHING,
    STATE_SUCCEEDED,
    STATE_FAILED,
    STATE_CANCELLED,
    STATE_REJECTED,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    normalize_review_instruction,
)


class AuthoringJobRepository:
    """The only writer of authoring/apex/package coordination state."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_job(self, job_id: int) -> JobSnapshot:
        return job_snapshot(self._get(LlmJob, job_id, "job"))

    def lock_job(self, job_id: int) -> JobSnapshot:
        return job_snapshot(self._get(LlmJob, job_id, "job", lock=True))

    def list_jobs(
        self, *, states: Iterable[str] | None = None
    ) -> tuple[JobSnapshot, ...]:
        query = select(LlmJob).order_by(LlmJob.id)
        if states is not None:
            query = query.where(LlmJob.state.in_(tuple(states)))
        return tuple(job_snapshot(row) for row in self.db.scalars(query))

    def cancelled_pending_jobs(self) -> tuple[JobSnapshot, ...]:
        job, apex = LlmJob, ApexDomain
        rows = self.db.scalars(
            select(job)
            .join(apex, apex.id == job.apex_domain_id)
            .where(
                job.state == STATE_CANCELLED,
                apex.site_ai_package_waiting.is_(True),
                apex.pending_site_ai_package_id.is_not_distinct_from(
                    job.target_package_id
                ),
            )
            .order_by(job.id)
        )
        return tuple(
            job_snapshot(row)
            for row in rows
            if not self._unfinished(
                (job.apex_domain_id == row.apex_domain_id) & (job.id != row.id)
            )
        )

    def begin_apex_workflow(
        self, apex_domain_id: int, *, instruction: str | None = None
    ) -> JobSnapshot:
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        self._require_apex_available(apex)
        return self._create_job(apex, operation=OP_SELECT, instruction=instruction)

    def maybe_create_automatic(self, apex: ApexDomain) -> JobSnapshot | None:
        """Called with the apex row locked, inside its outcome-counter transaction."""
        from aichiver.authoring.policy import AuthoringPolicyRepository

        if apex.site_ai_package_waiting or apex.pending_site_ai_package_id is not None:
            return None
        if self._unfinished(LlmJob.apex_domain_id == apex.id):
            return None
        policy = AuthoringPolicyRepository().read(self.db)
        if not policy.should_author(
            successes=apex.success_count,
            failures=apex.failure_count,
            automatic_authoring_count=apex.automatic_authoring_count,
        ):
            return None
        job = self._create_job(apex, operation=OP_SELECT, instruction=None)
        apex.automatic_authoring_count += 1
        self.db.flush()
        return job

    def begin_repair(
        self, apex_domain_id: int, package_id: int, *, instruction: str | None = None
    ) -> JobSnapshot:
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        self._require_apex_available(apex)
        if apex.site_ai_package_id != package_id or not package.current_commit_oid:
            raise WorkflowConflict("repair requires the apex current package source")
        if self._unfinished(LlmJob.target_package_id == package_id):
            raise WorkflowConflict("package already has an unfinished writer")
        # Queuing a repair does not stop its Cell. The service drains it before
        # marking it inactive and beginning the first authoring turn.
        return self._create_job(
            apex, operation=OP_REPAIR, target=package_id, instruction=instruction,
            scene="manual_repair",
        )

    def runtime_failure(
        self, package_id: int, revision: str, *, apex_domain_id: int | None,
        context: dict[str, object],
    ) -> JobSnapshot | None:
        """Pause the failed release and enqueue one diagnosis in a short transaction."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        if package_id != 0 and package.current_commit_oid != revision:
            return None
        query = select(ApexDomain).where(ApexDomain.site_ai_package_id == package_id)
        if apex_domain_id is not None:
            query = query.where(ApexDomain.id == apex_domain_id)
        elif package_id == 0:
            return None  # A deployment-wide call without a site is not a site task.
        apex = self.db.scalar(query.order_by(ApexDomain.id).limit(1).with_for_update())
        if apex is None:
            return None
        if package_id == 0:
            # Deployment code is shared and immutable; isolate only this apex.
            if apex.status == ApexDomainStatus.ACTIVE:
                apex.status = ApexDomainStatus.PAUSED
        else:
            package.runtime_paused = True
            package.is_active = False
        predicates = [LlmJob.apex_domain_id == apex.id]
        if package_id != 0:
            predicates.append(LlmJob.target_package_id == package_id)
        job = self.db.scalar(select(LlmJob).where(
            or_(*predicates), LlmJob.state.in_(UNFINISHED_JOB_STATES),
        ).with_for_update())
        if job is None:
            target = package
            if package_id == 0:
                target = SiteAiPackage(is_active=False)
                self.db.add(target)
                self.db.flush()
            created = self._create_job(
                apex, operation=OP_CREATE if package_id == 0 else OP_REPAIR,
                target=target.id, instruction=None,
                scene="runtime_diagnosis",
            )
            job = self._get(LlmJob, created.job_id, "job", lock=True)
        if job.runtime_error is None:
            job.runtime_error = json.dumps(
                {**context, "package_id": package_id, "revision": revision, "apex_domain_id": apex.id},
                ensure_ascii=False, allow_nan=False,
            )
            job.generation_scene = "runtime_diagnosis"
        self.db.flush()
        return job_snapshot(job)

    def resume_current(self, token: ClaimToken, reason: str) -> JobSnapshot:
        """Apply an explicit LLM no-code-change decision to the failed current release."""
        current = self.get_job(token.job_id)
        if current.runtime_error is None or current.candidate_commit_oid is not None:
            raise WorkflowConflict("resume requires an unsubmitted runtime-error diagnosis")
        error = json.loads(current.runtime_error)
        original = self._get(SiteAiPackage, error["package_id"], "package", lock=True)
        package = self._get(SiteAiPackage, current.target_package_id, "package", lock=True)
        apex = self._get(ApexDomain, current.apex_domain_id, "apex", lock=True)
        job = self._claimed(token, states=(STATE_GENERATING,))
        if apex.site_ai_package_id != original.id or (
            original.id != 0 and original.current_commit_oid != error["revision"]
        ):
            raise WorkflowConflict("failed release changed before the resume decision")
        original.runtime_paused = False
        original.is_active = original.id == 0 or original.current_commit_oid is not None
        job.resolution = normalize_review_instruction(reason)
        self._finish(job, apex, package, STATE_SUCCEEDED)
        self.db.flush()
        return job_snapshot(job)

    def _create_job(
        self,
        apex: ApexDomain,
        *,
        operation: str,
        instruction: str | None,
        target: int | None = None,
        scene: str = "initial_generation",
    ) -> JobSnapshot:
        apex.site_ai_package_waiting = True
        apex.pending_site_ai_package_id = target
        row = LlmJob(
            apex_domain_id=apex.id,
            target_package_id=target,
            operation=operation,
            state=STATE_QUEUED,
            review_instruction=(
                None
                if instruction is None
                else normalize_review_instruction(instruction)
            ),
            candidate_commit_oid=None,
            claim_epoch=0,
            generation_scene=scene,
            review_rounds=0,
            manual_review_required=False,
        )
        self.db.add(row)
        self.db.flush()
        return job_snapshot(row)

    def take_claim(self, job_id: int) -> tuple[ClaimToken, JobSnapshot]:
        """Start one run of a claimable job under a new epoch."""
        epoch = self.db.scalar(
            update(LlmJob)
            .where(LlmJob.id == job_id, LlmJob.state.in_(CLAIMABLE_JOB_STATES))
            .values(claim_epoch=LlmJob.claim_epoch + 1)
            .returning(LlmJob.claim_epoch)
        )
        if epoch is None:
            raise WorkflowConflict("job claim is not available")
        return ClaimToken(job_id, epoch), self.get_job(job_id)

    def transition(
        self,
        token: ClaimToken,
        *,
        values: dict[str, object],
        states: Iterable[str] | None = None,
    ) -> JobSnapshot:
        model = LlmJob
        conditions = [model.id == token.job_id, model.claim_epoch == token.epoch]
        if states is not None:
            conditions.append(model.state.in_(tuple(states)))
        result = self.db.execute(
            update(model)
            .where(*conditions)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise WorkflowConflict("authoring job claim or state changed")
        self.db.flush()
        return self.get_job(token.job_id)

    def start_generation(self, token: ClaimToken) -> JobSnapshot:
        return self.transition(
            token,
            states=(STATE_QUEUED, STATE_GENERATING, STATE_VALIDATING),
            values={"state": STATE_GENERATING},
        )

    def create_target(self, token: ClaimToken) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("target is already selected")
        apex = self._get(ApexDomain, job.apex_domain_id, "apex", lock=True)
        package = SiteAiPackage(is_active=False)
        self.db.add(package)
        self.db.flush()
        job.operation = OP_CREATE
        job.target_package_id = package.id
        apex.pending_site_ai_package_id = package.id
        self.db.flush()
        return job_snapshot(job)

    def select_existing_target(self, token: ClaimToken, package_id: int) -> JobSnapshot:
        """The service has already drained this target before this transaction."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current = self.get_job(token.job_id)
        apex = self._get(ApexDomain, current.apex_domain_id, "apex", lock=True)
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT or apex.pending_site_ai_package_id is not None:
            raise WorkflowConflict("target is already selected")
        if not package.is_active or not package.current_commit_oid:
            raise WorkflowConflict("only an active package can be selected")
        if self._unfinished(LlmJob.target_package_id == package_id):
            raise WorkflowConflict("package already has an unfinished writer")
        job.target_package_id = package_id
        job.operation = OP_CHANGE if apex.site_ai_package_id == package_id else OP_REUSE
        apex.pending_site_ai_package_id = package_id
        package.is_active = False
        self.db.flush()
        return job_snapshot(job)

    def begin_update(self, token: ClaimToken) -> JobSnapshot:
        current = self.get_job(token.job_id)
        package = self._get(
            SiteAiPackage, current.target_package_id, "package", lock=True
        )
        job = self._claimed(
            token,
            states=(STATE_QUEUED, STATE_GENERATING, STATE_VALIDATING, STATE_PUBLISHING),
        )
        package.is_active = False
        self.db.flush()
        return job_snapshot(job)

    def mark_validating(self, token: ClaimToken, commit_oid: str) -> JobSnapshot:
        return self.transition(
            token,
            states=(STATE_GENERATING,),
            values={
                "state": STATE_VALIDATING,
                "candidate_commit_oid": commit_oid,
            },
        )

    def mark_awaiting_review(self, token: ClaimToken, commit_oid: str) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_VALIDATING,))
        if job.candidate_commit_oid != commit_oid:
            raise WorkflowConflict("validated candidate changed")
        job.state = STATE_AWAITING_REVIEW
        self.db.flush()
        return job_snapshot(job)

    def review(
        self,
        job_id: int,
        *,
        action: str,
        expected_commit_oid: str,
        expected_review_epoch: int,
        instruction: str | None = None,
        automated: bool = False,
    ) -> JobSnapshot:
        preliminary = self.get_job(job_id)
        package = self._get(
            SiteAiPackage, preliminary.target_package_id, "package", lock=True
        )
        apex = self._get(ApexDomain, preliminary.apex_domain_id, "apex", lock=True)
        job = self._get(LlmJob, job_id, "job", lock=True)
        if (
            job.state != STATE_AWAITING_REVIEW
            or job.candidate_commit_oid != expected_commit_oid
            or job.claim_epoch != expected_review_epoch
        ):
            raise WorkflowConflict("review identity is stale")
        self._require_pending(apex, job.target_package_id)
        if action == "modify":
            job.review_instruction = normalize_review_instruction(instruction)
            job.state = STATE_GENERATING
            job.generation_scene = "review_revision"
            job.manual_review_required = False
            if automated:
                job.review_scene = job.review_scene or preliminary.generation_scene
                job.review_rounds += 1
            else:
                job.review_scene = None
                job.review_rounds = 0
        elif action == "accept":
            if package.is_active:
                raise WorkflowConflict("review target is not inactive")
            job.state = STATE_PUBLISHING
            job.manual_review_required = False
            job.activation_expected_current_package_id = apex.site_ai_package_id
            job.activation_expected_current_commit_oid = package.current_commit_oid
        elif action == "reject":
            self._finish(job, apex, package, STATE_REJECTED)
        else:
            raise WorkflowInvariantError("unknown review action")
        if automated:
            job.resolution = instruction
        self.db.flush()
        return job_snapshot(job)

    def request_cancel(self, job_id: int) -> JobSnapshot:
        """Fence an active turn without reactivating its package before exit."""
        job = self._get(LlmJob, job_id, "job", lock=True)
        if job.state in TERMINAL_JOB_STATES:
            return job_snapshot(job)
        if job.state == STATE_PUBLISHING:
            raise WorkflowConflict("activation is already publishing")
        job.state = STATE_CANCELLED
        self.db.flush()
        return job_snapshot(job)

    def resume_failed(self, job_id: int) -> JobSnapshot:
        """Requeue a failed authoring job while retaining its claim workspace.

        This is intentionally explicit: transient provider or host failures
        must not cause an automatic retry loop, while an operator can resume
        the same job after the external condition has cleared.  The workflow
        runner will copy the prior claim workspace and resume its LLM session
        on the next claim.
        """

        preliminary = self.get_job(job_id)
        if preliminary.state != STATE_FAILED:
            raise WorkflowConflict("only a failed authoring job can be resumed")
        if preliminary.target_package_id is None:
            raise WorkflowConflict("failed target selection has no authoring workspace")
        package = self._get(
            SiteAiPackage, preliminary.target_package_id, "package", lock=True
        )
        apex = self._get(ApexDomain, preliminary.apex_domain_id, "apex", lock=True)
        if self._unfinished(
            (LlmJob.apex_domain_id == preliminary.apex_domain_id)
            & (LlmJob.id != job_id)
        ):
            raise WorkflowConflict("apex has another unfinished authoring job")
        if self._unfinished(
            (LlmJob.target_package_id == preliminary.target_package_id)
            & (LlmJob.id != job_id)
        ):
            raise WorkflowConflict("package has another unfinished authoring job")
        if apex.site_ai_package_waiting or apex.pending_site_ai_package_id is not None:
            raise WorkflowConflict("apex already has a pending authoring workflow")
        apex.site_ai_package_waiting = True
        apex.pending_site_ai_package_id = package.id
        package.is_active = package.current_commit_oid is not None and not package.runtime_paused
        job = self._get(LlmJob, job_id, "job", lock=True)
        if job.state != STATE_FAILED:
            raise WorkflowConflict("failed job changed while resuming")
        job.state = STATE_QUEUED
        self.db.flush()
        return job_snapshot(job)

    def finish(
        self, job_id: int, *, state: str, token: ClaimToken | None = None
    ) -> JobSnapshot:
        if state not in {STATE_FAILED, STATE_CANCELLED}:
            raise WorkflowInvariantError("invalid terminal authoring state")
        preliminary = self.get_job(job_id)
        package = (
            None
            if preliminary.target_package_id is None
            else self._get(
                SiteAiPackage, preliminary.target_package_id, "package", lock=True
            )
        )
        apex = self._get(ApexDomain, preliminary.apex_domain_id, "apex", lock=True)
        job = self._get(LlmJob, job_id, "job", lock=True)
        if job.state in TERMINAL_JOB_STATES:
            if (
                job.state == STATE_CANCELLED
                and apex.site_ai_package_waiting
                and not self._unfinished(
                    (LlmJob.apex_domain_id == job.apex_domain_id)
                    & (LlmJob.id != job.id)
                )
            ):
                self._finish(job, apex, package, STATE_CANCELLED)
                self.db.flush()
            return job_snapshot(job)
        if token is not None:
            self._require_claim(job, token)
        elif job.state == STATE_PUBLISHING:
            raise WorkflowConflict("activation is already publishing")
        self._finish(job, apex, package, state)
        self.db.flush()
        return job_snapshot(job)

    def _finish(
        self, job: LlmJob, apex: ApexDomain, package: SiteAiPackage | None, state: str
    ) -> None:
        self._require_pending(apex, job.target_package_id)
        if package is not None:
            package.is_active = package.current_commit_oid is not None and not package.runtime_paused
        if state == STATE_SUCCEEDED and job.runtime_error is not None:
            error = json.loads(job.runtime_error)
            if error["package_id"] == 0 and apex.status == ApexDomainStatus.PAUSED:
                apex.status = ApexDomainStatus.ACTIVE
        apex.pending_site_ai_package_id = None
        apex.site_ai_package_waiting = False
        job.state = state
        job.activation_expected_current_package_id = None
        job.activation_expected_current_commit_oid = None

    def activate(
        self, job_id: int, claim_epoch: int, *, package_id: int, commit_oid: str
    ) -> SiteAiPackage:
        """Called after prepare in its root transaction, before the one COMMIT."""
        token = ClaimToken(job_id, claim_epoch)
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current = self.get_job(token.job_id)
        apex = self._get(ApexDomain, current.apex_domain_id, "apex", lock=True)
        job = self._claimed(token, states=(STATE_PUBLISHING,))
        if (
            job.target_package_id != package_id
            or job.candidate_commit_oid != commit_oid
        ):
            raise WorkflowConflict("activation source differs from reviewed commit")
        self._require_pending(apex, package_id)
        predecessor = package.current_commit_oid
        if (
            package.is_active
            or predecessor != job.activation_expected_current_commit_oid
            or apex.site_ai_package_id != job.activation_expected_current_package_id
        ):
            raise WorkflowConflict("activation baseline changed")
        package.current_commit_oid = commit_oid
        package.runtime_paused = False
        package.is_active = True
        apex.site_ai_package_id = package_id
        self._finish(job, apex, package, STATE_SUCCEEDED)
        self.db.flush()
        return package

    def current_commit(self, package_id: int) -> str | None:
        return self._get(SiteAiPackage, package_id, "package").current_commit_oid

    def _get(self, model: type, row_id: int, label: str, *, lock: bool = False) -> Any:
        statement = (
            select(model)
            .where(model.id == row_id)
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()
        row = self.db.scalar(statement)
        if row is None:
            raise WorkflowNotFound(f"Site-AI {label} {row_id} does not exist")
        return row

    def _claimed(self, token: ClaimToken, *, states: Iterable[str]) -> Any:
        row = self._get(LlmJob, token.job_id, "job", lock=True)
        self._require_claim(row, token)
        if row.state not in states:
            raise WorkflowConflict("job state changed")
        return row

    @staticmethod
    def _require_claim(job: LlmJob, token: ClaimToken) -> None:
        if job.claim_epoch != token.epoch:
            raise WorkflowConflict("job claim changed")

    @staticmethod
    def _require_pending(apex: ApexDomain, package_id: int | None) -> None:
        if (
            not apex.site_ai_package_waiting
            or apex.pending_site_ai_package_id != package_id
        ):
            raise WorkflowConflict("apex authoring binding changed")

    def _unfinished(self, predicate: Any) -> bool:
        return (
            self.db.scalar(
                select(LlmJob.id)
                .where(predicate, LlmJob.state.in_(UNFINISHED_JOB_STATES))
                .limit(1)
            )
            is not None
        )

    def _require_apex_available(self, apex: ApexDomain) -> None:
        if (
            apex.site_ai_package_waiting
            or apex.pending_site_ai_package_id is not None
            or self._unfinished(LlmJob.apex_domain_id == apex.id)
        ):
            raise WorkflowConflict("apex already has an unfinished workflow")
