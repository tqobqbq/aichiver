"""One authoring workflow over exact commits and the shared PackageRuntime."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import Condition, Event, Lock, RLock, Thread
from typing import TYPE_CHECKING, Any


from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    Scene,
    default_execution_policy,
)
from aichiver.authoring.feedback import ValidationFeedback, validation_feedback
from aichiver.authoring.generation.prompts import SITE_NOTES_FILENAME
from aichiver.authoring.job_models import (
    CoordinationCommitOutcomeUnknown,
    GenerationRefused,
    GenerationRequest,
    PublicationOutcomeUnknown,
    RepeatedValidationFailure,
    ResumeUnchanged,
    SessionScope,
    TargetKind,
)
from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import (
    OP_CREATE,
    OP_SELECT,
    OP_REPAIR,
    STATE_AWAITING_REVIEW,
    STATE_CANCELLED,
    STATE_CANCELLING,
    STATE_FAILED,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_QUEUED,
    STATE_WAITING_DEPENDENCY,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    TERMINAL_JOB_STATES,
    UNFINISHED_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    PackageWriterBusy,
    WorkflowNotFound,
)
from aichiver.authoring.store import ApexBindingError, AuthoringJobRepository
from aichiver.db.models import SiteAiPackage
from aichiver.infra.durable_fs import remove_tree
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import PackageDraining
from aichiver.packages.deletion import delete_package_facts
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import package_lock
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

if TYPE_CHECKING:
    from aichiver.authoring.service import AuthoringService

_LOG = logging.getLogger(__name__)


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
    ) -> None:
        self.session_scope = session_scope
        self.package_runtime = package_runtime
        self.workspaces = workspaces
        self.repository = repository
        self.exports = exports
        self.frontend_storage = frontend_storage
        self.generator = generator
        self.execution_policy = execution_policy
        self._drains: dict[int, tuple[int, AbstractContextManager[None]]] = {}
        self._selections: dict[int, object] = {}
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

    def run_once(self, job_id: int, *, deadline_monotonic: float | None = None) -> bool:
        """Synchronously advance one job, sharing capacity with resident dispatch."""
        with self._control():
            return self._run_once(job_id, deadline_monotonic)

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
            lane = self._lane(job)
            limit = self.execution_policy().concurrency.authoring
            with self._idle:
                self._require_open()
                running = self._running.get(job_id)
                if running is not None:
                    break
                if self._has_capacity(lane, limit):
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
        return self._execute(running, deadline_monotonic)

    def _execute(self, running: _Running, deadline: float | None) -> bool:
        job_id, cancellation = running.job_id, running.cancellation
        retired = False
        try:
            with self._job_guard(job_id, deadline):
                try:
                    if self._closed:
                        return False
                    job = self._read(lambda store: store.get_job(job_id))
                    if running.lane == "authoring" and self._lane(job) != "authoring":
                        # Review can finish while admission waits for this
                        # job's guard. Redispatch changed work in its own lane.
                        return False
                    if running.lane == "publication":
                        if job.state == STATE_AWAITING_REVIEW:
                            # Restoring a manual-review drain must never turn
                            # into LLM work in the publication-only slot.
                            if not self._automatic_review(job):
                                self._hold_job_drain(job)
                            return False
                        if job.state not in TERMINAL_JOB_STATES and job.state not in {STATE_PUBLISHING, STATE_CANCELLING}:
                            return False
                    return self._advance(job_id, deadline, cancellation)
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
                with self._idle:
                    running.finished.set_result(settled)
                    del self._running[running.job_id]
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

    def _lane(self, job: JobSnapshot) -> str:
        if job.state in TERMINAL_JOB_STATES or job.state in {STATE_PUBLISHING, STATE_CANCELLING}:
            return "publication"
        if job.state == STATE_AWAITING_REVIEW and not self._automatic_review(job):
            return "publication"
        return "authoring"

    def _has_capacity(self, lane: str, authoring_limit: int) -> bool:
        return sum(run.lane == lane for run in self._running.values()) < (
            authoring_limit if lane in {"authoring", "waiting"} else 1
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
        if job.state == STATE_WAITING_DEPENDENCY:
            return False
        if job.state in TERMINAL_JOB_STATES:
            self._cleanup_job(job, discard_workspace=not (
                job.state == STATE_FAILED and self.workspaces.recovery_available(job.job_id)
            ))
            self._release_drain(job_id)
            return False
        if job.state == STATE_AWAITING_REVIEW and not self._automatic_review(job):
            self._hold_job_drain(job)
            return False
        self._check_deadline(deadline)
        token, job = self._write(lambda store: store.take_claim(job_id))
        try:
            if job.state == STATE_PUBLISHING:
                self._publish(job, token, deadline)
            else:
                if job.state == STATE_AWAITING_REVIEW:
                    job = self._decide_review(job, token, deadline, cancellation)
                    if job.state != STATE_GENERATING:
                        if job.state in TERMINAL_JOB_STATES:
                            self._cleanup_job(job)
                            self._release_drain(job_id)
                        return True
                result = self._generate(job, token, deadline, cancellation)
                if result is not None:
                    repeated = isinstance(result, RepeatedValidationFailure)
                    if isinstance(result, ResumeUnchanged):
                        terminal = self._write(lambda store: store.resume_current(token, result.reason))
                    elif isinstance(result, GenerationRefused):
                        terminal = self._write(lambda store: store.finish(
                            job_id, state=STATE_FAILED, token=token,
                            reason=f"模型拒绝生成：{result.reason}",
                        ))
                    else:
                        terminal = self._write(lambda store: store.finish(
                            job_id, state=STATE_FAILED, token=token,
                            reason=f"同一候选重复出现相同的验证失败：{result.feedback}"[:2000],
                        ))
                        # Keep the candidate for an explicit retry.
                        self.workspaces.mark_recovery(job_id)
                    self._cleanup_job(terminal, discard_workspace=not repeated)
                    self._release_drain(job_id)
                else:
                    observed = self._read(lambda store: store.get_job(job_id))
                    if observed.state in TERMINAL_JOB_STATES:
                        self._cleanup_job(observed)
                        self._release_drain(job_id)
        except (CoordinationCommitOutcomeUnknown, PublicationOutcomeUnknown, CoordinatorLeadershipUnavailable):
            raise
        except (PackageDraining, PackageWriterBusy):
            # Another job owns this package. Keep the durable job resumable;
            # contention is not an authoring failure.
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
            recover = isinstance(exc, LLMError) and (exc.recoverable or exc.timed_out)
            terminal = self._write(lambda store: store.finish(
                job_id, state=STATE_FAILED, token=token,
                reason=f"{type(exc).__name__}: {exc}"[:2000],
            ))
            recover = recover and terminal.target_package_id is not None
            if recover:
                self.workspaces.mark_recovery(job_id)
            self._cleanup_job(terminal, discard_workspace=not recover)
            self._release_drain(job_id)
            raise
        return True

    def _generate(
        self, job: JobSnapshot, token: ClaimToken, deadline: float | None, cancellation: Event,
    ) -> GenerationRefused | ResumeUnchanged | RepeatedValidationFailure | None:
        if job.state == STATE_QUEUED:
            job = self._write(lambda store: store.start_generation(token))
        discovery_reason = None
        if job.operation == OP_SELECT:
            decision = self._selections.get(job.job_id)
            if decision is None:
                decision = self.generator.select_target(
                    job, deadline_monotonic=deadline, cancel_event=cancellation
                )
                self._selections[job.job_id] = decision
            if decision.kind is TargetKind.NONE:
                self._write(lambda store: store.finish(
                    job.job_id, state=STATE_CANCELLED, token=token, reason=f"Discovery skipped: {decision.reason}",
                ))
                return None
            if decision.kind is TargetKind.BLACKLIST:
                self._write(lambda store: store.finish_blacklist(token, decision.reason))
                return None
            if decision.kind is TargetKind.WAIT:
                self._write(lambda store: store.wait_for_apex(token, decision.apex_domain_id, decision.reason))
                self._selections.pop(job.job_id, None)
                return None
            if decision.kind is TargetKind.CREATE:
                job = self._write(lambda store: store.create_target(token, decision.reason))
            else:
                job = self._write(lambda store: store.select_existing_target(token, decision.package_id, decision.reason))
            discovery_reason = decision.reason
        self._hold_job_drain(job)
        job = self._write(lambda store: store.begin_update(token))
        package_id = job.target_package_id
        with self._package_guard(package_id), package_lock(package_id):
            base_commit = job.candidate_commit_oid or self._read(lambda store: store.current_commit(package_id))
            if job.candidate_commit_oid is not None:
                self.repository.retain_candidate(
                    job_id=job.job_id, claim_epoch=token.epoch, commit_oid=job.candidate_commit_oid,
                )
            source = self._source(package_id, base_commit)
            workspace = self.workspaces.prepare(job_id=job.job_id, claim_epoch=token.epoch, source=source)
            feedback: ValidationFeedback | None = None
            # A repeated (submission, feedback) pair would repeat the same repair.
            failures: set[tuple[object, ValidationFeedback]] = set()

            def repair(key: object, failure: ValidationFeedback) -> JobSnapshot | RepeatedValidationFailure:
                if (key, failure) in failures:
                    return RepeatedValidationFailure(failure)
                failures.add((key, failure))
                return self._write(lambda store: store.transition(token,
                    states=(STATE_GENERATING, STATE_VALIDATING), values={
                        "state": STATE_GENERATING, "generation_scene": Scene.VALIDATION_REPAIR.value,
                    }))

            with self.generator.generation_conversation(job, cancel_event=cancellation):
                while True:
                    self._check_deadline(deadline)
                    if job.state != STATE_VALIDATING:
                        submission = self.generator.generate(GenerationRequest(
                            job=job, workspace=workspace, validation_feedback=feedback,
                            deadline_monotonic=deadline, discovery_reason=discovery_reason,
                        ))
                        if isinstance(submission, (GenerationRefused, ResumeUnchanged)):
                            return submission
                        problem = None
                        if package_id != 0 and not (workspace / SITE_NOTES_FILENAME).is_file():
                            problem = f"{SITE_NOTES_FILENAME} is required at the candidate root"
                        else:
                            try:
                                bindings = self._read(lambda store: store.apex_binding_plan(job, submission.bind_apexes))
                            except ApexBindingError as exc:
                                problem = str(exc)
                        if problem is not None:
                            feedback = ValidationFeedback("SubmissionError", problem)
                            job = repair(submission.bind_apexes, feedback)
                            if isinstance(job, RepeatedValidationFailure):
                                return job
                            continue
                        committed = self.repository.commit_candidate(
                            job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit,
                        )
                        job = self._write(lambda store: store.mark_validating(token, committed, bindings))
                    commit = job.candidate_commit_oid
                    snapshot = None
                    try:
                        snapshot = self.exports.materialize(package_id=package_id, commit_oid=commit)
                        report = self.package_runtime.validate(
                            snapshot, deadline_monotonic=deadline, cancellation=cancellation
                        )
                    except Exception as exc:
                        feedback = validation_feedback(exc, None if snapshot is None else snapshot.source)
                        self.generator.record_validation(commit, {"passed": False, **feedback.to_prompt()})
                        job = repair(commit, feedback)
                        if isinstance(job, RepeatedValidationFailure):
                            return job
                        continue
                    self.generator.record_validation(commit, {"passed": True, **report.as_dict()})
                    job = self._write(lambda store: store.mark_awaiting_review(token, commit))
                    job = self._decide_review(job, token, deadline, cancellation, report)
                    if job.state == STATE_GENERATING:
                        feedback = None
                        continue
                    return None

    def _automatic_review(self, job: JobSnapshot) -> bool:
        # Taking an apex from another generated package needs a human decision.
        rule = self.execution_policy().scenes[Scene(job.review_scene or job.generation_scene)]
        return not job.manual_review_required and rule.review_mode != "manual" and not job.moves_apexes

    def _decide_review(
        self, job: JobSnapshot, token: ClaimToken, deadline: float | None, cancellation: Event,
        validation: object = None,
    ) -> JobSnapshot:
        rule = self.execution_policy().scenes[Scene(job.review_scene or job.generation_scene)]
        if not self._automatic_review(job):
            return job
        if rule.review_mode == "none":
            action, reason = "accept", "Review is disabled for this scene; exact-commit validation passed."
        else:
            snapshot = self.exports.materialize(package_id=job.target_package_id, commit_oid=job.candidate_commit_oid)
            base_commit = self._read(lambda store: store.current_commit(job.target_package_id))
            base = self._source(job.target_package_id, base_commit)
            decision = self.generator.review(job, source=snapshot.source, base_source=base,
                validation=validation, deadline_monotonic=deadline, cancel_event=cancellation)
            action, reason = decision.action, decision.reason
            if action == "modify" and job.review_rounds >= rule.max_revision_rounds:
                def reached_limit(store: AuthoringJobRepository) -> JobSnapshot:
                    if rule.on_limit == "stop":
                        store.finish(job.job_id, state=STATE_FAILED, token=token)
                    return store.transition(token, states=(
                        STATE_FAILED if rule.on_limit == "stop" else STATE_AWAITING_REVIEW,
                    ), values={
                        "manual_review_required": rule.on_limit == "manual",
                        "resolution": f"Automatic revision limit ({rule.max_revision_rounds}) reached. {reason}",
                    })

                return self._write(reached_limit)
        return self._write(lambda store: store.review(job.job_id, action=action,
            expected_commit_oid=job.candidate_commit_oid, expected_review_epoch=job.claim_epoch,
            instruction=reason, automated=True))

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
                try:
                    self.package_runtime.prepare(
                        snapshot,
                        activation={
                            "job_id": job.job_id,
                            "claim_epoch": token.epoch,
                            "frontend_name": None if registration is None else registration.name,
                        },
                        deadline_monotonic=deadline,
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
                    self._write(lambda store: store.transition(
                        token,
                        states=(STATE_PUBLISHING,),
                        values={
                            "state": STATE_GENERATING,
                            "review_instruction": instruction,
                            "generation_scene": Scene.ACTIVATION_REPAIR.value,
                            "review_scene": None,
                            "review_rounds": 0,
                            "activation_expected_current_package_id": None,
                            "activation_expected_current_commit_oid": None,
                        },
                    ))
                    return
                self._cleanup_job(job)
                self._release_drain(job.job_id)

    def accept(self, job_id: int, *, expected_commit_oid: str, expected_review_epoch: int) -> JobSnapshot:
        return self._review(job_id, "accept", expected_commit_oid, expected_review_epoch)

    def modify(
        self, job_id: int, *, instruction: str, expected_commit_oid: str, expected_review_epoch: int,
    ) -> JobSnapshot:
        return self._review(job_id, "modify", expected_commit_oid, expected_review_epoch, instruction)

    def reject(self, job_id: int, *, expected_commit_oid: str, expected_review_epoch: int) -> JobSnapshot:
        return self._review(job_id, "reject", expected_commit_oid, expected_review_epoch)

    def _review(
        self, job_id: int, action: str, expected_commit_oid: str, expected_review_epoch: int,
        instruction: str | None = None,
    ) -> JobSnapshot:
        with self._control():
            while True:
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
                    if (
                        job.state != STATE_AWAITING_REVIEW
                        or job.candidate_commit_oid != expected_commit_oid
                        or job.claim_epoch != expected_review_epoch
                    ):
                        raise WorkflowConflict("review identity is stale")
                    with self._package_guard(job.target_package_id):
                        self._hold_job_drain(job)
                        after = self._write(lambda store: store.review(
                            job_id, action=action, expected_commit_oid=expected_commit_oid,
                            expected_review_epoch=expected_review_epoch, instruction=instruction,
                        ))
                        if after.state in TERMINAL_JOB_STATES:
                            self._cleanup_job(after)
                            self._release_drain(job_id)
                        return after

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
        result = self._write(lambda store: store.finish(job_id, state=STATE_CANCELLED))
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

    def reconcile(self, *, deadline_monotonic: float | None = None) -> None:
        """Fill LLM capacity and a separate publication slot without waiting for workers."""
        with self._running_lock:
            if self._fatal is not None:
                raise self._fatal
        if not self._reconciling.acquire(False):
            return
        try:
            with self._control():
                limit = self.execution_policy().concurrency.authoring
                self._write(lambda store: store.wake_dependencies())
                jobs = self._read(lambda store: store.list_jobs(states=UNFINISHED_JOB_STATES))
                with self._running_lock:
                    known = {job.job_id for job in jobs}
                    orphan_drains = tuple(job_id for job_id in self._drains if job_id not in known)
                    self._threads = {thread for thread in self._threads if thread.is_alive()}
                by_id = {job.job_id: job for job in jobs}
                ordered = dict.fromkeys((
                    *(job.job_id for job in jobs if job.state == STATE_CANCELLING),
                    *orphan_drains,
                    *(job.job_id for job in jobs if job.state == STATE_PUBLISHING),
                    *(job.job_id for job in sorted(jobs, key=_priority)),
                ))
                for job_id in ordered:
                    job = by_id.get(job_id)
                    if job is not None and job.state == STATE_WAITING_DEPENDENCY:
                        continue
                    lane = "publication" if job is None else self._lane(job)
                    with self._running_lock:
                        if self._closed:
                            return
                        if job_id in self._running or not self._has_capacity(lane, limit):
                            continue
                        if job is not None and job.state == STATE_AWAITING_REVIEW and lane == "publication" and (
                            job.target_package_id is None or job.operation == OP_CREATE or job_id in self._drains
                        ):
                            continue
                        running = self._running[job_id] = _Running(job_id, lane)
                        thread = Thread(target=self._background, args=(running, deadline_monotonic),
                                        name=f"aichiver-authoring-{job_id}", daemon=True)
                        self._threads.add(thread)
                        try:
                            thread.start()
                        except BaseException:
                            self._threads.remove(thread)
                            del self._running[job_id]
                            self._idle.notify_all()
                            raise
        finally:
            self._reconciling.release()

    def _background(self, running: _Running, deadline: float | None) -> None:
        try:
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
            running = tuple(self._running.values())
            self._idle.notify_all()
        for run in running:
            run.cancellation.set()
            self.generator.cancel(run.job_id)

    def resume_failed(self, job_id: int) -> JobSnapshot:
        """Requeue discovery, or resume authoring from its retained workspace."""
        with self._control(), self._job_guard(job_id):
            job = self._read(lambda store: store.get_job(job_id))
            if job.operation != OP_SELECT and not self.workspaces.recovery_available(job_id):
                raise WorkflowConflict("failed job has no retained recovery workspace")
            return self._write(lambda store: store.resume_failed(job_id))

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
                while not self._has_capacity("authoring", self.execution_policy().concurrency.authoring):
                    if self._closed or running.cancellation.is_set():
                        raise WorkflowConflict("authoring stopped while waiting for capacity")
                    self._idle.wait(0.5)
                running.lane = "authoring"

    def _release_drain(self, job_id: int) -> None:
        with self._running_lock:
            value = self._drains.pop(job_id, None)
        if value is not None:
            value[1].__exit__(None, None, None)

    def _cleanup_job(self, job: JobSnapshot, *, discard_workspace: bool = True) -> bool:
        self._selections.pop(job.job_id, None)
        try:
            with self._package_guard(job.target_package_id):
                if job.target_package_id is not None:
                    self._cleanup_frontend(job.target_package_id)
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


def _priority(job: JobSnapshot) -> tuple[int, bool]:
    """Strict LLM order: runtime repairs (package 0 first), started candidates, Discovery, the rest."""
    if job.runtime_error is not None:
        return 0, job.target_package_id != 0
    if job.candidate_commit_oid is not None or job.operation == OP_REPAIR:
        return 1, False
    return (2 if job.operation == OP_SELECT else 3), False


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
