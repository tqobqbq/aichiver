"""Transaction-bound authoring jobs and package governance facts.

Business writes flush without committing. The caller owns each short transaction;
package lifecycle activation uses this repository in the lifecycle Session.
Submission registers neutral apex identities independently of that transaction.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from aichiver.authoring.execution_jobs import LlmJobRepository
from aichiver.authoring.policy import AuthoringPolicyRepository
from aichiver.authoring.state import (
    ACTIVE_JOB_STATES,
    CLAIMABLE_JOB_STATES,
    OP_CHANGE,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    STATE_CANCELLED,
    STATE_CANCELLING,
    STATE_DRAINING,
    STATE_FAILED,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_QUEUED,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    STATE_WAITING_DEPENDENCY,
    TERMINAL_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    PackageWriterBusy,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    normalize_instruction,
)
from aichiver.authoring.workflow_store import AUTHORING_WORKFLOW, TASKS
from aichiver.db.apex_identity import ensure_apex_ids
from aichiver.db.enums import TERMINAL_LLM_JOB_STATES, LlmJobPhase, LlmJobState
from aichiver.db.models import (
    ApexBlacklistEntry,
    ApexDomain,
    AuthoringWorkflow,
    CrawlPlan,
    LlmConversation,
    LlmConversationMessage,
    LlmJob,
    SiteAiPackage,
)
from aichiver.packages.source.current import current_revision
from aichiver.url_identity import registrable_apex


def _discovery(reason: str) -> str | None:
    return f"Discovery: {reason}" if reason else None


class ApexBindingError(ValueError):
    """A submission's additional apex bindings cannot be planned."""


