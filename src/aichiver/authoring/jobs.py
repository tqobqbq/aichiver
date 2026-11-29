"""One authoring workflow over exact commits and the shared PackageRuntime."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import Condition, Event, Lock, RLock, Thread
from typing import TYPE_CHECKING, Any

from migagent import (
    Done,
    HumanRevisionConflict,
    Next,
    RunAwaitingHuman,
    RunDeferred,
    WorkflowEngine,
    WorkflowRun,
)

from aichiver.authoring.execution_jobs import LlmJobRepository, QueuedJob
from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    default_execution_policy,
)
from aichiver.authoring.feedback import validation_feedback
from aichiver.authoring.generation.terminal import (
    DiscoveryEnvelope,
    ReviewEnvelope,
)
from aichiver.authoring.job_models import (
    CoordinationCommitOutcomeUnknown,
    PublicationOutcomeUnknown,
    SessionScope,
)
from aichiver.authoring.llm import LLMError
from aichiver.authoring.notifications import AuthoringChanges, subscribe
from aichiver.authoring.queue import LlmQueue
from aichiver.authoring.state import (
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    STATE_AWAITING_HUMAN,
    STATE_AWAITING_REVIEW,
    STATE_CANCELLED,
    STATE_CANCELLING,
    STATE_FAILED,
    STATE_PUBLISHING,
    STATE_QUEUED,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    STATE_WAITING_DEPENDENCY,
    TERMINAL_JOB_STATES,
    UNFINISHED_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    PackageWriterBusy,
    WorkflowConflict,
    WorkflowNotFound,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.authoring.workflow_graph import (
    build_authoring_workflow,
    builtin_review,
)
from aichiver.authoring.workflow_store import PostgresWorkflowStore, flow_id_for_job
from aichiver.db.enums import LlmJobPhase
from aichiver.db.models import SiteAiPackage
from aichiver.infra.durable_fs import remove_tree
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import PackageDraining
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


class _Cancellation(Event):
    """Publish a durable cancellation fence and its signal together."""

    def __init__(self) -> None:
        super().__init__()
        self.fence = Lock()


@dataclass
class _Running:
    job_id: int
    lane: str
    cancellation: _Cancellation = field(default_factory=_Cancellation)
    finished: Future[tuple[JobSnapshot, bool] | None] = field(default_factory=lambda: Future())
    review_identity: tuple[str | None, int] | None = None


_TURN_POLICY: ContextVar[ExecutionPolicy | None] = ContextVar("aichiver_turn_policy", default=None)


class WorkflowService:
    """Own long authoring work while the repository owns durable transitions."""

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
        self._closed = False
        self._running_lock = RLock()
        self._idle = Condition(self._running_lock)
        self._running: dict[int, _Running] = {}
        self._job_locks: dict[int, RLock] = {}
        self._package_operations: dict[int, RLock] = {}
        self._controls = 0
        self._threads: set[Thread] = set()
        self._reconciling = Lock()
        self._fatal: BaseException | None = None
        self._queue = LlmQueue(queue_capacity, queue_low_watermark)
        if sweep_batch_size <= 0:
            raise ValueError("sweep batch size must be positive")
        self._sweep_batch_size = sweep_batch_size
        self._changes = AuthoringChanges()
        self._wake = Event()
        self._initialized = False
        self._policy_document: dict | None = None
        self._sweep_needed = True
        self._sweep_incomplete = False
        self._backlog = False
        self._control_pending: dict[int, int] = {}
        self._blocked: dict[int, int | None] = {}
        self._repair_cooldown_base = float(repair_cooldown_base_seconds)
        self._recent_auto_repairs: dict[int, deque[tuple[int, float]]] = {}
        self._deferred_repairs: dict[int, tuple[QueuedJob, float]] = {}
        self._retry_waits: dict[int, tuple[float, str | None]] = {}
        self.workflow_store = PostgresWorkflowStore(session_scope)
        self.workflow = build_authoring_workflow(self)
        runner = getattr(getattr(generator, "executor", None), "runner", None)
        self.engine = WorkflowEngine(self.workflow, runner, self.workflow_store)
        if runner is not None:
            runner.capacity.add_listener(self._on_capacity_change)
        with self.session_scope() as db:
            self._unsubscribe = subscribe(db.get_bind().engine, self._on_changes)

    def workflow_topology(self) -> dict[str, Any]:
        return self.workflow.describe()

    def get_workflow_run(self, job_id: int) -> WorkflowRun | None:
        return self.workflow_store.get_or_none(flow_id_for_job(job_id))

    @staticmethod
    def _step_for_job(job: JobSnapshot) -> str:
        if job.state == STATE_PUBLISHING:
            return "publish"
        if job.state == STATE_AWAITING_REVIEW:
            return "review"
        if job.state == STATE_VALIDATING:
            return "validate"
        if job.operation == OP_SELECT:
            return "discovery"
        return "generate"

    def _ensure_flow(self, job: JobSnapshot, policy: ExecutionPolicy | None = None) -> WorkflowRun:
        fid = flow_id_for_job(job.job_id)
        step = self._step_for_job(job)
        existing = self.workflow_store.get_or_none(fid)
        cwd = str(self.workspaces.layout.state_root)
        if existing is None:
            return self.engine.start(
                cwd=cwd,
                context={"job_id": job.job_id, "conversation_id": job.conversation_id},
                resource_key=None if job.target_package_id is None else f"package:{job.target_package_id}",
                flow_id=fid,
                entry_step=step,
                auto_advance=False,
            )
        if existing.state == "waiting":
            return self.engine.wake(fid, step=step)
        if existing.state == "awaiting_human":
            if step == "review" and self.automatic_review(job, policy):
                return self.engine.resume_from(fid, "review")
            if step != existing.current_step:
                return self.engine.resume_from(fid, step)
            return existing
        if existing.state in {"failed", "cancelled", "rejected", "succeeded"} and job.state not in TERMINAL_JOB_STATES:
            return self.engine.resume_from(fid, step)
        if existing.current_step != step:
            existing.current_step = step
            return self.workflow_store.save(existing)
        return existing

    def _review_gate(self, job: JobSnapshot, policy: ExecutionPolicy) -> WorkflowRun:
        flow = self._ensure_flow(job, policy)
        if flow.state == "awaiting_human" and flow.pending_run_id:
            return flow
        try:
            builtin_review(self, job, policy, "human")
        except RunAwaitingHuman as waiting:
            return self.engine.park_human(flow.id, "review", waiting)
        raise WorkflowConflict("candidate review is already settled")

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
                if self._closed or publishing or job.state in TERMINAL_JOB_STATES or job.state in {
                    STATE_QUEUED, STATE_PUBLISHING, STATE_WAITING_DEPENDENCY, STATE_AWAITING_HUMAN,
                }:
                    break
                if job.state == STATE_AWAITING_REVIEW and not self.automatic_review(job):
                    break
            return advanced

    def _run_once(self, job_id: int, deadline_monotonic: float | None) -> bool:
        owned = False
        while True:
            self._require_open()
            job = self._read(lambda store: store.get_job(job_id))
            if job.state == STATE_WAITING_DEPENDENCY:
                self._write(lambda store: store.wake_dependencies(job_id))
                job = self._read(lambda store: store.get_job(job_id))
                if job.state == STATE_WAITING_DEPENDENCY:
                    return False
            policy = self.execution_policy()
            lane = self._lane(job, policy)
            limit = policy.authoring_concurrency
            with self._idle:
                self._require_open()
                running = self._running.get(job_id)
                if running is not None:
                    break
                if self._has_capacity(lane, limit):
                    if job.llm_job_id is not None:
                        self._queue.discard(job.llm_job_id)
                    running = self._running[job_id] = _Running(job_id, lane)
                    owned = True
                    break
                remaining = self._remaining_wait(deadline_monotonic)
                self._idle.wait(0.5 if remaining is None else min(0.5, remaining))
        if not owned:
            # A concurrent caller owns this turn. Do not claim the same job's
            # workspace/session again after waiting for it to finish.
            try:
                running.finished.result(timeout=self._remaining_wait(deadline_monotonic))
            except TimeoutError as exc:
                raise TimeoutError("authoring operation deadline expired while waiting") from exc
            return False
        return self._execute(running, deadline_monotonic, policy)

    def _execute(
        self,
        running: _Running,
        deadline: float | None,
        policy: ExecutionPolicy | None = None,
    ) -> bool:
        job_id, cancellation = running.job_id, running.cancellation
        retired = False
        try:
            with self._job_guard(job_id, deadline):
                try:
                    if self._closed:
                        return False
                    job = self._read(lambda store: store.get_job(job_id))
                    active_policy = self.execution_policy() if policy is None else policy
                    if running.lane == "authoring" and self._lane(job, active_policy) != "authoring":
                        # Review can finish while admission waits for this
                        # job's guard. Redispatch changed work in its own lane.
                        return False
                    if running.lane == "publication":
                        if job.state == STATE_AWAITING_REVIEW and not self.automatic_review(job, active_policy):
                            # Restoring a manual-review drain must never turn
                            # into LLM work in the publication-only slot.
                            self._hold_job_drain(job)
                            self._review_gate(job, active_policy)
                            return False
                        if job.state not in TERMINAL_JOB_STATES and job.state not in {STATE_PUBLISHING, STATE_CANCELLING, STATE_VALIDATING, STATE_AWAITING_REVIEW}:
                            return False
                    policy_token = _TURN_POLICY.set(active_policy)
                    try:
                        return self._advance(job_id, deadline, cancellation)
                    finally:
                        _TURN_POLICY.reset(policy_token)
                finally:
                    try:
                        self._finish_run(running, settle_cancellation=True)
                    finally:
                        retired = True
        finally:
            if not retired:
                self._finish_run(running, settle_cancellation=False)

    def _finish_run(self, running: _Running, *, settle_cancellation: bool) -> None:
        settled = None
        # Cancellation checks this exact run identity under the same fence.
        # Retirement cannot race a canceller into signalling a previous turn.
        with running.cancellation.fence:
            try:
                if settle_cancellation and running.cancellation.is_set() and self._read(
                    lambda store: store.get_job(running.job_id)
                ).state == STATE_CANCELLING:
                    # All process scopes have exited before restoring the old
                    # package or removing its workspace.
                    settled = self._finish_cancel(running.job_id)
            finally:
                try:
                    self._write(lambda store: LlmJobRepository(store.db).release(running.job_id))
                    if running.lane in {"authoring", "waiting"}:
                        self._on_changes(AuthoringChanges(workflows={running.job_id}))
                finally:
                    with self._idle:
                        running.finished.set_result(settled)
                        del self._running[running.job_id]
                        self._wake.set()
                        self._idle.notify_all()

    @contextmanager
    def _job_guard(self, job_id: int, deadline: float | None = None):
        with self._running_lock:
            lock = self._job_locks.setdefault(job_id, RLock())
        timeout = self._remaining_wait(deadline)
        if not lock.acquire(timeout=-1 if timeout is None else timeout):
            raise TimeoutError("authoring operation deadline expired while waiting")
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def _control(self):
        """Track admitted operator work without holding a lock across I/O."""
        with self._idle:
            self._require_open()
            self._controls += 1
        try:
            yield
        finally:
            with self._idle:
                self._controls -= 1
                self._idle.notify_all()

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

    def _lane(self, job: JobSnapshot, policy: ExecutionPolicy | None = None) -> str:
        if job.state in TERMINAL_JOB_STATES or job.state in {STATE_PUBLISHING, STATE_CANCELLING, STATE_AWAITING_HUMAN}:
            return "publication"
        if job.state == STATE_AWAITING_REVIEW:
            policy = self.execution_policy() if policy is None else policy
            if not self.automatic_review(job, policy) or policy.review_is_skip():
                return "publication"
        return "authoring" if job.llm_job_id is not None else "publication"

    def _has_capacity(self, lane: str, authoring_limit: int) -> bool:
        return sum(run.lane == lane for run in self._running.values()) < (
            authoring_limit if lane == "authoring" else 1
        )

    @staticmethod
    def _remaining_wait(deadline: float | None) -> float | None:
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("authoring operation deadline expired while waiting")
        return remaining

    def _advance(self, job_id: int, deadline: float | None, cancellation: Event) -> bool:
        self._require_open()
        job = self._read(lambda store: store.get_job(job_id))
        if job.state == STATE_CANCELLING:
            cancellation.set()
            return False
        if job.state in {STATE_WAITING_DEPENDENCY, STATE_AWAITING_HUMAN}:
            return False
        if job.state in TERMINAL_JOB_STATES:
            self._cleanup_job(job, discard_workspace=not (
                job.state == STATE_FAILED and self.workspaces.recovery_available(job.job_id)
            ))
            self._release_drain(job_id)
            return False
        active_policy = _TURN_POLICY.get() or self.execution_policy()
        if job.state == STATE_AWAITING_REVIEW and not self.automatic_review(job, active_policy):
            self._hold_job_drain(job)
            self._review_gate(job, active_policy)
            return False
        self._check_deadline(deadline)
        token, job = self._write(lambda store: store.take_claim(job_id))
        try:
            if job.llm_job_id is not None and self._lane(job, active_policy) == "authoring":
                self._write(lambda store: LlmJobRepository(store.db).start(job.llm_job_id))
            flow = self._ensure_flow(job, active_policy)
            start_step = flow.current_step or self._step_for_job(job)
            stop_before = (
                {"generate"}
                if start_step in {"discovery", "publish"}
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
                    "cancellation": cancellation,
                    "policy": active_policy,
                    "propagate_code_errors": True,
                },
            )
            observed = self._read(lambda store: store.get_job(job_id))
            if observed.state in TERMINAL_JOB_STATES:
                self._cleanup_job(observed, discard_workspace=not (
                    observed.state == STATE_FAILED and self.workspaces.recovery_available(observed.job_id)
                ))
                self._release_drain(job_id)
        except RunDeferred as deferred:
            with self._running_lock:
                self._retry_waits[job_id] = (deferred.next_run_at, deferred.waiting_upstream)
            return False
        except (CoordinationCommitOutcomeUnknown, PublicationOutcomeUnknown, CoordinatorLeadershipUnavailable):
            raise
        except (PackageDraining, PackageWriterBusy):
            # Another job owns this package. Keep the durable job resumable;
            # contention is not an authoring failure.
            with self._running_lock:
                selected = self._selections.get(job_id)
                self._blocked[job_id] = job.target_package_id if selected is None else selected.package_id
            fid = flow_id_for_job(job_id)
            existing = self.workflow_store.get_or_none(fid)
            if existing is not None:
                existing.state = "waiting"
                existing.error = None
                self.workflow_store.save(existing)
            return False
        except WorkflowConflict:
            if self._stopped(cancellation):
                return True
            raise
        except Exception as exc:
            if self._stopped(cancellation):
                return True
            # A failed authoring attempt releases the old source only after
            # the generator/process scope has closed and returned here.
            # Provider shortages and an exhausted turn keep the candidate for an explicit retry.
            recover = isinstance(exc, LLMError) and exc.retryable
            reason = f"{type(exc).__name__}: {exc}"[:2000]
            terminal = self._write(lambda store: store.finish(
                job_id, state=STATE_FAILED, token=token, reason=reason,
            ))
            recover = recover and terminal.target_package_id is not None
            if recover:
                self.workspaces.mark_recovery(job_id)
            self._cleanup_job(terminal, discard_workspace=not recover)
            self._release_drain(job_id)
            raise
        return True

    def automatic_review(self, job: JobSnapshot, policy: ExecutionPolicy | None = None) -> bool:
        with self._running_lock:
            running = self._running.get(job.job_id)
            if running is not None and running.review_identity == (job.candidate_commit_oid, job.claim_epoch):
                return True
        # Taking an apex from another generated package needs a human decision.
        policy = self.execution_policy() if policy is None else policy
        return not job.manual_review_required and not policy.review_is_human() and not job.moves_apexes

    def _source(self, package_id: int, commit: str | None) -> Path | None:
        if commit is not None:
            return self.exports.materialize(package_id=package_id, commit_oid=commit).source
        return self.workspaces.layout.default_package_root if package_id == 0 else None

    def _publish(self, job: JobSnapshot, token: ClaimToken, deadline: float | None) -> None:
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
                    AuthoringJobRepository(db).activate(
                        job.job_id, token.epoch, package_id=package_id, commit_oid=commit,
                        frontend_name=None if registration is None else registration.name,
                    )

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
                        self._cleanup_job(observed)
                        self._release_drain(job.job_id)
                        return
                    if (
                        observed.state != STATE_PUBLISHING
                        or observed.candidate_commit_oid != commit
                        or observed.claim_epoch != token.epoch
                    ):
                        raise PublicationOutcomeUnknown(
                            "activation facts no longer match the reviewed candidate"
                        ) from failure
                    try:
                        self._cleanup_frontend(package_id)
                    except Exception:
                        _LOG.exception("rolled-back activation left frontend cache garbage")
                    # A definite rollback can be repaired, but the changed candidate
                    # must pass validation and receive a fresh human review.
                    instruction = str(validation_feedback(failure, snapshot.source))
                    self._write(lambda store: store.rollback_activation(token, instruction))
                    return
                self._cleanup_job(job)
                self._release_drain(job.job_id)

    def accept(self, job_id: int, *, expected_commit_oid: str, expected_review_epoch: int) -> JobSnapshot:
        return self._review(job_id, "accept", expected_commit_oid, expected_review_epoch)

    def modify(
        self, job_id: int, *, instruction: str, expected_commit_oid: str, expected_review_epoch: int,
        conversational: bool = False,
    ) -> JobSnapshot:
        return self._review(job_id, "modify", expected_commit_oid, expected_review_epoch, instruction,
                            conversational=conversational)

    def reject(self, job_id: int, *, expected_commit_oid: str, expected_review_epoch: int) -> JobSnapshot:
        return self._review(job_id, "reject", expected_commit_oid, expected_review_epoch)

    def submit_human(
        self,
        job_id: int,
        *,
        revision: int,
        structured_output: dict[str, Any],
        actor: str = "human",
        expected_commit_oid: str | None = None,
    ) -> JobSnapshot:
        """Settle a human-paused call site (review or discovery) via migagent.workflow."""
        with self._control():
            job = self._read(lambda store: store.get_job(job_id))
            if job.state == STATE_AWAITING_REVIEW:
                decision = ReviewEnvelope.model_validate(structured_output)
                if expected_commit_oid is None:
                    raise WorkflowConflict("candidate commit is required for review")
                return self._review(
                    job_id,
                    action=decision.action,
                    expected_commit_oid=expected_commit_oid,
                    expected_review_epoch=revision,
                    instruction=decision.reason, actor=actor,
                )
            if job.state == STATE_AWAITING_HUMAN:
                decision = DiscoveryEnvelope.model_validate(structured_output)
                fid = flow_id_for_job(job_id)

                def resume_discovery(store):
                    resumed = store.resume_from_human(job_id, phase=LlmJobPhase.DISCOVERY)
                    with self.workflow_store.in_transaction(store.db):
                        self.engine.respond_human(
                            fid, revision=revision, structured_output=decision.model_dump(mode="json"),
                            actor=actor, advance=False,
                        )
                    return resumed

                try:
                    return self._write(resume_discovery)
                except HumanRevisionConflict as exc:
                    raise WorkflowConflict(str(exc)) from exc
            raise WorkflowConflict("workflow is not awaiting human input")

    def _review(
        self, job_id: int, action: str, expected_commit_oid: str, expected_review_epoch: int,
        instruction: str | None = None,
        *, conversational: bool = False, actor: str = "human",
    ) -> JobSnapshot:
        with self._control():
            while True:
                job = self._read(lambda store: store.get_job(job_id))
                if job.state == STATE_AWAITING_REVIEW and self.automatic_review(job):
                    raise WorkflowConflict("automatic review owns this candidate")
                with self._running_lock:
                    running = self._running.get(job_id)
                if running is not None:
                    running.finished.result()
                    continue
                with self._job_guard(job_id):
                    with self._running_lock:
                        # A worker may have been admitted while acquiring this
                        # job's guard. Release it before waiting for that worker.
                        if job_id in self._running:
                            continue
                    job = self._read(lambda store: store.get_job(job_id))
                    if job.state == STATE_AWAITING_REVIEW and self.automatic_review(job):
                        raise WorkflowConflict("automatic review owns this candidate")
                    if (
                        job.state != STATE_AWAITING_REVIEW
                        or job.candidate_commit_oid != expected_commit_oid
                        or job.claim_epoch != expected_review_epoch
                    ):
                        raise WorkflowConflict("review identity is stale")
                    with self._package_guard(job.target_package_id):
                        self._hold_job_drain(job)
                        after = self._settle_review(job, action, instruction, conversational, actor)
                        if after.state in TERMINAL_JOB_STATES:
                            self._cleanup_job(after)
                            self._release_drain(job_id)
                        return after

    def _settle_review(
        self, job: JobSnapshot, action: str, instruction: str | None, conversational: bool, actor: str
    ) -> JobSnapshot:
        flow = self._review_gate(job, self.execution_policy())
        reason = instruction or f"Human review: {action}"
        transition = {
            "accept": Next("publish", reason=reason),
            "modify": Next("generate", session_mode="resume", reason=reason),
            "reject": Done(status="rejected", reason=reason),
        }[action]

        def settle(store):
            reviewed = store.review(
                job.job_id, action=action, expected_commit_oid=job.candidate_commit_oid,
                expected_review_epoch=job.claim_epoch, instruction=instruction,
                conversational=conversational,
            )
            with self.workflow_store.in_transaction(store.db):
                self.engine.finish_human_step(
                    flow.id, revision=flow.human_revision, transition=transition,
                    structured_output={"action": action, "reason": reason}, actor=actor,
                )
            return reviewed

        try:
            return self._write(settle)
        except HumanRevisionConflict as exc:
            raise WorkflowConflict(str(exc)) from exc

    def blacklist_apex(self, apex_domain_id: int) -> dict[str, object]:
        """Use normal cancellation before changing an apex's routing facts."""
        with self._control():
            jobs = self._read(lambda store: tuple(
                job.job_id for job in store.list_jobs(states=UNFINISHED_JOB_STATES)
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

    def cancel(self, job_id: int) -> JobSnapshot:
        with self._control():
            while True:
                with self._running_lock:
                    running = self._running.get(job_id)
                if running is None:
                    with self._job_guard(job_id):
                        with self._running_lock:
                            running = self._running.get(job_id)
                        if running is None:
                            return self._finish_cancel(job_id)[0]
                with running.cancellation.fence:
                    with self._running_lock:
                        if self._running.get(job_id) is not running:
                            continue
                    result = self._write(lambda store: store.request_cancel(job_id))
                    if result.state == STATE_CANCELLING:
                        running.cancellation.set()
                    break
            if result.state == STATE_CANCELLING:
                self.generator.cancel(job_id)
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
            with self.workflow_store.in_transaction(store.db):
                if self.workflow_store.get_or_none(fid) is not None:
                    self.engine.cancel(fid)
            return result

        result = self._write(cancel)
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
        with self._running_lock:
            self._changes.merge(changes)
            self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _on_capacity_change(self, upstream: str | None) -> None:
        self._wake.set()

    def wait_for_work(self, timeout: float | None = None) -> None:
        with self._running_lock:
            delays = [ready_at - time.monotonic() for _, ready_at in self._deferred_repairs.values()]
            delays.extend(ready_at - time.time() for ready_at, _ in self._retry_waits.values())
            if delays:
                delay = max(0.0, min(delays))
                timeout = delay if timeout is None else min(timeout, delay)
        self._wake.wait(timeout)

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

    def _release_due_deferred_repairs(self, now: float) -> None:
        due = [wf_id for wf_id, (_, ready_at) in self._deferred_repairs.items() if ready_at <= now]
        for wf_id in due:
            item, _ = self._deferred_repairs.pop(wf_id)
            if wf_id not in self._running and wf_id not in self._blocked:
                if len(self._queue) == self._queue.capacity and item.job_id not in self._queue:
                    self._backlog = True
                self._queue.offer(item)

    def _initialize(self) -> None:
        if self._initialized:
            return
        with self._running_lock:
            active = set(self._running)
        self._write(lambda store: LlmJobRepository(store.db).recover(active))
        self._write(lambda store: store.wake_dependencies())
        jobs = self._read(lambda store: store.list_jobs(states=(
            STATE_VALIDATING, STATE_AWAITING_REVIEW, STATE_PUBLISHING, STATE_CANCELLING,
        )))
        self._on_changes(AuthoringChanges(workflows={job.job_id for job in jobs}))
        self._initialized = True

    def _refresh(self, policy: ExecutionPolicy) -> None:
        with self._running_lock:
            changes, self._changes = self._changes, AuthoringChanges()
        try:
            self._apply_changes(changes, policy)
        except Exception:
            # There is no periodic rescan to recover a consumed notification.
            self._on_changes(changes)
            raise

    def _apply_changes(self, changes: AuthoringChanges, policy: ExecutionPolicy) -> None:
        document = policy.model_dump()
        changes.policy |= self._policy_document is not None and self._policy_document != document
        self._policy_document = document
        with self._running_lock:
            waits = dict(self._retry_waits)
        if waits:
            blocked = (
                self.engine.runner.capacity.blocked_upstreams(policy.configuration)[0]
                if any(upstream for _, upstream in waits.values()) else set()
            )
            now = time.time()
            with self._running_lock:
                for identity, wait in waits.items():
                    ready_at, upstream = wait
                    due = now >= ready_at or (upstream is not None and upstream not in blocked)
                    if (due or changes.policy) and identity not in self._running and self._retry_waits.get(identity) == wait:
                        del self._retry_waits[identity]
                        changes.workflows.add(identity)
        if changes.policy:
            reviews = self._read(lambda store: store.list_jobs(states=(STATE_AWAITING_REVIEW,)))
            changes.workflows.update(job.job_id for job in reviews)
        jobs = self._read(lambda store: store.list_jobs(identities=changes.workflows)) if changes.workflows else ()
        for job in jobs:
            with self._running_lock:
                idle = job.job_id not in self._running
            if idle and job.state == STATE_AWAITING_REVIEW and job.llm_job_id is not None and self._lane(job, policy) == "publication":
                changes.jobs.add(job.llm_job_id)
                job = self._write(lambda store: store.cancel_pending_review(job.job_id))
            if job.state in TERMINAL_JOB_STATES:
                if (
                    job.state == STATE_SUCCEEDED
                    and job.operation == OP_REPAIR
                    and job.runtime_error is not None
                    and job.target_package_id not in (None, 0)
                ):
                    with self._running_lock:
                        self._record_auto_repair_completion(job.target_package_id, job.job_id, time.monotonic())
                with self._running_lock:
                    self._deferred_repairs.pop(job.job_id, None)
                    self._retry_waits.pop(job.job_id, None)
                if job.apex_domain_id is not None:
                    changes.apexes.add(job.apex_domain_id)
                if job.target_package_id is not None:
                    changes.packages.add(job.target_package_id)
            if job.llm_job_id is not None:
                changes.jobs.add(job.llm_job_id)
            with self._running_lock:
                self._control_pending.pop(job.job_id, None)
                if job.state in TERMINAL_JOB_STATES and job.job_id not in self._drains:
                    continue
                if self._lane(job, policy) == "publication" and job.state not in {STATE_WAITING_DEPENDENCY, STATE_AWAITING_HUMAN}:
                    manual = job.state == STATE_AWAITING_REVIEW and not self.automatic_review(job, policy)
                    if not manual or (job.target_package_id is not None and job.operation != OP_CREATE
                                      and job.job_id not in self._drains):
                        self._control_pending[job.job_id] = (
                            0 if job.state == STATE_CANCELLING or job.state in TERMINAL_JOB_STATES else
                            1 if job.state == STATE_PUBLISHING else 2)
        if changes.apexes or changes.packages:
            self._write(lambda store: store.wake_dependencies(apex_ids=changes.apexes, package_ids=changes.packages))
        with self._running_lock:
            awakened = {identity for identity, package in self._blocked.items() if package in changes.packages}
            for identity in awakened:
                del self._blocked[identity]
            if awakened:
                self._sweep_needed = True
            excluded = set(self._running) | set(self._blocked) | set(self._retry_waits)
        queued = self._read(lambda store: LlmJobRepository(store.db).queued(changes.jobs))
        with self._running_lock:
            live = {job.job_id for job in queued}
            for identity in changes.jobs - live:
                self._queue.discard(identity)
                for wf_id in [w for w, (it, _) in self._deferred_repairs.items() if it.job_id == identity]:
                    del self._deferred_repairs[wf_id]
            for job in queued:
                if job.workflow_id in excluded:
                    self._queue.discard(job.job_id)
                    self._deferred_repairs.pop(job.workflow_id, None)
                elif job.workflow_id in self._deferred_repairs:
                    _, ready_at = self._deferred_repairs[job.workflow_id]
                    self._deferred_repairs[job.workflow_id] = (job, ready_at)
                else:
                    self._queue.offer(job, fast=True)
                    self._sweep_needed = True

    def _sweep(self) -> None:
        """One fixed-tail pass, using keyset pages and bounded candidate memory."""
        self._sweep_incomplete = True
        after = -1
        tail = self._read(lambda store: LlmJobRepository(store.db).queued_tail())
        backlog = False
        while tail is not None and after < tail:
            if self._closed:
                return
            page = self._read(lambda store: LlmJobRepository(store.db).page(after, tail, self._sweep_batch_size))
            if not page:
                break
            with self._running_lock:
                for job in page:
                    if (
                        job.workflow_id not in self._running
                        and job.workflow_id not in self._blocked
                        and job.workflow_id not in self._deferred_repairs
                        and job.workflow_id not in self._retry_waits
                    ):
                        # Pending cancellation notices may leave stale entries
                        # in the queue. Count actual overflow, not total rows
                        # versus queue size, so those entries cannot hide skips.
                        if len(self._queue) == self._queue.capacity and job.job_id not in self._queue:
                            backlog = True
                        self._queue.offer(job)
            after = page[-1].job_id
        with self._running_lock:
            self._backlog = backlog
            self._sweep_needed = False
            self._sweep_incomplete = False

    def reconcile(self, *, deadline_monotonic: float | None = None) -> None:
        """Consume committed changes; sweep only at startup or the low watermark."""
        with self._running_lock:
            if self._fatal is not None:
                raise self._fatal
        if not self._reconciling.acquire(False):
            return
        try:
            with self._control():
                self._wake.clear()
                startup = not self._initialized
                self._initialize()
                policy = self.execution_policy()
                self._refresh(policy)
                with self._running_lock:
                    scan = startup or self._sweep_incomplete or ((self._sweep_needed or self._backlog)
                                       and len(self._queue) <= self._queue.low_watermark)
                if scan:
                    self._sweep()
                with self._running_lock:
                    if self._closed:
                        return
                    self._threads = {thread for thread in self._threads if thread.is_alive()}
                    for job_id in sorted(self._control_pending, key=lambda identity: (self._control_pending[identity], identity)):
                        if job_id not in self._running and self._has_capacity("publication", policy.authoring_concurrency):
                            self._control_pending.pop(job_id, None)
                            self._launch(job_id, "publication", deadline_monotonic)
                    now = time.monotonic()
                    self._release_due_deferred_repairs(now)
                    while self._has_capacity("authoring", policy.authoring_concurrency):
                        item = self._queue.pop()
                        if item is None:
                            break
                        if item.workflow_id in self._running or item.workflow_id in self._blocked or item.workflow_id in self._retry_waits:
                            continue
                        if item.is_auto_repair and item.target_package_id not in (None, 0):
                            ready_at = self._auto_repair_ready_at(item.target_package_id, now)
                            if ready_at is not None:
                                self._deferred_repairs[item.workflow_id] = (item, ready_at)
                                continue
                        self._launch(item.workflow_id, "authoring", deadline_monotonic)
                    if self._backlog and len(self._queue) <= self._queue.low_watermark:
                        self._wake.set()
        finally:
            self._reconciling.release()

    def _launch(self, job_id: int, lane: str, deadline: float | None) -> None:
        if self._closed:
            return
        running = self._running[job_id] = _Running(job_id, lane)
        thread = Thread(target=self._background, args=(running, deadline),
                        name=f"aichiver-authoring-{job_id}", daemon=True)
        self._threads.add(thread)
        try:
            thread.start()
        except BaseException:
            self._threads.remove(thread)
            del self._running[job_id]
            self._idle.notify_all()
            self._on_changes(AuthoringChanges(workflows={job_id}))
            raise

    def _background(self, running: _Running, deadline: float | None) -> None:
        try:
            runner = self.engine.runner
            with runner.defer_waits() if runner is not None else nullcontext():
                self._execute(running, deadline)
        except (WorkflowConflict, WorkflowNotFound):
            pass
        except BaseException as failure:
            fatal = _fatal_failure(failure)
            if fatal is not None:
                with self._running_lock:
                    self._fatal = fatal
                self.request_stop()
            _LOG.exception("authoring job %s did not advance", running.job_id)

    def request_stop(self) -> None:
        """Stop active work without cancelling its resumable durable job."""
        with self._idle:
            self._closed = True
            self._wake.set()
            running = tuple(self._running.values())
            self._idle.notify_all()
        for run in running:
            run.cancellation.set()
            self.generator.cancel(run.job_id)

    def resumable(self, job: JobSnapshot) -> bool:
        return job.state == STATE_FAILED and (
            job.operation == OP_SELECT or self.workspaces.recovery_available(job.job_id)
        )

    def resume_failed(self, job_id: int) -> JobSnapshot:
        """Requeue discovery, or resume authoring from its retained workspace."""
        with self._control(), self._job_guard(job_id):
            job = self._read(lambda store: store.get_job(job_id))
            if job.state != STATE_FAILED:
                raise WorkflowConflict("only a failed authoring job can be resumed")
            if not self.resumable(job):
                raise WorkflowConflict("failed job has no retained recovery workspace")
            fid = flow_id_for_job(job_id)
            def resume(store):
                resumed = store.resume_failed(job_id)
                with self.workflow_store.in_transaction(store.db):
                    if self.workflow_store.get_or_none(fid) is not None:
                        self.engine.resume_from(fid, self._step_for_job(resumed), session_mode="resume")
                return resumed

            return self._write(resume)

    def close(self) -> None:
        self.request_stop()
        with self._idle:
            self._idle.wait_for(lambda: not self._running and not self._controls)
            threads = tuple(self._threads)
        for thread in threads:
            thread.join()
        # Leadership remains held by AppResources until every worker and
        # admitted control transaction has stopped using these resources.
        with self._running_lock:
            drains = tuple(self._drains)
        for job_id in drains:
            self._release_drain(job_id)
        self._unsubscribe()
        if self.engine.runner is not None:
            self.engine.runner.capacity.remove_listener(self._on_capacity_change)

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
                        # Conversation history can inspect rejected/failed candidates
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
        # for reject/cancel recovery, and drop every other materialized revision.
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

    def _require_open(self) -> None:
        if self._closed:
            raise WorkflowConflict("authoring service is closed")

    def _stopped(self, cancellation: _Cancellation) -> bool:
        # Wait for a concurrent cancel's durable fence and its signal together.
        with cancellation.fence:
            return cancellation.is_set()

    @staticmethod
    def _check_deadline(deadline: float | None) -> None:
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("authoring operation deadline expired")

    def _read(self, operation: Callable[[AuthoringJobRepository], Any]) -> Any:
        with self.session_scope() as db:
            return operation(AuthoringJobRepository(db))

    def _write(self, operation: Callable[[AuthoringJobRepository], Any]) -> Any:
        committing = False
        try:
            with self.session_scope() as db:
                result = operation(AuthoringJobRepository(db))
                committing = True
                db.commit()
                return result
        except Exception as exc:
            if committing:
                raise CoordinationCommitOutcomeUnknown(
                    "coordination COMMIT outcome must be read from its durable job fact"
                ) from exc
            raise


def _fatal_failure(failure: BaseException) -> BaseException | None:
    if isinstance(failure, CoordinatorLeadershipUnavailable) or not isinstance(failure, Exception):
        return failure
    if isinstance(failure, BaseExceptionGroup):
        for nested in failure.exceptions:
            fatal = _fatal_failure(nested)
            if fatal is not None:
                return fatal
    if failure.__cause__ is not None:
        return _fatal_failure(failure.__cause__)
    return None


__all__ = ["WorkflowService"]
