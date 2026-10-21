"""Transaction-bound authoring jobs and package governance facts.

Methods flush without committing. The caller owns each short transaction;
package lifecycle activation uses this repository in the lifecycle Session.
"""

from __future__ import annotations

import json
from typing import Any, Iterable
from sqlalchemy import or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from aichiver.db.models import ApexBlacklistEntry, ApexDomain, CrawlPlan, LlmJob, SiteAiPackage
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION
from aichiver.url_identity import registrable_apex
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
    STATE_DRAINING,
    STATE_CANCELLING,
    STATE_GENERATING,
    STATE_VALIDATING,
    STATE_AWAITING_REVIEW,
    STATE_PUBLISHING,
    STATE_SUCCEEDED,
    STATE_FAILED,
    STATE_CANCELLED,
    STATE_REJECTED,
    STATE_WAITING_DEPENDENCY,
    WorkflowConflict,
    PackageWriterBusy,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    normalize_review_instruction,
)


def _discovery(reason: str) -> str | None:
    return f"Discovery: {reason}" if reason else None


class ApexBindingError(ValueError):
    """A submission's additional apex bindings cannot be planned."""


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



    def begin_apex_workflow(
        self, apex_domain_id: int, *, instruction: str | None = None
    ) -> JobSnapshot:
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        self._require_apex_available(apex)
        return self._create_job(apex, operation=OP_SELECT, instruction=instruction)

    def maybe_create_automatic(self, apex: ApexDomain) -> JobSnapshot | None:
        """Called with the apex row locked, inside its outcome-counter transaction."""
        from aichiver.authoring.policy import AuthoringPolicyRepository

        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            return None
        if self._apex_workflow(apex.id):
            return None
        policy = AuthoringPolicyRepository().read(self.db)
        if not policy.should_author(
            package_id=apex.site_ai_package_id,
            successes=apex.success_count,
            failures=apex.failure_count,
            automatic_authoring_count=apex.automatic_authoring_count,
        ):
            return None
        job = self._create_job(apex, operation=OP_SELECT, instruction=None)
        apex.automatic_authoring_count += 1
        self.db.flush()
        return job

    def blacklist_apex(self, apex_domain_id: int) -> ApexDomain:
        """Persist membership and route to package 0 after authoring has settled."""
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        if self._apex_workflow(apex.id):
            raise WorkflowConflict("cancel the apex's unfinished authoring job before blacklisting")
        if self.db.get(ApexBlacklistEntry, apex.id) is None:
            self.db.add(ApexBlacklistEntry(apex_domain_id=apex.id))
        self._rebind(apex, 0)
        return apex

    def _rebind(self, apex: ApexDomain, package_id: int) -> None:
        """Route ``apex`` to ``package_id``; other packages stop their plans for it.

        The old package keeps package-wide plans while it still serves another apex.
        """
        old = apex.site_ai_package_id
        apex.site_ai_package_id = package_id
        self.db.flush()
        if old == package_id:
            return
        plans = (CrawlPlan.apex_domain_id == apex.id) & (CrawlPlan.site_ai_package_id != package_id)
        if old != 0 and self.db.scalar(select(ApexDomain.id).where(
            ApexDomain.site_ai_package_id == old,
        ).limit(1)) is None:
            plans = or_(plans, CrawlPlan.site_ai_package_id == old)
        self.db.execute(update(CrawlPlan).where(plans, CrawlPlan.enabled.is_(True)).values(
            enabled=False, schedule_version=CrawlPlan.schedule_version + 1,
        ))
        self.db.flush()

    def finish_blacklist(self, token: ClaimToken, reason: str) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("only discovery can request topical blacklisting")
        result = self.finish(job.id, state=STATE_CANCELLED, token=token,
                             reason=f"Discovery 加入主题黑名单：{reason}")
        self.blacklist_apex(result.apex_domain_id)
        return result

    def begin_repair(
        self, apex_domain_id: int, package_id: int, *, instruction: str | None = None
    ) -> JobSnapshot:
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        if apex.site_ai_package_id != package_id or (
            package_id != 0 and not package.current_commit_oid
        ):
            raise WorkflowConflict("repair requires the apex current package source")
        if self._unfinished(LlmJob.target_package_id == package_id):
            raise PackageWriterBusy("package already has an unfinished writer")
        # Queuing a repair does not stop its Cell. The service drains it before
        # beginning the first authoring turn.
        return self._create_job(
            apex, operation=OP_REPAIR, target=package_id, instruction=instruction,
            scene="manual_repair",
        )

    def wait_for_apex(self, token: ClaimToken, apex_id: int, reason: str = "") -> JobSnapshot:
        """Persist a discovery dependency, without taking the target's package writer."""
        # Only edge creation needs serialization: concurrent A->B and B->A must
        # not both pass the cycle check. Removing edges cannot introduce cycles.
        if self.db.get_bind().dialect.name == "postgresql":
            self.db.execute(text("SELECT pg_advisory_xact_lock(1463897539, 2)"))
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowInvariantError("only discovery can wait for another apex")
        target = self._get(ApexDomain, apex_id, "dependency apex")
        if self.db.get(ApexBlacklistEntry, apex_id) is not None or target.status != "active":
            raise ValueError("discovery cannot wait for an inactive or blacklisted apex")
        seen = {job.apex_domain_id}
        cursor = apex_id
        while cursor is not None:
            if cursor in seen:
                raise ValueError("discovery dependency would form a cycle")
            seen.add(cursor)
            cursor = self.db.scalar(select(LlmJob.wait_for_apex_id).where(
                LlmJob.apex_domain_id == cursor, LlmJob.state == STATE_WAITING_DEPENDENCY,
            ))
        if self._dependency_writer(target) is None:
            previous = self.db.scalar(select(LlmJob.id).where(
                LlmJob.apex_domain_id == apex_id, LlmJob.operation != OP_REPAIR,
            ).limit(1))
            if target.site_ai_package_id == 0 and previous is None:
                raise ValueError("related apex has no generated package or unfinished authoring task")
            # The target may have failed/cancelled between the model's lookup
            # and this transaction, leaving package 0. Reconsider that outcome.
            job.state = STATE_QUEUED
            job.resolution = f"Related apex {apex_id} ({target.apex_hostname}) already settled; reconsider its current package."
        else:
            job.wait_for_apex_id = apex_id
            job.state = STATE_WAITING_DEPENDENCY
            job.resolution = (f"Waiting for related apex {apex_id} ({target.apex_hostname}) before selecting "
                              f"a shared package. {_discovery(reason) or ''}").strip()
        self.db.flush()
        return job_snapshot(job)

    def wake_dependencies(self, job_id: int | None = None) -> int:
        """Recheck durable waits after normal progress or a process restart."""
        query = select(LlmJob).where(LlmJob.state == STATE_WAITING_DEPENDENCY)
        if job_id is not None:
            query = query.where(LlmJob.id == job_id)
        jobs = self.db.scalars(query.order_by(LlmJob.id).with_for_update(skip_locked=True)).all()
        awakened = 0
        for job in jobs:
            apex_id = job.wait_for_apex_id
            target = self.db.get(ApexDomain, apex_id)
            available = (target is not None and target.status == "active"
                         and self.db.get(ApexBlacklistEntry, apex_id) is None)
            if available and self._dependency_writer(target) is not None:
                continue
            package_id = None if target is None else target.site_ai_package_id
            job.wait_for_apex_id = None
            job.state = STATE_QUEUED
            job.resolution = (f"Related apex {apex_id} is no longer awaiting authoring; "
                              f"current package={package_id}, available={available}. "
                              "Recheck its current outcome and decide reuse, create, skip or blacklist.")
            awakened += 1
        self.db.flush()
        return awakened

    def _dependency_writer(self, apex: ApexDomain) -> LlmJob | None:
        scope = (LlmJob.apex_domain_id == apex.id) & (LlmJob.operation != OP_REPAIR)
        if apex.site_ai_package_id != 0:
            scope = or_(scope, LlmJob.target_package_id == apex.site_ai_package_id)
        return self.db.scalar(select(LlmJob).where(
            scope, LlmJob.state.in_(UNFINISHED_JOB_STATES),
        ).order_by(LlmJob.id).limit(1))

    def runtime_failure(
        self, package_id: int, revision: str, *, apex_domain_id: int | None,
        context: dict[str, object],
    ) -> JobSnapshot | None:
        """Diagnose the failed package, independently of apex binding workflows."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current_revision = package.current_commit_oid or (
            PACKAGE_ZERO_REVISION if package_id == 0 else None
        )
        if current_revision != revision:
            return None
        if package_id != 0:
            package.runtime_paused = True
        job = self.db.scalar(select(LlmJob).where(
            LlmJob.target_package_id == package_id,
            LlmJob.state.in_(UNFINISHED_JOB_STATES),
        ).with_for_update())
        if job is None:
            apex = self.db.get(ApexDomain, apex_domain_id) if apex_domain_id is not None else None
            created = self._create_job(
                apex, operation=OP_REPAIR, target=package_id, instruction=None,
                scene="runtime_diagnosis",
            )
            job = self._get(LlmJob, created.job_id, "job", lock=True)
        if job.runtime_error is None:
            job.runtime_error = json.dumps(
                {**context, "package_id": package_id, "revision": revision,
                 "apex_domain_id": apex_domain_id},
                ensure_ascii=False, allow_nan=False,
            )
            job.generation_scene = "runtime_diagnosis"
        self.db.flush()
        return job_snapshot(job)

    def resume_current(self, token: ClaimToken, reason: str) -> JobSnapshot:
        """Apply an explicit no-code-change decision to the failed release."""
        current = self.get_job(token.job_id)
        if current.runtime_error is None or current.candidate_commit_oid is not None:
            raise WorkflowConflict("resume requires an unsubmitted runtime-error diagnosis")
        error = json.loads(current.runtime_error)
        package = self._get(SiteAiPackage, current.target_package_id, "package", lock=True)
        job = self._claimed(token, states=(STATE_GENERATING,))
        if package.id != error["package_id"] or (
            package.current_commit_oid or (PACKAGE_ZERO_REVISION if package.id == 0 else None)
        ) != error["revision"]:
            raise WorkflowConflict("failed release changed before the resume decision")
        package.runtime_paused = False
        job.resolution = normalize_review_instruction(reason)
        self._finish(job, STATE_SUCCEEDED)
        self.db.flush()
        return job_snapshot(job)

    def _create_job(
        self,
        apex: ApexDomain | None,
        *,
        operation: str,
        instruction: str | None,
        target: int | None = None,
        scene: str = "initial_generation",
    ) -> JobSnapshot:
        row = LlmJob(
            apex_domain_id=None if apex is None else apex.id,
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
        job = self._claimed(token, states=(STATE_QUEUED,))
        job.state = STATE_GENERATING if job.operation == OP_SELECT else STATE_DRAINING
        self.db.flush()
        return job_snapshot(job)

    def create_target(self, token: ClaimToken, reason: str = "") -> JobSnapshot:
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("target is already selected")
        package = SiteAiPackage()
        self.db.add(package)
        self.db.flush()
        job.operation = OP_CREATE
        job.target_package_id = package.id
        job.state = STATE_DRAINING
        job.resolution = _discovery(reason)
        self.db.flush()
        return job_snapshot(job)

    def select_existing_target(self, token: ClaimToken, package_id: int, reason: str = "") -> JobSnapshot:
        """Reserve the package writer before waiting for running calls to drain."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current = self.get_job(token.job_id)
        apex = self._binding_apex(current)
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("target is already selected")
        if package.runtime_paused or not package.current_commit_oid:
            raise WorkflowConflict("only a published, unpaused package can be selected")
        if self._unfinished(LlmJob.target_package_id == package_id):
            raise PackageWriterBusy("package already has an unfinished writer")
        job.target_package_id = package_id
        job.operation = OP_CHANGE if apex.site_ai_package_id == package_id else OP_REUSE
        job.state = STATE_DRAINING
        job.resolution = _discovery(reason)
        self.db.flush()
        return job_snapshot(job)

    def begin_update(self, token: ClaimToken) -> JobSnapshot:
        current = self.get_job(token.job_id)
        package = self._get(
            SiteAiPackage, current.target_package_id, "package", lock=True
        )
        job = self._claimed(
            token,
            states=(STATE_DRAINING, STATE_GENERATING, STATE_VALIDATING, STATE_PUBLISHING),
        )
        if job.state == STATE_DRAINING:
            job.state = STATE_GENERATING
        if job.runtime_error is not None:
            package.runtime_paused = True
        self.db.flush()
        return job_snapshot(job)

    def mark_validating(
        self, token: ClaimToken, commit_oid: str, apex_bindings: list[dict[str, object]] | None = None,
    ) -> JobSnapshot:
        return self.transition(
            token,
            states=(STATE_GENERATING,),
            values={
                "state": STATE_VALIDATING,
                "candidate_commit_oid": commit_oid,
                "apex_bindings": apex_bindings,
            },
        )

    def apex_binding_plan(self, job: JobSnapshot, hostnames: Iterable[str]) -> list[dict[str, object]] | None:
        """Plan the additional apexes a submission routes to its package, or reject them all.

        Each entry records the apex's package when planned (None when it does not
        exist yet); activation binds an entry only while that routing still holds.
        """
        hostnames = tuple(hostnames)
        if not hostnames:
            return None
        if job.operation == OP_REPAIR or job.target_package_id == 0:
            raise ApexBindingError("repairs and package 0 cannot bind additional apexes")
        own = None if job.apex_domain_id is None else self._get(ApexDomain, job.apex_domain_id, "apex").apex_hostname
        plan: list[dict[str, object]] = []
        problems: list[str] = []
        for hostname in hostnames:
            name = registrable_apex(hostname)
            if name is None:
                problems.append(f"{hostname!r} is not a hostname under a public suffix")
                continue
            if name == own or any(entry["apex_hostname"] == name for entry in plan):
                continue
            apex = self.db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == name))
            if apex is not None and apex.site_ai_package_id == job.target_package_id:
                continue
            problem = None if apex is None else self._binding_problem(apex, job.job_id)
            if problem is not None:
                problems.append(f"{name} {problem}")
                continue
            plan.append({
                "apex_hostname": name,
                "apex_domain_id": None if apex is None else apex.id,
                "from_package_id": None if apex is None else apex.site_ai_package_id,
            })
        if problems:
            raise ApexBindingError("; ".join(problems))
        # Sorted for review, and so concurrent activations lock apex rows in one order.
        return sorted(plan, key=lambda entry: entry["apex_hostname"]) or None

    def _binding_problem(self, apex: ApexDomain, job_id: int) -> str | None:
        """Why ``apex`` cannot be rebound now, or None."""
        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            return "is blacklisted"
        if self._unfinished(
            (LlmJob.apex_domain_id == apex.id) & (LlmJob.operation != OP_REPAIR) & (LlmJob.id != job_id)
            # A Discovery that has not started is settled by the binding instead.
            & ~((LlmJob.operation == OP_SELECT) & LlmJob.state.in_((STATE_QUEUED, STATE_WAITING_DEPENDENCY)))
        ):
            return "has an authoring job in progress"
        if apex.site_ai_package_id != 0 and self._unfinished(LlmJob.target_package_id == apex.site_ai_package_id):
            return f"belongs to package {apex.site_ai_package_id}, which has an unfinished writer"
        return None

    def _apply_apex_bindings(self, job: LlmJob) -> list[str]:
        """Bind each planned apex whose routing still matches its plan; describe the rest."""
        skipped = []
        for entry in job.apex_bindings or ():
            name, planned = entry["apex_hostname"], entry["from_package_id"]
            apex = self._apex_for_update(name)
            if apex is None:
                self.db.execute(insert(ApexDomain).values(
                    apex_hostname=name, site_ai_package_id=job.target_package_id,
                ).on_conflict_do_nothing(constraint="uq_apex_domain_host"))
                apex = self._apex_for_update(name)
            if apex.site_ai_package_id == job.target_package_id:
                continue  # created here just now, or already routed here
            # Planned as missing or on package 0, or planned as a move from that exact package.
            unchanged = apex.site_ai_package_id == 0 if planned in (None, 0) else apex.site_ai_package_id == planned
            problem = "routing changed after review" if not unchanged else self._binding_problem(apex, job.id)
            if problem is not None:
                skipped.append(f"{name} {problem}")
                continue
            self._rebind(apex, job.target_package_id)
            self._settle_discovery(apex, job)
        return skipped

    def _apex_for_update(self, name: str) -> ApexDomain | None:
        return self.db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == name)
                              .with_for_update().execution_options(populate_existing=True))

    def _settle_discovery(self, apex: ApexDomain, binder: LlmJob) -> None:
        """End the apex's queued or waiting Discovery: its package is now decided."""
        for other in self.db.scalars(select(LlmJob).where(
            LlmJob.apex_domain_id == apex.id, LlmJob.operation == OP_SELECT, LlmJob.id != binder.id,
            LlmJob.state.in_((STATE_QUEUED, STATE_WAITING_DEPENDENCY)),
        ).with_for_update()):
            other.resolution = f"Bound to package {binder.target_package_id} by job {binder.id}."
            self._finish(other, STATE_CANCELLED)
        self.db.flush()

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
        apex = self._binding_apex(preliminary)
        if apex is not None and self.db.get(ApexBlacklistEntry, apex.id) is not None:
            raise WorkflowConflict("apex is blacklisted; remove it from the blacklist first")
        job = self._get(LlmJob, job_id, "job", lock=True)
        if (
            job.state != STATE_AWAITING_REVIEW
            or job.candidate_commit_oid != expected_commit_oid
            or job.claim_epoch != expected_review_epoch
        ):
            raise WorkflowConflict("review identity is stale")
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
            job.state = STATE_PUBLISHING
            job.manual_review_required = False
            job.activation_expected_current_package_id = None if apex is None else apex.site_ai_package_id
            job.activation_expected_current_commit_oid = package.current_commit_oid
        elif action == "reject":
            self._finish(job, STATE_REJECTED)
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
        job.state = STATE_CANCELLING
        job.wait_for_apex_id = None
        self.db.flush()
        return job_snapshot(job)

    def resume_failed(self, job_id: int) -> JobSnapshot:
        """Explicitly retry discovery or resume a retained authoring workspace."""

        preliminary = self.get_job(job_id)
        if preliminary.state != STATE_FAILED:
            raise WorkflowConflict("only a failed authoring job can be resumed")
        package = None if preliminary.operation == OP_SELECT else self._get(
            SiteAiPackage, preliminary.target_package_id, "package", lock=True)
        apex = self._binding_apex(preliminary)
        if apex is not None:
            self._require_apex_available(apex)
        if package is not None and self._unfinished(LlmJob.target_package_id == package.id):
            raise WorkflowConflict("package has another unfinished authoring job")
        job = self._get(LlmJob, job_id, "job", lock=True)
        if job.state != STATE_FAILED:
            raise WorkflowConflict("failed job changed while resuming")
        job.state = STATE_QUEUED
        job.resolution = None
        self.db.flush()
        return job_snapshot(job)

    def finish(
        self, job_id: int, *, state: str, token: ClaimToken | None = None,
        reason: str | None = None,
    ) -> JobSnapshot:
        if state not in {STATE_FAILED, STATE_CANCELLED}:
            raise WorkflowInvariantError("invalid terminal authoring state")
        job = self._get(LlmJob, job_id, "job", lock=True)
        if job.state in TERMINAL_JOB_STATES:
            return job_snapshot(job)
        if token is not None:
            self._require_claim(job, token)
        elif job.state == STATE_PUBLISHING:
            raise WorkflowConflict("activation is already publishing")
        if reason is not None:
            job.resolution = normalize_review_instruction(reason)
        self._finish(job, state)
        self.db.flush()
        return job_snapshot(job)

    @staticmethod
    def _finish(job: LlmJob, state: str) -> None:
        # Unresolved runtime faults belong to the package and survive cancellation.
        job.state = state
        job.wait_for_apex_id = None
        job.activation_expected_current_package_id = None
        job.activation_expected_current_commit_oid = None

    def activate(
        self, job_id: int, claim_epoch: int, *, package_id: int, commit_oid: str
    ) -> SiteAiPackage:
        """Called after prepare in its root transaction, before the one COMMIT."""
        token = ClaimToken(job_id, claim_epoch)
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current = self.get_job(token.job_id)
        apex = self._binding_apex(current)
        job = self._claimed(token, states=(STATE_PUBLISHING,))
        if (
            job.target_package_id != package_id
            or job.candidate_commit_oid != commit_oid
        ):
            raise WorkflowConflict("activation source differs from reviewed commit")
        predecessor = package.current_commit_oid
        if (
            predecessor != job.activation_expected_current_commit_oid
            or (apex is not None and apex.site_ai_package_id != job.activation_expected_current_package_id)
        ):
            raise WorkflowConflict("activation baseline changed")
        package.current_commit_oid = commit_oid
        package.runtime_paused = False
        if apex is not None:
            self._rebind(apex, package_id)
        skipped = self._apply_apex_bindings(job)
        self._finish(job, STATE_SUCCEEDED)
        if skipped:
            job.resolution = "\n".join(filter(None, (job.resolution, "Skipped apex bindings: " + "; ".join(skipped))))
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

    def _binding_apex(self, job: JobSnapshot) -> ApexDomain | None:
        return None if job.operation == OP_REPAIR else self._get(
            ApexDomain, job.apex_domain_id, "apex", lock=True,
        )

    def _apex_workflow(self, apex_id: int) -> bool:
        return self._unfinished((LlmJob.apex_domain_id == apex_id) & (LlmJob.operation != OP_REPAIR))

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
        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            raise WorkflowConflict("apex is blacklisted; remove it from the blacklist first")
        if self._apex_workflow(apex.id):
            raise WorkflowConflict("apex already has an unfinished workflow")
