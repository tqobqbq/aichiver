"""One authoring workflow over exact commits and the shared PackageRuntime."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import AbstractContextManager
from threading import Event, Lock, RLock
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    Scene,
    default_execution_policy,
)
from aichiver.authoring.feedback import ValidationFeedback, validation_feedback
from aichiver.authoring.job_models import (
    CoordinationCommitOutcomeUnknown,
    GenerationDisposition,
    GenerationRequest,
    PublicationOutcomeUnknown,
    ResumeUnchanged,
    SessionScope,
    TargetKind,
)
from aichiver.authoring.llm import LLMError
from aichiver.authoring.state import (
    OP_CREATE,
    OP_SELECT,
    STATE_AWAITING_REVIEW,
    STATE_CANCELLED,
    STATE_FAILED,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_QUEUED,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    TERMINAL_JOB_STATES,
    UNFINISHED_JOB_STATES,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    WorkflowNotFound,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import SiteAiPackage
from aichiver.infra.durable_fs import remove_tree
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.contracts import PackageDraining
from aichiver.packages.deletion import delete_package_facts
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import package_lock
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

if TYPE_CHECKING:
    from aichiver.authoring.service import AuthoringService

_LOG = logging.getLogger(__name__)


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
        self._operations = RLock()
        self._drains: dict[int, tuple[int, AbstractContextManager[None]]] = {}
        self._closed = False
        self._running_lock = Lock()
        self._running: tuple[int, Event, Future[tuple[JobSnapshot, bool] | None]] | None = None

    def run_once(self, job_id: int, *, deadline_monotonic: float | None = None) -> bool:
        self._require_open()
        timeout = -1 if deadline_monotonic is None else max(0, deadline_monotonic - time.monotonic())
        if not self._operations.acquire(timeout=timeout):
            raise TimeoutError("authoring operation deadline expired while waiting")
        try:
            cancellation = Event()
            finished: Future[tuple[JobSnapshot, bool] | None] = Future()
            with self._running_lock:
                self._running = (job_id, cancellation, finished)
            try:
                return self._advance(job_id, deadline_monotonic, cancellation)
            finally:
                settled = None
                try:
                    if (
                        cancellation.is_set()
                        and self._read(lambda store: store.get_job(job_id)).state == STATE_CANCELLED
                    ):
                        # The authoring/lifecycle process scopes have exited.
                        # Only now may the durable old package become active.
                        settled = self._finish_cancel(job_id)
                finally:
                    with self._running_lock:
                        self._running = None
                    # None lets a waiting canceller recover a failed settlement;
                    # the original exception still propagates to the worker.
                    finished.set_result(settled)
        finally:
            self._operations.release()

    def _advance(self, job_id: int, deadline: float | None, cancellation: Event) -> bool:
        self._require_open()
        job = self._read(lambda store: store.get_job(job_id))
        if job.state in TERMINAL_JOB_STATES:
            if job.state == STATE_CANCELLED:
                cancellation.set()
            else:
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
                    terminal = self._write(
                        lambda store: store.resume_current(token, result.reason)
                        if isinstance(result, ResumeUnchanged)
                        else store.finish(job_id, state=result, token=token)
                    )
                    self._cleanup_job(terminal)
                    self._release_drain(job_id)
                else:
                    observed = self._read(lambda store: store.get_job(job_id))
                    if observed.state in TERMINAL_JOB_STATES:
                        self._cleanup_job(observed)
                        self._release_drain(job_id)
        except (CoordinationCommitOutcomeUnknown, PublicationOutcomeUnknown):
            raise
        except WorkflowConflict:
            if self._stopped(cancellation):
                return True
            raise
        except Exception as exc:
            if self._stopped(cancellation):
                return True
            # A failed authoring attempt releases the old source only after
            # the generator/process scope has closed and returned here.
            recover = isinstance(exc, LLMError) and exc.recoverable
            terminal = self._write(lambda store: store.finish(job_id, state=STATE_FAILED, token=token))
            if recover:
                self.workspaces.mark_recovery(job_id)
            self._cleanup_job(terminal, discard_workspace=not recover)
            self._release_drain(job_id)
            raise
        return True

    def _generate(
        self, job: JobSnapshot, token: ClaimToken, deadline: float | None, cancellation: Event,
    ) -> str | ResumeUnchanged | None:
        if job.state == STATE_QUEUED:
            job = self._write(lambda store: store.start_generation(token))
        if job.operation == OP_SELECT:
            decision = self.generator.select_target(
                job, deadline_monotonic=deadline, cancel_event=cancellation
            )
            if decision.kind is TargetKind.NONE:
                return STATE_CANCELLED
            if decision.kind is TargetKind.CREATE:
                job = self._write(lambda store: store.create_target(token))
            else:
                self._hold_drain(job.job_id, decision.package_id)
                try:
                    job = self._write(lambda store: store.select_existing_target(token, decision.package_id))
                except CoordinationCommitOutcomeUnknown:
                    raise
                except Exception:
                    self._release_drain(job.job_id)
                    raise
        self._hold_job_drain(job)
        job = self._write(lambda store: store.begin_update(token))
        package_id = job.target_package_id
        with package_lock(package_id):
            base_commit = job.candidate_commit_oid or self._read(lambda store: store.current_commit(package_id))
            if job.candidate_commit_oid is not None:
                self.repository.retain_candidate(
                    job_id=job.job_id, claim_epoch=token.epoch, commit_oid=job.candidate_commit_oid,
                )
            source = None if base_commit is None else self.exports.materialize(
                package_id=package_id, commit_oid=base_commit
            ).source
            workspace = self.workspaces.prepare(job_id=job.job_id, claim_epoch=token.epoch, source=source)
            feedback: ValidationFeedback | None = None
            failures: set[tuple[str, ValidationFeedback]] = set()
            with self.generator.generation_conversation(job, cancel_event=cancellation):
                while True:
                    self._check_deadline(deadline)
                    if job.state != STATE_VALIDATING:
                        disposition = self.generator.generate(GenerationRequest(
                            job=job, workspace=workspace, validation_feedback=feedback,
                            deadline_monotonic=deadline,
                        ))
                        if disposition is GenerationDisposition.STOP:
                            return STATE_FAILED
                        if isinstance(disposition, ResumeUnchanged):
                            return disposition
                        committed = self.repository.commit_candidate(
                            job_id=job.job_id, claim_epoch=token.epoch, base_commit=base_commit,
                        )
                        job = self._write(lambda store: store.mark_validating(token, committed))
                    commit = job.candidate_commit_oid
                    try:
                        snapshot = self.exports.materialize(package_id=package_id, commit_oid=commit)
                        self.package_runtime.validate(
                            snapshot, deadline_monotonic=deadline, cancellation=cancellation
                        )
                    except Exception as exc:
                        feedback = validation_feedback(exc)
                        if (commit, feedback) in failures:
                            return STATE_FAILED
                        failures.add((commit, feedback))
                        job = self._write(lambda store: store.transition(token,
                            states=(STATE_VALIDATING,), values={
                                "state": STATE_GENERATING, "generation_scene": Scene.VALIDATION_REPAIR.value,
                            }))
                        continue
                    job = self._write(lambda store: store.mark_awaiting_review(token, commit))
                    job = self._decide_review(job, token, deadline, cancellation)
                    if job.state == STATE_GENERATING:
                        feedback = None
                        continue
                    return None

    def _automatic_review(self, job: JobSnapshot) -> bool:
        rule = self.execution_policy().scenes[Scene(job.review_scene or job.generation_scene)]
        return not job.manual_review_required and rule.review_mode != "manual"

    def _decide_review(
        self, job: JobSnapshot, token: ClaimToken, deadline: float | None, cancellation: Event,
    ) -> JobSnapshot:
        rule = self.execution_policy().scenes[Scene(job.review_scene or job.generation_scene)]
        if job.manual_review_required or rule.review_mode == "manual":
            return job
        if rule.review_mode == "none":
            action, reason = "accept", "Review is disabled for this scene; exact-commit validation passed."
        else:
            snapshot = self.exports.materialize(package_id=job.target_package_id, commit_oid=job.candidate_commit_oid)
            base_commit = self._read(lambda store: store.current_commit(job.target_package_id))
            base = None if base_commit is None else self.exports.materialize(
                package_id=job.target_package_id, commit_oid=base_commit,
            ).source
            decision = self.generator.review(job, source=snapshot.source, base_source=base,
                deadline_monotonic=deadline, cancel_event=cancellation)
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

    def _publish(self, job: JobSnapshot, token: ClaimToken, deadline: float | None) -> None:
        package_id, commit = job.target_package_id, job.candidate_commit_oid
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
                instruction = str(validation_feedback(failure))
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
        with self._operations, self._running_lock:
            self._require_open()
            job = self._read(lambda store: store.get_job(job_id))
            if (
                job.state != STATE_AWAITING_REVIEW
                or job.candidate_commit_oid != expected_commit_oid
                or job.claim_epoch != expected_review_epoch
            ):
                raise WorkflowConflict("review identity is stale")
            self._hold_job_drain(job)
            after = self._write(lambda store: store.review(
                job_id, action=action, expected_commit_oid=expected_commit_oid,
                expected_review_epoch=expected_review_epoch, instruction=instruction,
            ))
            if after.state in TERMINAL_JOB_STATES:
                self._cleanup_job(after)
                self._release_drain(job_id)
            return after

    def cancel(self, job_id: int) -> JobSnapshot:
        # Cancellation must not queue behind a long LLM turn's operation lock.
        with self._running_lock:
            self._require_open()
            running = self._running
            if running is None or running[0] != job_id:
                return self._finish_cancel(job_id)[0]
            result = self._write(lambda store: store.request_cancel(job_id))
            if result.state == STATE_CANCELLED:
                running[1].set()
                self.generator.cancel(job_id)
        settled = running[2].result()
        with self._running_lock:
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
        with self._operations:
            self._require_open()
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
        self._require_open()
        with self._running_lock:
            jobs = self._read(lambda store: (
                *store.cancelled_pending_jobs(), *store.list_jobs(states=UNFINISHED_JOB_STATES),
            ))
            awaiting = {job.job_id for job in jobs
                if job.state == STATE_AWAITING_REVIEW and not self._automatic_review(job)}
            for job in jobs:
                if job.job_id in awaiting:
                    self._hold_job_drain(job)
            job_ids = dict.fromkeys((*(job.job_id for job in jobs), *self._drains))
        # A terminal COMMIT can succeed while its acknowledgement is lost.
        # Finish releasing any process-local drains from those committed facts.
        for job_id in job_ids:
            if job_id in awaiting:
                continue
            try:
                self.run_once(job_id, deadline_monotonic=deadline_monotonic)
            except (WorkflowConflict, WorkflowNotFound):
                continue
            except Exception:
                _LOG.exception("authoring job %s did not advance", job_id)

    def request_stop(self) -> None:
        """Stop active work without cancelling its resumable durable job."""
        self._closed = True
        # The operation lock permits one active run. Reading its immutable
        # tuple must not wait behind a review/drain or a database transaction.
        running = self._running
        if running is not None:
            job_id, cancellation, _ = running
            cancellation.set()
            self.generator.cancel(job_id)

    def resume_failed(self, job_id: int) -> JobSnapshot:
        """Explicitly requeue a failed job for durable same-workspace resume."""
        with self._operations:
            self._require_open()
            if not self.workspaces.recovery_available(job_id):
                raise WorkflowConflict("failed job has no retained recovery workspace")
            return self._write(lambda store: store.resume_failed(job_id))

    def close(self) -> None:
        self.request_stop()
        with self._operations, self._running_lock:
            # Durable inactive state survives shutdown until rejection/cancel or
            # activation; removing a process-local sentinel never reactivates it.
            for job_id in tuple(self._drains):
                self._release_drain(job_id)

    def _hold_job_drain(self, job: JobSnapshot) -> None:
        if job.target_package_id is not None and job.operation != OP_CREATE:
            self._hold_drain(job.job_id, job.target_package_id)

    def _hold_drain(self, job_id: int, package_id: int) -> None:
        if job_id not in self._drains:
            manager = self.package_runtime.drain(package_id)
            manager.__enter__()
            self._drains[job_id] = (package_id, manager)

    def _release_drain(self, job_id: int) -> None:
        value = self._drains.pop(job_id, None)
        if value is not None:
            value[1].__exit__(None, None, None)

    def _cleanup_job(self, job: JobSnapshot, *, discard_workspace: bool = True) -> bool:
        try:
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
                current = db.scalar(
                    select(SiteAiPackage.current_commit_oid).where(
                        SiteAiPackage.id == package_id,
                        SiteAiPackage.frontend_registered_name.is_not(None),
                    )
                )
            for revision in self.frontend_storage.revisions(package_id):
                if revision != current:
                    self.frontend_storage.discard(package_id, revision)

    def _require_open(self) -> None:
        if self._closed:
            raise WorkflowConflict("authoring service is closed")

    def _stopped(self, cancellation: Event) -> bool:
        # Wait for a concurrent cancel's durable fence and its signal together.
        with self._running_lock:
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


__all__ = ["WorkflowService"]