class AuthoringJobRepository:
    """The only writer of authoring/apex/package coordination state."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_job(self, job_id: int) -> JobSnapshot:
        return job_snapshot(self._get(AuthoringWorkflow, job_id, "job"))

    def lock_job(self, job_id: int) -> JobSnapshot:
        return job_snapshot(self._get(AuthoringWorkflow, job_id, "job", lock=True))

    def consume_llm(self, token: ClaimToken) -> None:
        """Commit the LLM outcome and its workflow transition in one transaction."""
        workflow = self._claimed(token, states=ACTIVE_JOB_STATES)
        if workflow.llm_job_id is not None:
            LlmJobRepository(self.db).finish(workflow.llm_job_id, LlmJobState.SUCCEEDED)
            workflow.llm_job_id = None
            self.db.flush()

    def list_jobs(
        self, *, states: Iterable[str] | None = None, identities: set[int] | None = None
    ) -> tuple[JobSnapshot, ...]:
        query = select(AuthoringWorkflow).order_by(AuthoringWorkflow.id)
        if states is not None:
            query = query.where(AuthoringWorkflow.state.in_(tuple(states)))
        if identities is not None:
            query = query.where(AuthoringWorkflow.id.in_(identities))
        return tuple(job_snapshot(row) for row in self.db.scalars(query))



    def begin_apex_workflow(
        self, apex_domain_id: int, *, instruction: str | None = None
    ) -> JobSnapshot:
        apex = self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        self._require_apex_available(apex)
        return self._create_job(apex, operation=OP_SELECT, instruction=instruction)

    def maybe_create_automatic(self, apex: ApexDomain) -> JobSnapshot | None:
        """Called with the apex row locked, inside its outcome-counter transaction."""
        policy = AuthoringPolicyRepository().read(self.db)
        if not policy.should_author(
            package_id=apex.site_ai_package_id,
            successes=apex.success_count,
            failures=apex.failure_count,
            automatic_authoring_count=apex.automatic_authoring_count,
        ):
            return None
        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            return None
        if self._apex_workflow(apex.id):
            return None
        job = self._create_job(apex, operation=OP_SELECT, instruction=None, automatic=True)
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
        self.consume_llm(token)
        result = self.finish(job.id, state=STATE_CANCELLED, token=token,
                             reason=f"Discovery 加入主题黑名单：{reason}")
        self.blacklist_apex(result.apex_domain_id)
        return result

    def begin_repair(
        self, apex_domain_id: int | None, package_id: int, *, instruction: str | None = None,
        runtime_error: str | None = None,
    ) -> JobSnapshot:
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        apex = None if apex_domain_id is None else self._get(ApexDomain, apex_domain_id, "apex", lock=True)
        if (apex is not None and apex.site_ai_package_id != package_id) or (
            package_id != 0 and not package.current_commit_oid
        ):
            raise WorkflowConflict("repair requires the current package source")
        if apex is not None and self.db.get(ApexBlacklistEntry, apex.id) is not None:
            raise WorkflowConflict("apex is blacklisted; remove it from the blacklist first")
        if self._unfinished(AuthoringWorkflow.target_package_id == package_id):
            raise PackageWriterBusy("package already has an unfinished writer")
        if runtime_error and json.loads(runtime_error)["revision"] != current_revision(package_id, package.current_commit_oid):
            raise WorkflowConflict("cannot rerun a diagnosis against a different release")
        # Queuing a repair does not stop its Cell. The service drains it before
        # beginning the first authoring turn.
        return self._create_job(
            apex, operation=OP_REPAIR, target=package_id, instruction=instruction,
            runtime_error=runtime_error,
        )

    def wait_for_apex(self, token: ClaimToken, apex_id: int, reason: str = "") -> JobSnapshot:
        """Persist a discovery dependency, without taking the target's package writer."""
        # Only edge creation needs serialization: concurrent A->B and B->A must
        # not both pass the cycle check. Removing edges cannot introduce cycles.
        if self.db.get_bind().dialect.name == "postgresql":
            self.db.execute(text("SELECT pg_advisory_xact_lock(1463897539, 2)"))
        job = self._claimed(token, states=(STATE_GENERATING,))
        self.consume_llm(token)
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
            cursor = self.db.scalar(select(AuthoringWorkflow.wait_for_apex_id).where(
                AuthoringWorkflow.apex_domain_id == cursor, AuthoringWorkflow.state == STATE_WAITING_DEPENDENCY,
            ))
        if self._dependency_writer(target) is None:
            previous = self.db.scalar(select(AuthoringWorkflow.id).where(
                AuthoringWorkflow.apex_domain_id == apex_id, AuthoringWorkflow.operation != OP_REPAIR,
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
        if job.state == STATE_QUEUED:
            LlmJobRepository(self.db).create(job, LlmJobPhase.DISCOVERY)
        return job_snapshot(job)

    def wake_dependencies(
        self, job_id: int | None = None, *, apex_ids: set[int] | None = None,
        package_ids: set[int] | None = None,
    ) -> int:
        """Recheck durable waits after normal progress or a process restart."""
        query = select(AuthoringWorkflow).where(AuthoringWorkflow.state == STATE_WAITING_DEPENDENCY)
        if job_id is not None:
            query = query.where(AuthoringWorkflow.id == job_id)
        if apex_ids is not None or package_ids is not None:
            related = select(ApexDomain.id).where(ApexDomain.site_ai_package_id.in_(package_ids or ()))
            query = query.where(or_(AuthoringWorkflow.wait_for_apex_id.in_(apex_ids or ()),
                                    AuthoringWorkflow.wait_for_apex_id.in_(related)))
        jobs = self.db.scalars(query.order_by(AuthoringWorkflow.id).with_for_update(skip_locked=True)).all()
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
            LlmJobRepository(self.db).create(job, LlmJobPhase.DISCOVERY)
            awakened += 1
        self.db.flush()
        return awakened

    def _dependency_writer(self, apex: ApexDomain) -> AuthoringWorkflow | None:
        scope = self._apex_scope(apex.id)
        if apex.site_ai_package_id != 0:
            scope = or_(scope, AuthoringWorkflow.target_package_id == apex.site_ai_package_id)
        return self.db.scalar(select(AuthoringWorkflow).where(
            scope, AuthoringWorkflow.state.in_(ACTIVE_JOB_STATES),
        ).order_by(AuthoringWorkflow.id).limit(1))

    def runtime_failure(
        self, package_id: int, revision: str, *, apex_domain_id: int | None,
        context: dict[str, object],
    ) -> JobSnapshot | None:
        """Diagnose the failed package, independently of apex binding workflows."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        if current_revision(package_id, package.current_commit_oid) != revision:
            return None
        if package_id != 0:
            package.runtime_paused = True
        job = self.db.scalar(select(AuthoringWorkflow).where(
            AuthoringWorkflow.target_package_id == package_id,
            AuthoringWorkflow.state.in_(ACTIVE_JOB_STATES),
        ).with_for_update())
        if job is None or job.runtime_error is None:
            error = json.dumps(
                {**context, "package_id": package_id, "revision": revision, "apex_domain_id": apex_domain_id},
                ensure_ascii=False, allow_nan=False,
            )
            if job is None:
                apex = self.db.get(ApexDomain, apex_domain_id) if apex_domain_id is not None else None
                return self._create_job(
                    apex, operation=OP_REPAIR, target=package_id, instruction=None,
                    runtime_error=error, automatic=True,
                )
            job.runtime_error = error
            job.generation_scene = "runtime_diagnosis"
            job.allow_answer = False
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
        if current_revision(package.id, package.current_commit_oid) != error["revision"]:
            raise WorkflowConflict("failed release changed before the resume decision")
        self.consume_llm(token)
        package.runtime_paused = False
        job.resolution = normalize_instruction(reason)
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
        runtime_error: str | None = None,
        automatic: bool = False,
    ) -> JobSnapshot:
        instruction = None if instruction is None else normalize_instruction(instruction)
        if operation == OP_SELECT:
            title = f"{apex.apex_hostname} · 选包与生成"
            scene = "initial_generation"
        else:
            title = f"Package #{target} · {'运行故障修复' if runtime_error else '修改脚本'}"
            scene = "runtime_diagnosis" if runtime_error else "manual_repair"
        conversation_id = LlmConversation.create(
            self.db, title=(instruction or title)[:160], source="automatic" if automatic else "manual",
        ).id
        row = AuthoringWorkflow(
            conversation_id=conversation_id,
            apex_domain_id=None if apex is None else apex.id,
            target_package_id=target,
            operation=operation,
            state=STATE_QUEUED,
            instruction=instruction,
            runtime_error=runtime_error,
            generation_scene=scene,
            base_commit_oid=None if target is None else self._get(SiteAiPackage, target, "package").current_commit_oid,
        )
        self.db.add(row)
        self.db.flush()
        TASKS.attach(
            row, AUTHORING_WORKFLOW, {"job_id": row.id, "conversation_id": conversation_id},
            entry_step="discovery" if operation == OP_SELECT else "generate",
            resource_key=f"apex:{apex.id}" if target is None else f"package:{target}",
        )
        LlmJobRepository(self.db).create(
            row, LlmJobPhase.DISCOVERY if operation == OP_SELECT else LlmJobPhase.AUTHORING,
        )
        if instruction is not None and not automatic:
            self._record_message(row, instruction)
        # A repair's apex is diagnostic context. Only an apex workflow owns its binding.
        if target is not None:
            self._supersede(row.id, AuthoringWorkflow.target_package_id == target)
        else:
            self._supersede(row.id, self._apex_scope(apex.id))
        return job_snapshot(row)

    def _supersede(self, owner_id: int, scope) -> None:
        TASKS.supersede(
            self.db, scope & (AuthoringWorkflow.state == STATE_FAILED),
            reason=f"Superseded by job {owner_id}", settle=lambda old: self._finish(old, STATE_CANCELLED),
        )

    def _record_message(self, job: AuthoringWorkflow, instruction: str) -> None:
        LlmConversationMessage.append(self.db, conversation_id=job.conversation_id, job_id=job.id, content=instruction)

    def take_claim(self, job_id: int) -> tuple[ClaimToken, JobSnapshot]:
        """Start one run of a claimable job under a new epoch."""
        epoch = self.db.scalar(
            update(AuthoringWorkflow)
            .where(AuthoringWorkflow.id == job_id, AuthoringWorkflow.state.in_(CLAIMABLE_JOB_STATES))
            .values(claim_epoch=AuthoringWorkflow.claim_epoch + 1)
            .returning(AuthoringWorkflow.claim_epoch)
        )
        if epoch is None:
            raise WorkflowConflict("job claim is not available")
        return ClaimToken(job_id, epoch), self.get_job(job_id)

    def start_generation(self, token: ClaimToken) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_QUEUED,))
        job.state = STATE_GENERATING if job.operation == OP_SELECT else STATE_DRAINING
        self.db.flush()
        return job_snapshot(job)

    def create_target(self, token: ClaimToken, reason: str = "") -> JobSnapshot:
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("target is already selected")
        self.consume_llm(token)
        package = SiteAiPackage()
        self.db.add(package)
        self.db.flush()
        job.operation = OP_CREATE
        job.target_package_id = package.id
        job.state = STATE_DRAINING
        job.resolution = _discovery(reason)
        self.db.flush()
        LlmJobRepository(self.db).create(job, LlmJobPhase.AUTHORING)
        return job_snapshot(job)

    def select_existing_target(self, token: ClaimToken, package_id: int, reason: str = "") -> JobSnapshot:
        """Reserve the package writer before waiting for running calls to drain."""
        package = self._get(SiteAiPackage, package_id, "package", lock=True)
        current = self.get_job(token.job_id)
        apex = self._binding_apex(current)
        job = self._claimed(token, states=(STATE_GENERATING,))
        if job.operation != OP_SELECT:
            raise WorkflowConflict("target is already selected")
        if self._unfinished(AuthoringWorkflow.target_package_id == package_id):
            raise PackageWriterBusy("package already has an unfinished writer")
        if package.runtime_paused or not package.current_commit_oid:
            self.consume_llm(token)
            job.state = STATE_QUEUED
            job.resolution = f"Selected package {package_id} is paused or unpublished; reconsider the target."
            self.db.flush()
            LlmJobRepository(self.db).create(job, LlmJobPhase.DISCOVERY)
            return job_snapshot(job)
        self.consume_llm(token)
        job.target_package_id = package_id
        job.base_commit_oid = package.current_commit_oid
        job.operation = OP_CHANGE if apex.site_ai_package_id == package_id else OP_REUSE
        job.state = STATE_DRAINING
        job.resolution = _discovery(reason)
        self.db.flush()
        LlmJobRepository(self.db).create(job, LlmJobPhase.AUTHORING)
        self._supersede(job.id, AuthoringWorkflow.target_package_id == package_id)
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
        job = self._claimed(token, states=(STATE_GENERATING,))
        self.consume_llm(token)
        job.state = STATE_VALIDATING
        job.candidate_commit_oid = commit_oid
        job.apex_bindings = apex_bindings
        self.db.flush()
        return job_snapshot(job)

    def request_validation_repair(
        self, token: ClaimToken, *, feedback: dict | None = None, failure: list | None = None,
    ) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_GENERATING, STATE_VALIDATING))
        self.consume_llm(token)
        job.state = STATE_GENERATING
        job.generation_scene = "validation_repair"
        job.allow_answer = False
        job.validation_feedback = feedback
        if failure is not None:
            job.validation_failures = [*(job.validation_failures or ()), failure]
        self.db.flush()
        LlmJobRepository(self.db).create(job, LlmJobPhase.AUTHORING)
        return job_snapshot(job)

    def rollback_activation(self, token: ClaimToken, instruction: str, failure: list) -> JobSnapshot:
        job = self._claimed(token, states=(STATE_PUBLISHING,))
        job.state = STATE_GENERATING
        job.instruction = instruction
        job.generation_scene = "activation_repair"
        job.validation_failures = [*(job.validation_failures or ()), failure]
        job.allow_answer = False
        job.activation_expected_current_package_id = None
        job.activation_expected_current_commit_oid = None
        self.db.flush()
        LlmJobRepository(self.db).create(job, LlmJobPhase.AUTHORING)
        return job_snapshot(job)

    def apex_binding_plan(self, job: JobSnapshot, hostnames: Iterable[str]) -> list[dict[str, object]] | None:
        """Plan the additional apexes a submission routes to its package, or reject them all.

        Register identities before planning; newly encountered apexes use package 0.
        Each entry records integer identities and the current package. Activation
        binds an entry only while that routing still holds.
        """
        hostnames = tuple(hostnames)
        if not hostnames:
            return None
        if job.operation == OP_REPAIR or job.target_package_id == 0:
            raise ApexBindingError("repairs and package 0 cannot bind additional apexes")
        own = None if job.apex_domain_id is None else self._get(ApexDomain, job.apex_domain_id, "apex").apex_hostname
        names: set[str] = set()
        problems: list[str] = []
        for hostname in hostnames:
            name = registrable_apex(hostname)
            if name is None:
                problems.append(f"{hostname!r} is not a hostname under a public suffix")
                continue
            if name != own:
                names.add(name)
        if problems:
            raise ApexBindingError("; ".join(problems))
        identities = ensure_apex_ids(self.db, sorted(names))
        apexes = self.db.scalars(select(ApexDomain).where(
            ApexDomain.id.in_(identities.values()),
        ).order_by(ApexDomain.id)).all()
        plan: list[dict[str, object]] = []
        for apex in apexes:
            if apex.site_ai_package_id == job.target_package_id:
                continue
            problem = self._binding_problem(apex, job.job_id)
            if problem is not None:
                problems.append(f"{apex.apex_hostname} {problem}")
                continue
            plan.append({
                "apex_domain_id": apex.id,
                "from_package_id": apex.site_ai_package_id,
            })
        if problems:
            raise ApexBindingError("; ".join(problems))
        # ID order is also the lock order used by concurrent activations.
        return plan or None

    def _binding_problem(self, apex: ApexDomain, job_id: int) -> str | None:
        """Why ``apex`` cannot be rebound now, or None."""
        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            return "is blacklisted"
        if self._unfinished(
            (AuthoringWorkflow.apex_domain_id == apex.id) & (AuthoringWorkflow.operation != OP_REPAIR) & (AuthoringWorkflow.id != job_id)
            # A Discovery that has not started is settled by the binding instead.
            & ~((AuthoringWorkflow.operation == OP_SELECT) & AuthoringWorkflow.state.in_((STATE_QUEUED, STATE_WAITING_DEPENDENCY)))
        ):
            return "has an authoring job in progress"
        if apex.site_ai_package_id != 0 and self._unfinished(AuthoringWorkflow.target_package_id == apex.site_ai_package_id):
            return f"belongs to package {apex.site_ai_package_id}, which has an unfinished writer"
        return None

    def _apply_apex_bindings(self, job: AuthoringWorkflow) -> list[str]:
        """Bind each planned apex whose routing still matches its plan; describe the rest."""
        skipped = []
        for entry in job.apex_bindings or ():
            apex = self._get(ApexDomain, entry["apex_domain_id"], "apex", lock=True)
            if apex.site_ai_package_id == job.target_package_id:
                continue
            unchanged = apex.site_ai_package_id == entry["from_package_id"]
            problem = "routing changed after validation" if not unchanged else self._binding_problem(apex, job.id)
            if problem is not None:
                skipped.append(f"{apex.apex_hostname} {problem}")
                continue
            self._rebind(apex, job.target_package_id)
            self._settle_discovery(apex, job)
        return skipped

    def _settle_discovery(self, apex: ApexDomain, binder: AuthoringWorkflow) -> None:
        """End the apex's queued or waiting Discovery: its package is now decided."""
        self._supersede(binder.id, self._apex_scope(apex.id))
        for other in self.db.scalars(select(AuthoringWorkflow).where(
            AuthoringWorkflow.apex_domain_id == apex.id, AuthoringWorkflow.operation == OP_SELECT, AuthoringWorkflow.id != binder.id,
            AuthoringWorkflow.state.in_((STATE_QUEUED, STATE_WAITING_DEPENDENCY)),
        ).with_for_update()):
            other.resolution = f"Bound to package {binder.target_package_id} by job {binder.id}."
            TASKS.cancel(other, other.resolution)
            self._finish(other, STATE_CANCELLED)
        self.db.flush()

    def mark_publishing(self, token: ClaimToken, commit_oid: str) -> JobSnapshot:
        """Fence activation to the validated candidate and its current routing baseline."""
        current = self.get_job(token.job_id)
        package = self._get(SiteAiPackage, current.target_package_id, "package", lock=True)
        apex = self._binding_apex(current)
        if apex is not None and self.db.get(ApexBlacklistEntry, apex.id) is not None:
            raise WorkflowConflict("apex is blacklisted; remove it from the blacklist first")
        job = self._claimed(token, states=(STATE_VALIDATING,))
        if job.candidate_commit_oid != commit_oid:
            raise WorkflowConflict("validated candidate changed")
        if package.current_commit_oid != job.base_commit_oid:
            raise WorkflowConflict("package baseline changed since authoring started")
        job.activation_expected_current_package_id = None if apex is None else apex.site_ai_package_id
        job.activation_expected_current_commit_oid = package.current_commit_oid
        job.state = STATE_PUBLISHING
        self.db.flush()
        return job_snapshot(job)

    def finish_answer(self, token: ClaimToken, reason: str) -> JobSnapshot:
        """End an unchanged human turn without publishing or resolving faults."""
        job = self._claimed(token, states=(STATE_GENERATING,))
        if not job.allow_answer or job.runtime_error is not None:
            raise WorkflowConflict("this execution must complete its authoring task")
        self.consume_llm(token)
        job.resolution = normalize_instruction(reason)
        self._finish(job, STATE_SUCCEEDED)
        self.db.flush()
        return job_snapshot(job)

    def request_cancel(self, job_id: int) -> JobSnapshot:
        """Fence an active turn without reactivating its package before exit."""
        job = self._get(AuthoringWorkflow, job_id, "job", lock=True)
        if job.state in TERMINAL_JOB_STATES:
            return job_snapshot(job)
        if job.state == STATE_FAILED:
            TASKS.cancel(job, "Workflow cancelled")
            return self.finish(job_id, state=STATE_CANCELLED)
        if job.state == STATE_PUBLISHING:
            raise WorkflowConflict("activation is already publishing")
        job.state = STATE_CANCELLING
        job.wait_for_apex_id = None
        self.db.flush()
        return job_snapshot(job)

    def resume_failed(self, job_id: int, *, resume_validation: bool = False) -> JobSnapshot:
        """Reacquire the original scope before requeuing generation or validation."""

        preliminary = self.get_job(job_id)
        if preliminary.state != STATE_FAILED:
            raise WorkflowConflict("only a failed authoring job can be resumed")
        package = None if preliminary.operation == OP_SELECT else self._get(
            SiteAiPackage, preliminary.target_package_id, "package", lock=True)
        apex = self._binding_apex(preliminary)
        if apex is not None:
            self._require_apex_available(apex)
        if package is not None and self._unfinished(AuthoringWorkflow.target_package_id == package.id):
            raise WorkflowConflict("package has another unfinished authoring job")
        job = self._get(AuthoringWorkflow, job_id, "job", lock=True)
        if job.state != STATE_FAILED:
            raise WorkflowConflict("failed job changed while resuming")
        if package is not None and package.current_commit_oid != job.base_commit_oid:
            raise WorkflowConflict("package baseline changed since authoring started")
        if resume_validation:
            if package is None or job.candidate_commit_oid is None:
                raise WorkflowConflict("failed job has no submitted candidate to validate")
            job.state = STATE_VALIDATING
            job.resolution = None
            job.llm_job_id = None
            self.db.flush()
            return job_snapshot(job)
        job.state = STATE_QUEUED
        job.resolution = None
        job.llm_job_id = None
        job.validation_failures = None
        self.db.flush()
        LlmJobRepository(self.db).create(
            job, LlmJobPhase.DISCOVERY if job.operation == OP_SELECT else LlmJobPhase.AUTHORING,
        )
        return job_snapshot(job)

    def finish(
        self, job_id: int, *, state: str, token: ClaimToken | None = None,
        reason: str | None = None, llm_completed: bool = False,
    ) -> JobSnapshot:
        if state not in {STATE_FAILED, STATE_CANCELLED}:
            raise WorkflowInvariantError("invalid authoring outcome")
        job = self._get(AuthoringWorkflow, job_id, "job", lock=True)
        if job.state in TERMINAL_JOB_STATES or job.state == state:
            return job_snapshot(job)
        if token is not None:
            self._require_claim(job, token)
        elif job.state == STATE_PUBLISHING:
            raise WorkflowConflict("activation is already publishing")
        if llm_completed:
            self.consume_llm(token)
        if reason is not None:
            job.resolution = normalize_instruction(reason)
        self._finish(job, state)
        self.db.flush()
        return job_snapshot(job)

    def _finish(self, job: AuthoringWorkflow, state: str) -> None:
        if job.llm_job_id is not None:
            execution = self.db.get(LlmJob, job.llm_job_id)
            if execution.state not in TERMINAL_LLM_JOB_STATES:
                LlmJobRepository(self.db).finish(execution.id,
                    LlmJobState.FAILED if state == STATE_FAILED else LlmJobState.CANCELLED)
            job.llm_job_id = None
        # Unresolved runtime faults belong to the package and survive cancellation.
        job.state = state
        job.wait_for_apex_id = None
        job.activation_expected_current_package_id = None
        job.activation_expected_current_commit_oid = None

    def activate(
        self, job_id: int, claim_epoch: int, *, package_id: int, commit_oid: str,
        frontend_name: str | None,
    ) -> JobSnapshot:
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
            raise WorkflowConflict("activation source differs from validated commit")
        predecessor = package.current_commit_oid
        if (
            predecessor != job.activation_expected_current_commit_oid
            or (apex is not None and apex.site_ai_package_id != job.activation_expected_current_package_id)
        ):
            raise WorkflowConflict("activation baseline changed")
        package.current_commit_oid = commit_oid
        package.frontend_registered_name = frontend_name
        package.runtime_paused = False
        if apex is not None:
            self._rebind(apex, package_id)
        skipped = self._apply_apex_bindings(job)
        self._finish(job, STATE_SUCCEEDED)
        if skipped:
            job.resolution = "\n".join(filter(None, (job.resolution, "Skipped apex bindings: " + "; ".join(skipped))))
        self.db.flush()
        return job_snapshot(job)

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
        row = self._get(AuthoringWorkflow, token.job_id, "job", lock=True)
        self._require_claim(row, token)
        if row.state not in states:
            raise WorkflowConflict("job state changed")
        return row

    @staticmethod
    def _require_claim(job: AuthoringWorkflow, token: ClaimToken) -> None:
        if job.claim_epoch != token.epoch:
            raise WorkflowConflict("job claim changed")

    def _binding_apex(self, job: JobSnapshot) -> ApexDomain | None:
        return None if job.operation == OP_REPAIR else self._get(
            ApexDomain, job.apex_domain_id, "apex", lock=True,
        )

    @staticmethod
    def _apex_scope(apex_id: int):
        return (AuthoringWorkflow.apex_domain_id == apex_id) & (AuthoringWorkflow.operation != OP_REPAIR)

    def _apex_workflow(self, apex_id: int) -> bool:
        return self._unfinished(self._apex_scope(apex_id))

    def _unfinished(self, predicate: Any) -> bool:
        return (
            self.db.scalar(
                select(AuthoringWorkflow.id)
                .where(predicate, AuthoringWorkflow.state.in_(ACTIVE_JOB_STATES))
                .limit(1)
            )
            is not None
        )

    def _require_apex_available(self, apex: ApexDomain) -> None:
        if self.db.get(ApexBlacklistEntry, apex.id) is not None:
            raise WorkflowConflict("apex is blacklisted; remove it from the blacklist first")
        if self._apex_workflow(apex.id):
            raise WorkflowConflict("apex already has an unfinished workflow")
