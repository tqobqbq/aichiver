"""One authoring workflow over exact commits and the shared PackageRuntime."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any

from migagent import (
    Done,
    FlowContext,
    PersistedStep,
    RunDeferred,
    TaskStateError,
    Wait,
    WorkflowRun,
)
from migagent.dispatch import HostedDispatcher, TurnCancellation
from migagent.sqlalchemy import HostedRuntime, RowWorkflowStore

from aichiver.authoring.execution_jobs import LlmJobRepository, QueuedJob
from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    default_execution_policy,
)
from aichiver.authoring.feedback import SCRIPT_FAILURES, validation_feedback
from aichiver.authoring.generation.terminal import DiscoveryEnvelope
from aichiver.authoring.job_models import (
    CoordinationCommitOutcomeUnknown,
    PublicationOutcomeUnknown,
    RepeatedValidationFailure,
    SessionScope,
)
from aichiver.authoring.llm import LLMError
from aichiver.authoring.notifications import AuthoringChanges, subscribe
from aichiver.authoring.state import (
    ACTIVE_JOB_STATES,
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    STATE_CANCELLED,
    STATE_CANCELLING,
    STATE_FAILED,
    STATE_PUBLISHING,
    STATE_QUEUED,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    STATE_WAITING_DEPENDENCY,
    STOPPED_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    PackageWriterBusy,
    WorkflowConflict,
    WorkflowNotFound,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.authoring.workflow_graph import build_authoring_workflow
from aichiver.authoring.workflow_store import TASKS, flow_id_for_job
from aichiver.db.models import SiteAiPackage
from aichiver.infra.durable_fs import remove_tree
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import HostProcessingError, PackageDraining
from aichiver.packages.deletion import delete_package_facts
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import package_lock
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from aichiver.authoring.service import AuthoringService

_LOG = logging.getLogger(__name__)
_REPAIR_COOLDOWN_WINDOW_SECONDS = 7200.0
_REPAIR_COOLDOWN_BASE_SECONDS = 600.0
_REPAIR_COOLDOWN_MAX_SECONDS = 3600.0


class WorkflowService(HostedDispatcher[QueuedJob]):
    """Bind the host's authoring decisions and SQL queue to the shared dispatcher."""

    worker_lane = "authoring"
    control_lane = "publication"
    ignored_errors = (WorkflowConflict, WorkflowNotFound)
    fatal_errors = (CoordinatorLeadershipUnavailable,)
    closed_error = WorkflowConflict

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        package_runtime: PackageRuntime,
        workspaces: CandidateWorkspaceStore,
        repository: PackageRepository,
        exports: CommitExportStore,
        frontend_storage: FrontendReleaseStorage,
        generator: AuthoringService,
        execution_policy: Callable[[], ExecutionPolicy] = default_execution_policy,
        candidate_validator: Callable,
        queue_capacity: int = 128,
        queue_low_watermark: int = 32,
        sweep_batch_size: int = 256,
        repair_cooldown_base_seconds: float = _REPAIR_COOLDOWN_BASE_SECONDS,
    ) -> None:
        self.session_scope = session_scope
        self.package_runtime = package_runtime
        self.workspaces = workspaces
        self.repository = repository
        self.exports = exports
        self.frontend_storage = frontend_storage
        self.generator = generator
        self.execution_policy = execution_policy
        self.candidate_validator = candidate_validator
        self._drains: dict[int, tuple[int, AbstractContextManager[None]]] = {}
        self._selections: dict[int, DiscoveryEnvelope] = {}
        self._package_operations: dict[int, RLock] = {}
        self._changes = AuthoringChanges()
        self._policy_document: dict | None = None
        self._repair_cooldown_base = float(repair_cooldown_base_seconds)
        self._recent_auto_repairs: dict[int, deque[tuple[int, float]]] = {}
        self.workflow_store = RowWorkflowStore(session_scope, TASKS)
        self.workflow = build_authoring_workflow(self)
        runner = getattr(getattr(generator, "executor", None), "runner", None)
        self.engine = HostedRuntime(
            self.workflow_store, runner, definitions=[self.workflow], control=self._task_control,
            resume_step=self._resume_step, replacement=self._replacement,
            cancel=self.cancel, update_wait=self.update_waiting_run,
        )
        super().__init__(
            runner=runner, queue_capacity=queue_capacity, queue_low_watermark=queue_low_watermark,
            sweep_batch_size=sweep_batch_size,
        )
        with self.session_scope() as db:
            self._unsubscribe = subscribe(db.get_bind().engine, self._on_changes)

    def workflow_topology(self) -> dict[str, Any]:
        return self.workflow.describe()

    def get_workflow_run(self, job_id: int) -> WorkflowRun | None:
        return self.workflow_store.get_or_none(flow_id_for_job(job_id))

    @contextmanager
    def _task_control(self, job_id: int, action: str):
        try:
            with self._control(), self._job_guard(job_id, nowait=action == "update"), self._transaction() as store:
                yield store.db
        except WorkflowConflict as exc:
            raise TaskStateError(str(exc)) from exc

    def _resume_step(self, db: Session, task: WorkflowRun) -> str:
        store = AuthoringJobRepository(db)
        job_id = task.context["job_id"]
        job = store.get_job(job_id)
        validate = (
            task.current_step in {"validate", "publish"} and job.candidate_commit_oid is not None
            and not self.workspaces.recovery_available(job_id)
        )
        resumed = store.resume_failed(job_id, resume_validation=validate)
        if resumed.state == STATE_VALIDATING:
            return "validate"
        return "discovery" if resumed.operation == OP_SELECT else "generate"

    @staticmethod
    def _replacement(db: Session, task: WorkflowRun) -> int:
        store = AuthoringJobRepository(db)
        job = store.get_job(task.context["job_id"])
        if job.operation == OP_REPAIR:
            return store.begin_repair(
                job.apex_domain_id, job.target_package_id, instruction=job.instruction, runtime_error=job.runtime_error,
            ).job_id
        return store.begin_apex_workflow(job.apex_domain_id, instruction=job.instruction).job_id

    @contextmanager
    def _failure_scope(self, ctx: FlowContext, reason: str, exc: Exception | None):
        token = ctx.runtime["token"]
        if isinstance(exc, LLMError) and exc.retryable and ctx.step_name != "discovery":
            self.workspaces.mark_recovery(token.job_id)
        with self._step_transaction() as store:
            if store.lock_job(token.job_id).state == STATE_CANCELLING:
                raise WorkflowConflict("authoring cancellation in progress")
            store.finish(
                token.job_id, state=STATE_FAILED, token=token, reason=reason[:2000], llm_completed=exc is None,
            )
            yield

    def run_once(self, job_id: int, *, deadline_monotonic: float | None = None) -> bool:
        """Synchronously advance one job, sharing capacity with resident dispatch."""
        with self._control():
            with self._reconciling:
                self._initialize()
            advanced = False
            publishing = self._read(lambda store: store.get_job(job_id)).state == STATE_PUBLISHING
            while self._run_once(job_id, deadline_monotonic):
                advanced = True
                job = self._read(lambda store: store.get_job(job_id))
                if self._closed or publishing or job.state in STOPPED_JOB_STATES or job.state in {
                    STATE_QUEUED, STATE_PUBLISHING, STATE_WAITING_DEPENDENCY,
                }:
                    break
            return advanced

    def _turn(self, job_id: int) -> tuple[str, int | None, int] | None:
        job = self._read(lambda store: store.get_job(job_id))
        if job.state == STATE_WAITING_DEPENDENCY:
            self._write(lambda store: store.wake_dependencies(job_id))
            job = self._read(lambda store: store.get_job(job_id))
            if job.state == STATE_WAITING_DEPENDENCY:
                return None
        return self._lane(job), job.llm_job_id, self.execution_policy().authoring_concurrency

    def _execute_turn(
        self, job_id: int, lane: str, deadline: float | None, cancellation: TurnCancellation,
    ) -> bool:
        job = self._read(lambda store: store.get_job(job_id))
        if lane != self._lane(job):
            return False
        return self._advance(job_id, deadline, cancellation)

    def _retire(self, job_id: int, cancelled: bool):
        try:
            if cancelled and self._read(lambda store: store.get_job(job_id)).state == STATE_CANCELLING:
                return self._finish_cancel(job_id)
        finally:
            self._write(lambda store: LlmJobRepository(store.db).release(job_id))

    def _interrupt(self, job_id: int) -> None:
        self.generator.cancel(job_id)

    @contextmanager
    def _package_guard(self, package_id: int | None):
        if package_id is None:
            yield
            return
        with self._running_lock:
            lock = self._package_operations.setdefault(package_id, RLock())
        # This is separate from the export/cache lock: draining accepted calls
        # must leave those calls free to materialize their immutable source.
        with lock:
            yield

    @staticmethod
    def _lane(job: JobSnapshot) -> str:
        if job.state in STOPPED_JOB_STATES or job.state in {STATE_PUBLISHING, STATE_CANCELLING}:
            return "publication"
        return "authoring" if job.llm_job_id is not None else "publication"

    def _advance(self, job_id: int, deadline: float | None, cancellation: TurnCancellation) -> bool:
        self._require_open()
        job = self._read(lambda store: store.get_job(job_id))
        if job.state == STATE_CANCELLING:
            cancellation.set()
            return False
        if job.state == STATE_WAITING_DEPENDENCY:
            return False
        if job.state in STOPPED_JOB_STATES:
            self._cleanup_stopped(job)
            return False
        self._check_deadline(deadline)
        token, job = self._write(lambda store: store.take_claim(job_id))
        try:
            if job.llm_job_id is not None and self._lane(job) == "authoring":
                self._write(lambda store: LlmJobRepository(store.db).start(job.llm_job_id))
            flow = self.engine.wake(flow_id_for_job(job.job_id))
            stop_before = (
                {"generate"}
                if flow.current_step in {"discovery", "publish"}
                else {"publish"}
            )
            self.engine.advance(
                flow.id,
                max_steps=10,
                stop_before=stop_before,
                cancel_event=cancellation,
                runtime_context={
                    "token": token,
                    "deadline": deadline,
                    "propagate_code_errors": True,
                },
            )
        except RunDeferred as deferred:
            with self._running_lock:
                self._retry_waits[job_id] = (deferred.next_run_at, deferred.waiting_upstream)
            return False
        except (CoordinationCommitOutcomeUnknown, PublicationOutcomeUnknown, CoordinatorLeadershipUnavailable):
            raise
        except (PackageDraining, PackageWriterBusy) as exc:
            # Another job owns this package. Keep the durable job resumable;
            # contention is not an authoring failure.
            with self._running_lock:
                selected = self._selections.get(job_id)
                self._blocked[job_id] = job.target_package_id if selected is None else selected.package_id
            self.engine.park(flow_id_for_job(job_id), reason=str(exc))
            return False
        except Exception:
            if cancellation.stopped():
                return True
            self._cleanup_stopped(self._read(lambda store: store.get_job(job_id)))
            raise
        self._cleanup_stopped(self._read(lambda store: store.get_job(job_id)))
        return True

    def _cleanup_stopped(self, job: JobSnapshot) -> None:
        if job.state in STOPPED_JOB_STATES:
            recover = job.state == STATE_FAILED and self.workspaces.recovery_available(job.job_id)
            self._cleanup_job(job, discard_workspace=not recover)
            self._release_drain(job.job_id)

    def _source(self, package_id: int, commit: str | None) -> Path | None:
        if commit is not None:
            return self.exports.materialize(package_id=package_id, commit_oid=commit).source
        return self.workspaces.layout.default_package_root if package_id == 0 else None

    def _publish(
        self, ctx: FlowContext, job: JobSnapshot, token: ClaimToken, deadline: float | None,
    ) -> PersistedStep | RepeatedValidationFailure:
        package_id, commit = job.target_package_id, job.candidate_commit_oid
        with self._package_guard(package_id):
            self._hold_job_drain(job)
            with package_lock(package_id):
                snapshot = self.exports.materialize(package_id=package_id, commit_oid=commit)
                self.repository.retain_revision(package_id, commit)
                registration = read_frontend_registration(snapshot.source)
                if registration is not None:
                    self.frontend_storage.materialize(
                        package_id=package_id, source_root=snapshot.source,
                        registration=registration, package_revision=commit,
                    )

                def activate(db: Session) -> None:
                    nonlocal published
                    activated = AuthoringJobRepository(db).activate(
                        job.job_id, token.epoch, package_id=package_id, commit_oid=commit,
                        frontend_name=None if registration is None else registration.name,
                    )
                    try:
                        with self.workflow_store.in_transaction(db):
                            published = ctx.persist(Done(reason=activated.resolution or "published"))
                    except Exception as exc:
                        raise HostProcessingError(f"could not save the publication checkpoint: {exc}") from exc

                published = None
                try:
                    self.package_runtime.prepare(
                        snapshot, before_commit=activate, deadline_monotonic=deadline,
                    )
                except Exception as failure:
                    # The one-shot process has exited. Locking the job waits for a
                    # COMMIT already in flight before classifying its specific fact.
                    try:
                        observed = self._read(lambda store: store.lock_job(job.job_id))
                    except Exception as read_error:
                        raise PublicationOutcomeUnknown("activation COMMIT outcome cannot be read") from read_error
                    if observed.state == STATE_SUCCEEDED and observed.candidate_commit_oid == commit:
                        return PersistedStep(self.engine.get(ctx.flow_id))
                    if (
                        observed.state != STATE_PUBLISHING
                        or observed.candidate_commit_oid != commit
                        or observed.claim_epoch != token.epoch
                    ):
                        raise PublicationOutcomeUnknown(
                            "activation facts no longer match the validated candidate"
                        ) from failure
                    try:
                        self._cleanup_frontend(package_id)
                    except Exception:
                        _LOG.exception("rolled-back activation left frontend cache garbage")
                    # A definite rollback can be repaired, but the changed candidate
                    # must pass validation again.
                    if not isinstance(failure, SCRIPT_FAILURES):
                        raise
                    feedback = validation_feedback(failure, snapshot.source)
                    record = feedback.failure_key(["activation", commit])
                    if record in (observed.validation_failures or ()):
                        return RepeatedValidationFailure(feedback)
                    with self._step_transaction() as store:
                        store.rollback_activation(token, str(feedback), record)
                        return ctx.persist(Wait(next_step="generate", reason=str(feedback)))
                if published is None:
                    raise PublicationOutcomeUnknown("prepare did not run the activation transaction")
                return published

    def blacklist_apex(self, apex_domain_id: int) -> dict[str, object]:
        """Use normal cancellation before changing an apex's routing facts."""
        with self._control():
            jobs = self._read(lambda store: tuple(
                job.job_id for job in store.list_jobs(states=ACTIVE_JOB_STATES)
                if job.apex_domain_id == apex_domain_id and job.operation != OP_REPAIR
            ))
            for job_id in jobs:
                self.cancel(job_id)
            def apply(store):
                apex = store.blacklist_apex(apex_domain_id)
                return {"id": apex.id, "apex_hostname": apex.apex_hostname,
                        "blacklisted": True, "site_ai_package_id": apex.site_ai_package_id,
                        "pending_site_ai_package_id": None, "site_ai_package_waiting": False}
            return self._write(apply)

    def update_waiting_run(self, job_id: int, run_id: str, **updates: Any) -> dict[str, Any]:
        """Apply migagent's task edit and readmit a parked workflow to its normal queue."""
        with self._control(), self._job_guard(job_id, nowait=True):
            flow = self.get_workflow_run(job_id)
            if flow is None or flow.state != "waiting" or flow.pending_run_id != run_id:
                raise TaskStateError("该调用未在工作流中等待重试")
            checkpoint = self.engine.runner.update_run(run_id, **updates)
            if checkpoint["state"] == "retry_wait" and checkpoint["next_run_at"] is None:
                with self._running_lock:
                    self._retry_waits.pop(job_id, None)
                    self._on_changes(AuthoringChanges(workflows={job_id}))
            return checkpoint

    def _check_cancel_target(self, job_id: int, run_id: str) -> None:
        runner = self.engine.runner
        checkpoint = runner.get_run(run_id)
        if checkpoint is None:
            raise KeyError(run_id)
        metadata = checkpoint["request"]["metadata"]
        if metadata.get("job_id") == job_id and checkpoint.get("result") is None:
            flow = self.get_workflow_run(job_id)
            if runner.is_active(run_id) or (flow and flow.pending_run_id == run_id):
                return
            job = self._read(lambda store: store.get_job(job_id))
            if job.llm_job_id is not None and job.llm_job_id == metadata.get("llm_job_id"):
                return
        raise TaskStateError("该调用已结束或已被工作流替换")

    def cancel(self, job_id: int, *, run_id: str | None = None) -> JobSnapshot:
        with self._control():
            with self._cancellation_target(job_id) as running:
                if run_id is not None:
                    self._check_cancel_target(job_id, run_id)
                if running is None:
                    return self._finish_cancel(job_id)[0]
                result = self._write(lambda store: store.request_cancel(job_id))
                if result.state == STATE_CANCELLING:
                    running.cancellation.set()
                    self._interrupt(job_id)
            settled = running.finished.result()
            with self._job_guard(job_id):
                if settled is None:
                    return self._finish_cancel(job_id)[0]
                result, cleaned = settled
                if not cleaned:
                    self._cleanup_job(result)
                return result

    def _finish_cancel(self, job_id: int) -> tuple[JobSnapshot, bool]:
        fid = flow_id_for_job(job_id)
        def cancel(store):
            result = store.finish(job_id, state=STATE_CANCELLED)
            if result.state != STATE_CANCELLED:
                return result
            self.engine.settle_cancel(store.db, fid)
            return result

        result = self._write(cancel)
        if result.state != STATE_CANCELLED:
            return result, False
        cleaned = self._cleanup_job(result)
        self._release_drain(job_id)
        return result, cleaned

    def delete_package(self, package_id: int) -> dict[str, object]:
        with self._control(), self._package_guard(package_id):
            try:
                with self.package_runtime.drain(package_id):
                    jobs: tuple[int, ...] = ()

                    def remove(store: AuthoringJobRepository) -> None:
                        nonlocal jobs
                        jobs = delete_package_facts(store.db, package_id)

                    try:
                        self._write(remove)
                    except CoordinationCommitOutcomeUnknown:
                        with self.session_scope() as db:
                            if db.get(SiteAiPackage, package_id) is not None:
                                raise
                    try:
                        with package_lock(package_id):
                            for job_id in jobs:
                                self.repository.delete_refs(ref for ref, _ in self.repository.job_claim_refs(job_id))
                                self.workspaces.discard_job(job_id)
                            self.frontend_storage.discard_package(package_id)
                            self.exports.discard_package(package_id)
                            remove_tree(self.exports.layout.resources / str(package_id))
                            self.repository.delete_refs(ref for ref, _ in self.repository.revision_refs(package_id))
                    except Exception:
                        _LOG.exception("deleted package %s has cache garbage awaiting maintenance", package_id)
                    return {"package_id": package_id, "deleted": True}
            except PackageDraining as exc:
                raise WorkflowConflict("package has an unfinished authoring update") from exc
            finally:
                self._on_changes(AuthoringChanges(packages={package_id}))

    def _on_changes(self, changes: AuthoringChanges) -> None:
        # SQLAlchemy calls this after COMMIT. Never perform DB work in this callback.
        for job_id in changes.cancelled_failures:
            try:
                self.workspaces.discard_job(job_id)
            except Exception:
                _LOG.exception("cancelled workspace %s left for maintenance", job_id)
        with self._running_lock:
            self._changes.merge(changes)
            self._wake.set()

    def _record_auto_repair_completion(self, package_id: int, workflow_id: int, now: float) -> None:
        history = self._recent_auto_repairs.setdefault(package_id, deque())
        cutoff = now - _REPAIR_COOLDOWN_WINDOW_SECONDS
        while history and history[0][1] < cutoff:
            history.popleft()
        if not any(existing == workflow_id for existing, _ in history):
            history.append((workflow_id, now))

    def _auto_repair_ready_at(self, package_id: int, now: float) -> float | None:
        if self._repair_cooldown_base <= 0:
            return None
        history = self._recent_auto_repairs.get(package_id)
        if not history:
            return None
        cutoff = now - _REPAIR_COOLDOWN_WINDOW_SECONDS
        while history and history[0][1] < cutoff:
            history.popleft()
        if not history:
            del self._recent_auto_repairs[package_id]
            return None
        delay = min(_REPAIR_COOLDOWN_MAX_SECONDS, self._repair_cooldown_base * (2.0 ** (len(history) - 1)))
        ready_at = history[-1][1] + delay
        return ready_at if ready_at > now else None

    def _ready_at(self, item: QueuedJob, now: float) -> float | None:
        if item.is_auto_repair and item.target_package_id not in (None, 0):
            return self._auto_repair_ready_at(item.target_package_id, now)
        return None

    def _recover(self, active: set[int]) -> None:
        self._write(lambda store: LlmJobRepository(store.db).recover(active))
        self._write(lambda store: store.wake_dependencies())
        jobs = self._read(lambda store: store.list_jobs(states=(
            STATE_VALIDATING, STATE_PUBLISHING, STATE_CANCELLING,
        )))
        self._on_changes(AuthoringChanges(workflows={job.job_id for job in jobs}))

    def _refresh(self) -> int:
        policy = self.execution_policy()
        with self._running_lock:
            changes, self._changes = self._changes, AuthoringChanges()
            changes.workflows.update(self._dirty)
            self._dirty.clear()
        try:
            self._apply_changes(changes, policy)
            return policy.authoring_concurrency
        except Exception:
            # There is no periodic rescan to recover a consumed notification.
            self._on_changes(changes)
            raise

    def _apply_changes(self, changes: AuthoringChanges, policy: ExecutionPolicy) -> None:
        document = policy.model_dump()
        changes.policy |= self._policy_document is not None and self._policy_document != document
        self._policy_document = document
        changes.workflows.update(self._due_retries(
            changes.policy, lambda: self.engine.runner.capacity.blocked_upstreams(policy.configuration)[0],
        ))
        jobs = self._read(lambda store: store.list_jobs(identities=changes.workflows)) if changes.workflows else ()
        for job in jobs:
            if job.state in STOPPED_JOB_STATES:
                if (
                    job.state == STATE_SUCCEEDED
                    and job.operation == OP_REPAIR
                    and job.runtime_error is not None
                    and job.target_package_id not in (None, 0)
                ):
                    with self._running_lock:
                        self._record_auto_repair_completion(job.target_package_id, job.job_id, time.monotonic())
                with self._running_lock:
                    self._deferred.pop(job.job_id, None)
                    self._retry_waits.pop(job.job_id, None)
                if job.apex_domain_id is not None:
                    changes.apexes.add(job.apex_domain_id)
                if job.target_package_id is not None:
                    changes.packages.add(job.target_package_id)
            if job.llm_job_id is not None:
                changes.jobs.add(job.llm_job_id)
            with self._running_lock:
                self._control_pending.pop(job.job_id, None)
                if job.state in STOPPED_JOB_STATES and job.job_id not in self._drains:
                    continue
                if self._lane(job) == "publication" and job.state != STATE_WAITING_DEPENDENCY:
                    self._control_pending[job.job_id] = (
                        0 if job.state == STATE_CANCELLING or job.state in STOPPED_JOB_STATES else
                        1 if job.state == STATE_PUBLISHING else 2)
        if changes.apexes or changes.packages:
            self._write(lambda store: store.wake_dependencies(apex_ids=changes.apexes, package_ids=changes.packages))
        with self._running_lock:
            awakened = {identity for identity, package in self._blocked.items() if package in changes.packages}
            for identity in awakened:
                del self._blocked[identity]
            if awakened:
                self._sweep_needed = True
        queued = self._read(lambda store: LlmJobRepository(store.db).queued(changes.jobs))
        self._refresh_queue(changes.jobs, queued)

    def _queued_tail(self) -> int | None:
        return self._read(lambda store: LlmJobRepository(store.db).queued_tail())

    def _page(self, after: int, tail: int, limit: int) -> tuple[QueuedJob, ...]:
        return self._read(lambda store: LlmJobRepository(store.db).page(after, tail, limit))

    def resumable(self, job: JobSnapshot) -> bool:
        if job.state != STATE_FAILED:
            return False
        return job.target_package_id is None or self._read(
            lambda store: store.current_commit(job.target_package_id)
        ) == job.base_commit_oid

    def resume_failed(self, job_id: int, *, profile_id: str | None = None) -> JobSnapshot:
        try:
            routing = {"profile_id": profile_id} if profile_id is not None else {}
            self.engine.resume(flow_id_for_job(job_id), **routing)
        except TaskStateError as exc:
            raise WorkflowConflict(str(exc)) from exc
        return self._read(lambda store: store.get_job(job_id))

    def close(self) -> None:
        super().close()
        # Leadership remains held by AppResources until every worker and
        # admitted control transaction has stopped using these resources.
        with self._running_lock:
            drains = tuple(self._drains)
        for job_id in drains:
            self._release_drain(job_id)
        self._unsubscribe()

    def _hold_job_drain(self, job: JobSnapshot) -> None:
        if job.target_package_id is not None and job.operation != OP_CREATE:
            self._hold_drain(job.job_id, job.target_package_id)

    def _hold_drain(self, job_id: int, package_id: int) -> None:
        with self._running_lock:
            if job_id in self._drains:
                return
            running = self._running.get(job_id)
            authoring = running is not None and running.lane != "publication"
        def release_capacity() -> None:
            if authoring:
                with self._idle:
                    running.lane = "waiting"
                    self._idle.notify_all()

        manager = self.package_runtime.drain(package_id, on_wait=release_capacity)
        manager.__enter__()
        with self._idle:
            self._drains[job_id] = (package_id, manager)
            if authoring and running.lane == "waiting":
                while not self._has_capacity("authoring", self.execution_policy().authoring_concurrency):
                    if self._closed or running.cancellation.is_set():
                        raise WorkflowConflict("authoring stopped while waiting for capacity")
                    self._idle.wait(0.5)
                running.lane = "authoring"

    def _release_drain(self, job_id: int) -> None:
        with self._running_lock:
            value = self._drains.pop(job_id, None)
        if value is not None:
            value[1].__exit__(None, None, None)
            self._on_changes(AuthoringChanges(packages={value[0]}))

    def _cleanup_job(self, job: JobSnapshot, *, discard_workspace: bool = True) -> bool:
        self._selections.pop(job.job_id, None)
        try:
            with self._package_guard(job.target_package_id):
                if job.target_package_id is not None:
                    self._cleanup_frontend(job.target_package_id)
                    if job.candidate_commit_oid is not None:
                        # Conversation history can inspect failed candidates
                        # after claim workspaces and temporary refs are reclaimed.
                        self.repository.retain_revision(job.target_package_id, job.candidate_commit_oid)
                self.repository.delete_refs(ref for ref, _ in self.repository.job_claim_refs(job.job_id))
                if discard_workspace:
                    self.workspaces.discard_job(job.job_id)
            return True
        except Exception:
            _LOG.exception("finished authoring job %s has cache garbage", job.job_id)
            return False

    def _cleanup_frontend(self, package_id: int) -> None:
        # Read the committed current fact, including an inactive current kept
        # for failed or cancelled updates, and drop every other materialized revision.
        with package_lock(package_id):
            with self.session_scope() as db:
                package = db.get(SiteAiPackage, package_id)
                current = None if package is None else package.current_commit_oid
                if package_id == 0 and current is None:
                    current = PACKAGE_ZERO_REVISION
                elif package is not None and package.frontend_registered_name is None:
                    current = None
            for revision in self.frontend_storage.revisions(package_id):
                if revision != current:
                    self.frontend_storage.discard(package_id, revision)

    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("authoring operation deadline expired")

    def _read(self, operation: Callable[[AuthoringJobRepository], Any]) -> Any:
        with self.session_scope() as db:
            return operation(AuthoringJobRepository(db))

    def _write(self, operation: Callable[[AuthoringJobRepository], Any]) -> Any:
        with self._transaction() as store:
            return operation(store)

    @contextmanager
    def _step_transaction(self):
        with self._transaction() as store, self.workflow_store.in_transaction(store.db):
            yield store

    @contextmanager
    def _transaction(self):
        committing = False
        try:
            with self.session_scope() as db:
                yield AuthoringJobRepository(db)
                committing = True
                db.commit()
        except Exception as exc:
            if committing:
                raise CoordinationCommitOutcomeUnknown(
                    "coordination COMMIT outcome must be read from its durable job fact"
                ) from exc
            raise


__all__ = ["WorkflowService"]
