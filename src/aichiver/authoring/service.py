"""Discovery, authoring, and review turns backed directly by migagent.FileRunStore."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event, Lock, get_ident
from typing import Any
from uuid import uuid4

from migagent import (
    AgentRequest,
    AttemptInfo,
    ErrorInfo,
    Profile,
    RunAwaitingHuman,
    RunDeferred,
    SessionRef,
    summarize_checkpoint,
    system_prompt_digest,
)
from pydantic import BaseModel
from sqlalchemy import select

from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import Scene
from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.errors import AuthoringError
from aichiver.authoring.generation.prompts import (
    DESIGN_PRINCIPLES_FILENAME,
    PROMPT_SECTIONS,
    SITE_NOTES_FILENAME,
    authoring_request,
    review_request,
)
from aichiver.authoring.generation.target_catalog import (
    TargetCatalog,
    discovery_request,
)
from aichiver.authoring.generation.terminal import (
    ControlEnvelope,
    ConversationEnvelope,
    DiscoveryEnvelope,
    ReviewEnvelope,
    RuntimeRepairEnvelope,
)
from aichiver.authoring.generation.workflow_inputs import (
    SessionScope,
    load_task_context,
)
from aichiver.authoring.global_notes import (
    GlobalNotesError,
    GlobalNotesMode,
    GlobalNotesReview,
    GlobalNotesReviewStale,
    finish_global_notes_turn,
    prepare_global_notes_turn,
)
from aichiver.authoring.job_models import GenerationRequest
from aichiver.authoring.llm import (
    AdapterContext,
    AuthoringProcessCancelled,
    LLMResult,
)
from aichiver.authoring.policy import AuthoringPolicyRepository
from aichiver.authoring.state import (
    OP_REPAIR,
    STATE_SUCCEEDED,
    STATE_VALIDATING,
    JobSnapshot,
)
from aichiver.db.apex_identity import apex_hostnames
from aichiver.db.models import AuthoringWorkflow, SiteAiPackage
from aichiver.packages.source.exports import CommitExportStore


def _checkpoint_session_ref(checkpoint: Mapping[str, Any]) -> SessionRef | None:
    summary = summarize_checkpoint(checkpoint)
    if not summary.session_id:
        return None
    profile: Profile | None = None
    attempts = checkpoint.get("attempts") or ()
    for item in reversed(attempts):
        if isinstance(item, Mapping) and isinstance(item.get("profile"), Mapping):
            profile = Profile.model_validate(item["profile"])
            break
    if profile is None:
        req = checkpoint.get("request")
        if isinstance(req, Mapping) and isinstance(req.get("previous_profile"), Mapping):
            profile = Profile.model_validate(req["previous_profile"])
    if profile is None:
        return None
    sys_hash = checkpoint.get("system_prompt_hash")
    if not isinstance(sys_hash, str):
        res = checkpoint.get("result")
        if isinstance(res, Mapping) and isinstance(res.get("system_prompt_hash"), str):
            sys_hash = res["system_prompt_hash"]
        elif isinstance(checkpoint.get("request"), Mapping):
            sys_hash = system_prompt_digest(checkpoint["request"].get("system_prompt"))
        else:
            sys_hash = None
    return SessionRef(session_id=summary.session_id, profile=profile, system_prompt_hash=sys_hash)


@dataclass(slots=True, eq=False)
class _Session:
    job_id: int
    package_id: int | None
    run_id: str
    phase: str
    base_run_id: str = ""
    llm_job_id: int | None = None
    result_value: dict[str, Any] | None = None
    replay: bool = False
    checkpoint_request: AgentRequest | None = None
    retry_request: AgentRequest | None = None
    conversation_id: int | None = None
    session_mode: str | None = None
    session_ref: SessionRef | None = None
    turn_count: int = 0
    interrupted_turn: bool = False
    claim_epoch: int = 0
    task_context: dict[str, object] = field(default_factory=dict)
    cancel_event: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    owner_thread: int = field(default_factory=get_ident)

    def __post_init__(self) -> None:
        if not self.base_run_id:
            self.base_run_id = self.run_id

    def next_run_id(self) -> str:
        return self.base_run_id if self.turn_count == 0 else f"{self.base_run_id}-t{self.turn_count + 1:02d}"


class AuthoringService:
    """Run one LLM turn via migagent.Runner and persist all audit/artifacts in FileRunStore."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        exports: CommitExportStore,
        run_root: str | Path,
        authoring_cgroup_root: str | Path,
        direct_capabilities: DirectAuthoringCapabilities,
        executor: SceneExecutor,
        authoring_subject: str | None,
        authoring_subject_aliases: Sequence[str] = (),
        global_notes_mode: Callable[[], GlobalNotesMode] | None = None,
        prompt_sections: Mapping[str, str] = PROMPT_SECTIONS,
        preflight: Mapping[str, object] | None = None,
    ) -> None:
        self._database = session_scope
        self._run_root = Path(run_root).expanduser().resolve()
        self._cgroup_root = Path(authoring_cgroup_root)
        self.direct_capabilities = direct_capabilities
        self.prompt_sections = prompt_sections
        self.executor = executor
        if hasattr(self.executor, "bind_run_root"):
            self.executor.bind_run_root(self._run_root)
        self._topic = authoring_subject
        self._topic_aliases = tuple(authoring_subject_aliases)
        self._preflight = preflight
        self._catalog = TargetCatalog(session_scope=session_scope, exports=exports)
        self._global_notes_mode = global_notes_mode or self._read_global_notes_mode
        self.notes_turn = self._notes_turn
        self.pending_global_notes_reviews: dict[tuple[int, str], GlobalNotesReview] = {}
        self.global_notes_reviews_lock = Lock()
        self._active: ContextVar[_Session | None] = ContextVar("authoring_session", default=None)
        self._open_sessions: set[_Session] = set()
        self._sessions_lock = Lock()
        self._closed = False

    @property
    def audit_root(self) -> Path:
        """Durable migagent.FileRunStore root holding checkpoints, events, prompts and artifacts."""
        return self._run_root

    @contextmanager
    def generation_conversation(
        self, job: JobSnapshot, *, cancel_event: Event | None = None, run_id: str | None = None
    ) -> Iterator[None]:
        if self._active.get() is not None:
            raise AuthoringError("an authoring conversation is already active")
        session = self._new_session(job, "authoring", cancel_event=cancel_event, run_id=run_id)
        token = self._active.set(session)
        try:
            yield
        finally:
            self._active.reset(token)
            self._close_session(session)

    def _live_configuration(self):
        return self.executor.policy().configuration

    def select_target(
        self,
        job: JobSnapshot,
        *,
        deadline_monotonic: float | None = None,
        cancel_event: Event | None = None,
        run_id: str | None = None,
        profile_id: str | None = None,
    ) -> DiscoveryEnvelope:
        self._require_ready()
        if job.apex_domain_id is None:
            raise AuthoringError("target-selection job has no apex")
        session = self._new_session(job, "discovery", cancel_event=cancel_event, run_id=run_id)
        try:
            request = session.checkpoint_request
            if request is None:
                snapshot = self._catalog.snapshot(job.apex_domain_id)
                workspace = self.executor.runner.artifact_dir(session.run_id, "catalog")
                self._catalog.materialize(workspace, job=job, snapshot=snapshot)
                request = discovery_request(
                    job,
                    snapshot.apex_hostname,
                    cwd=workspace,
                    subject_term=self._topic,
                    subject_aliases=self._topic_aliases,
                    design_principles=self.design_principles(),
                    policy=self._live_configuration(),
                    package_ids=[p.package_id for p in snapshot.packages],
                )
            if session.replay:
                decision = DiscoveryEnvelope.model_validate(session.result_value)
            else:
                result = self._run_turn(
                    session, request=request, response_model=DiscoveryEnvelope, phase="discovery",
                    environment=self.direct_capabilities.environment(),
                    deadline=deadline_monotonic, profile_id=profile_id,
                )
                decision = result.value
            if decision.action == "reuse" and decision.package_id not in request.metadata["package_ids"]:
                raise AuthoringError("Discovery chose a package outside its catalog")
            return decision
        finally:
            self._close_session(session)

    def generate(
        self, request: GenerationRequest, *, run_id: str | None = None
    ) -> ControlEnvelope | RuntimeRepairEnvelope | ConversationEnvelope:
        self._require_ready()
        session = self._active.get()
        if session is None:
            with self.generation_conversation(request.job, run_id=run_id):
                return self.generate(request)
        job = request.job
        if session.replay:
            model = (
                RuntimeRepairEnvelope if session.phase == "runtime_repair"
                else ConversationEnvelope if job.allow_answer
                else ControlEnvelope
            )
            return model.model_validate(session.result_value)
        workspace = request.workspace
        if not session.interrupted_turn or not session.task_context:
            session.task_context = load_task_context(
                self._database,
                self._topic,
                job,
                subject_aliases=self._topic_aliases,
                discovery_reason=request.discovery_reason,
            )
        allow_resume = (
            job.runtime_error is not None and job.candidate_commit_oid is None
            and request.validation_feedback is None
        )
        allow_answer = (
            job.allow_answer and request.validation_feedback is None
            and job.runtime_error is None
            and job.generation_scene in {Scene.MANUAL_REPAIR.value, Scene.REVIEW_REVISION.value}
        )
        resolved_scene = (
            Scene.VALIDATION_REPAIR if request.validation_feedback is not None
            else Scene.RUNTIME_DIAGNOSIS if allow_resume else Scene(job.generation_scene)
        )
        turn = session.checkpoint_request or session.retry_request or authoring_request(
            cwd=workspace,
            design_principles=self.design_principles(),
            task_context=session.task_context,
            allow_resume=allow_resume,
            allow_answer=allow_answer,
            scene=resolved_scene,
            validation_summary=(
                request.validation_feedback.to_prompt()
                if request.validation_feedback is not None else None
            ),
            sections=self.prompt_sections,
            policy=self._live_configuration(),
        )
        next_run_id = session.next_run_id()
        turn_id = f"{next_run_id}-turn-{session.turn_count + 1}"
        with self.notes_turn(
            workspace,
            job_id=job.job_id,
            turn_id=turn_id,
            run_id=next_run_id,
            preserve_existing=session.interrupted_turn,
        ):
            result = self._run_turn(
                session,
                request=turn,
                response_model=(
                    RuntimeRepairEnvelope if turn.output_schema["title"] == "RuntimeRepairEnvelope"
                    else ConversationEnvelope if turn.output_schema["title"] == "ConversationEnvelope"
                    else ControlEnvelope
                ),
                phase=(
                    session.phase if session.interrupted_turn else
                    "repair" if request.validation_feedback is not None else
                    "runtime_repair" if allow_resume else "authoring"
                ),
                environment=self.direct_capabilities.environment(
                    workspace, self._evidence_root(session, run_id=next_run_id), package_id=job.target_package_id,
                ),
                deadline=request.deadline_monotonic,
            )
        return result.value

    def record_submission(self, commit_oid: str, submission: ControlEnvelope) -> None:
        """Bind this turn's task and evidence to the exact candidate before validation."""
        session = self._active.get()
        if session is None:
            return
        payload = {
            "candidate_commit_oid": commit_oid,
            "task_context": session.task_context,
            "submission_reason": submission.reason,
            "evidence_directory": str(self._evidence_root(session)),
        }
        self.executor.runner.save_artifact(session.run_id, f"submission-{commit_oid}.json", payload)
        self.executor.runner.append_event(
            session.run_id,
            {
                "event": "candidate_submitted",
                "candidate_commit_oid": commit_oid,
                "reason": submission.reason,
            },
        )

    def _candidate_audit(self, job: JobSnapshot, pattern: str) -> dict[str, object]:
        runs = self.executor.runner.list_runs(limit=200, prefix=f"job-{job.job_id}-authoring-")
        for checkpoint in runs:
            rid = str(checkpoint.get("run_id") or "")
            if not rid:
                continue
            for name in reversed(self.executor.runner.list_artifacts(rid, pattern)):
                record = self.executor.runner.read_json_artifact(rid, name)
                if isinstance(record, dict) and record.get("candidate_commit_oid") == job.candidate_commit_oid:
                    result = dict(record)
                    result.pop("candidate_commit_oid", None)
                    return result
        return {}

    def active_run_id(self) -> str | None:
        session = self._active.get()
        return None if session is None else session.run_id

    def record_validation(
        self, commit_oid: str, outcome: Mapping[str, object], *, run_id: str | None = None
    ) -> None:
        """Keep the host's validation of a submitted commit inside the run's artifacts."""
        session = self._active.get()
        target_run_id = run_id or (None if session is None else session.run_id)
        if target_run_id is None:
            return
        existing = self.executor.runner.list_artifacts(target_run_id, "validation-*.json")
        name = f"validation-{len(existing) + 1:02d}.json"
        self.executor.runner.save_artifact(
            target_run_id, name, {"candidate_commit_oid": commit_oid, **outcome}
        )
        self.executor.runner.append_event(
            target_run_id,
            {
                "event": "validation_completed",
                "candidate_commit_oid": commit_oid,
                "validation_file": f"artifacts/{name}",
            },
        )

    def _evidence_root(self, session: _Session, *, run_id: str | None = None) -> Path:
        """The conversation's uncommitted verification evidence inside FileRunStore artifacts."""
        return self.executor.runner.artifact_dir(run_id or session.run_id, "evidence")

    def design_principles(self) -> str:
        return (
            self.direct_capabilities.approved_knowledge_root / DESIGN_PRINCIPLES_FILENAME
        ).read_text(encoding="utf-8")

    def review(
        self,
        job: JobSnapshot,
        *,
        source: Path,
        base_source: Path | None,
        validation: object = None,
        deadline_monotonic: float | None = None,
        cancel_event: Event | None = None,
        run_id: str | None = None,
        profile_id: str | None = None,
    ) -> ReviewEnvelope:
        """Review the validated exact commit; the reviewer never edits its source."""
        self._require_ready()
        session = self._new_session(job, "review", cancel_event=cancel_event, run_id=run_id)
        try:
            if session.replay:
                return ReviewEnvelope.model_validate(session.result_value)
            submission = self._candidate_audit(job, f"submission-{job.candidate_commit_oid}.json")
            task_context = submission.get("task_context") or load_task_context(
                self._database, self._topic, job, subject_aliases=self._topic_aliases,
            )
            evidence = submission.get("evidence_directory")
            validation_report = validation.as_dict() if validation is not None else (
                self._candidate_audit(job, "validation-*.json")
                or "The exact candidate passed lifecycle validation; its detailed report is unavailable."
            )
            bindings = job.apex_bindings or []
            names = {}
            if bindings:
                with self._database() as db:
                    names = apex_hostnames(db, (entry["apex_domain_id"] for entry in bindings))
            facts = {
                **task_context,
                "job_id": job.job_id,
                "target_package_id": job.target_package_id,
                "candidate_commit_oid": job.candidate_commit_oid,
                "candidate_source": str(source),
                "released_source": None if base_source is None else str(base_source),
                "site_notes": None if job.target_package_id == 0 else str(source / SITE_NOTES_FILENAME),
                "operations": None if job.target_package_id == 0 else str(source / "OPERATIONS.md"),
                "validation": validation_report,
                "apex_bindings": [
                    {**entry, "apex_hostname": names[entry["apex_domain_id"]]}
                    for entry in bindings
                ],
                "review_instruction": job.review_instruction,
                "submission_reason": submission.get("submission_reason"),
                "evidence_directory": evidence,
            }
            request = session.checkpoint_request or review_request(
                cwd=source,
                design_principles=self.design_principles(),
                facts=facts,
                package_zero=job.target_package_id == 0,
                policy=self._live_configuration(),
            )
            result = self._run_turn(
                session,
                request=request,
                response_model=ReviewEnvelope,
                phase="review",
                environment=self.direct_capabilities.environment(
                    evidence=None if evidence is None else Path(evidence),
                    package_id=job.target_package_id,
                ),
                deadline=deadline_monotonic,
                profile_id=profile_id,
            )
            return result.value
        finally:
            self._close_session(session)

    def _run_turn(
        self,
        session: _Session,
        *,
        request: AgentRequest,
        response_model: type[BaseModel],
        phase: str,
        environment: dict[str, str],
        deadline: float | None,
        profile_id: str | None = None,
    ) -> LLMResult:
        if session.cancel_event.is_set():
            raise AuthoringProcessCancelled("authoring job was cancelled")
        context = AdapterContext(
            environment=environment,
            authoring_cgroup_root=self._cgroup_root,
            package_id=session.package_id,
            cancel_event=session.cancel_event,
        )
        scene = request.scene
        retrying = session.retry_request is not None
        session.turn_count += 1
        session.interrupted_turn = False
        session.phase = phase
        run_id = session.base_run_id if session.turn_count == 1 else f"{session.base_run_id}-t{session.turn_count:02d}"
        session.run_id = run_id

        def starting(info: AttemptInfo) -> None:
            if info.session_id:
                sys_hash = (
                    system_prompt_digest(info.turn_request.system_prompt)
                    or info.turn_request.previous_system_prompt_hash
                )
                session.session_ref = SessionRef(
                    session_id=info.session_id,
                    profile=info.profile,
                    system_prompt_hash=sys_hash,
                )
            else:
                session.session_ref = None

        metadata: dict[str, Any] = {
            "job_id": session.job_id,
            "package_id": session.package_id,
            "conversation_id": session.conversation_id,
            "llm_job_id": session.llm_job_id,
            "phase": phase,
            "scene": scene,
            "turn": session.turn_count,
            "claim_epoch": session.claim_epoch,
            "task_context": session.task_context,
        }
        try:
            active_ref: SessionRef | None = None
            if session.checkpoint_request is None:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise TimeoutError("LLM invocation deadline expired")
                active_ref = session.session_ref
                request = request.model_copy(update={
                    "previous_profile": None,
                    "previous_system_prompt_hash": None,
                    "session_id": None,
                    "session_mode": "resume" if retrying and active_ref is not None else (
                        session.session_mode if session.turn_count == 1 else None
                    ),
                    "timeout_seconds": remaining,
                    "profile_id": profile_id,
                    "fallback_to_new": True,
                    "metadata": {**request.metadata, **metadata},
                })
            result = self.executor.run(
                response_model,
                request,
                context,
                on_attempt=starting,
                run_id=run_id,
                session_ref=active_ref,
            )
            session.session_ref = result.session_ref
            session.result_value = result.value.model_dump(mode="json")
            session.checkpoint_request = None
            session.retry_request = None
            self.executor.runner.append_event(
                run_id,
                {
                    "event": "turn_completed",
                    "turn": session.turn_count,
                    "phase": phase,
                    "scene": scene,
                    "value": session.result_value,
                },
            )
            return result
        except (RunAwaitingHuman, RunDeferred):
            raise
        except Exception as exc:
            cancelled = isinstance(exc, AuthoringProcessCancelled)
            if self.executor.runner.get_run(run_id) is not None:
                if cancelled:
                    self.executor.runner.append_event(
                        run_id, {"event": "turn_interrupted", "turn": session.turn_count, "phase": phase}
                    )
                else:
                    self.executor.runner.append_event(
                        run_id,
                        {"event": "turn_failed", "turn": session.turn_count, "error": type(exc).__name__},
                    )
            raise

    def _new_session(
        self,
        job: JobSnapshot,
        phase: str,
        *,
        cancel_event: Event | None = None,
        run_id: str | None = None,
    ) -> _Session:
        session = self._resume_session(job, phase, explicit_run_id=run_id)
        if session is None:
            fresh_id = run_id or (
                f"job-{job.job_id}-{phase}-{job.llm_job_id}"
                if job.llm_job_id is not None
                else f"job-{job.job_id}-{phase}-{uuid4().hex}"
            )
            if self.executor.runner.get_run(fresh_id) is not None:
                fresh_id = f"{fresh_id}-{uuid4().hex[:8]}"
            session = _Session(
                job_id=job.job_id,
                package_id=job.target_package_id,
                run_id=fresh_id,
                phase=phase,
                llm_job_id=job.llm_job_id,
            )
            if phase == "authoring":
                predecessor = self._completed_predecessor(job)
                if predecessor is not None:
                    session.session_ref = _checkpoint_session_ref(predecessor)
        session.claim_epoch = job.claim_epoch
        session.conversation_id = job.conversation_id
        session.session_mode = job.conversation_mode if phase == "authoring" else None
        if cancel_event is not None:
            session.cancel_event = cancel_event
        with self._sessions_lock:
            if self._closed:
                raise AuthoringError("authoring service is closed")
            self._open_sessions.add(session)
        return session

    def _resume_session(
        self, job: JobSnapshot, phase: str, *, explicit_run_id: str | None = None
    ) -> _Session | None:
        """Inspect migagent.FileRunStore checkpoints for replay, awaiting_human, or crash recovery."""
        candidates: list[dict[str, Any]] = []
        if explicit_run_id is not None:
            cp = self.executor.runner.get_run(explicit_run_id)
            if cp is not None:
                candidates.append(cp)
        elif job.llm_job_id is not None:
            prefix = f"job-{job.job_id}-{phase}-{job.llm_job_id}"
            candidates = [
                cp
                for cp in self.executor.runner.list_runs(limit=50, prefix=prefix)
                if cp.get("run_id") == prefix or str(cp.get("run_id") or "").startswith(f"{prefix}-")
            ]
        else:
            candidates = self.executor.runner.list_runs(limit=50, prefix=f"job-{job.job_id}-{phase}-")

        for checkpoint in candidates:
            req = checkpoint.get("request") or {}
            meta = req.get("metadata") if isinstance(req, Mapping) else {}
            meta = meta if isinstance(meta, Mapping) else {}
            if meta.get("job_id") not in (None, job.job_id) or meta.get("package_id") != job.target_package_id:
                continue
            summary = summarize_checkpoint(checkpoint)
            run_id = summary.run_id
            state = summary.state
            res = checkpoint.get("result")
            succeeded = isinstance(res, Mapping) and res.get("status") == "succeeded"
            if succeeded:
                if job.llm_job_id is None and job.state != STATE_VALIDATING and explicit_run_id is None:
                    return None
                return _Session(
                    job_id=job.job_id,
                    package_id=job.target_package_id,
                    run_id=run_id,
                    phase=str(meta.get("phase") or phase),
                    llm_job_id=meta.get("llm_job_id"),
                    result_value=res.get("structured_output"),
                    checkpoint_request=AgentRequest.model_validate(req),
                    replay=True,
                    session_ref=_checkpoint_session_ref(checkpoint),
                    task_context=dict(meta.get("task_context") or {}),
                )
            # A nonterminal result belongs to the original Runner checkpoint, including
            # pending settlements, capacity waits and the absolute invocation deadline.
            if res is None or state in {"cancelled", "failed"}:
                if state == "failed" and not ErrorInfo.model_validate(res["error"]).is_retryable:
                    return None
                saved = AgentRequest.model_validate(req)
                new_attempt = res is not None
                return _Session(
                    job_id=job.job_id,
                    package_id=job.target_package_id,
                    run_id=f"{run_id}-r{uuid4().hex[:6]}" if new_attempt else run_id,
                    phase=str(meta.get("phase") or phase),
                    llm_job_id=meta.get("llm_job_id"),
                    interrupted_turn=True,
                    checkpoint_request=None if new_attempt else saved,
                    retry_request=saved if new_attempt else None,
                    session_ref=_checkpoint_session_ref(checkpoint),
                    task_context=dict(meta.get("task_context") or {}),
                )
        return None

    def _completed_predecessor(self, job: JobSnapshot) -> dict[str, Any] | None:
        if job.conversation_mode == "new":
            return None
        if job.conversation_mode == "resume":
            with self._database() as db:
                job_ids = list(db.scalars(select(AuthoringWorkflow.id).where(
                    AuthoringWorkflow.conversation_id == job.conversation_id,
                    AuthoringWorkflow.target_package_id == job.target_package_id,
                ).order_by(AuthoringWorkflow.id.desc())))
            for job_id in job_ids:
                for cp in self.executor.runner.list_runs(limit=50, prefix=f"job-{job_id}-authoring-"):
                    if _checkpoint_session_ref(cp) is not None:
                        return cp
            return None
        for phase in ("authoring", "discovery"):
            saved = self._completed_checkpoint(job.job_id, phase)
            if saved is not None:
                return saved
        if job.operation == OP_REPAIR:
            package_id = job.target_package_id
            with self._database() as db:
                package = db.get(SiteAiPackage, package_id)
                if package is None or package.current_commit_oid is None:
                    return None
                source_job = db.scalar(select(AuthoringWorkflow.id).where(
                    AuthoringWorkflow.target_package_id == package_id,
                    AuthoringWorkflow.state == STATE_SUCCEEDED,
                    AuthoringWorkflow.candidate_commit_oid == package.current_commit_oid,
                ).order_by(AuthoringWorkflow.id.desc()).limit(1))
            if source_job is not None:
                return self._completed_checkpoint(source_job, "authoring")
        return None

    def _completed_checkpoint(self, job_id: int, phase: str) -> dict[str, Any] | None:
        for cp in self.executor.runner.list_runs(limit=50, prefix=f"job-{job_id}-{phase}-"):
            res = cp.get("result")
            if isinstance(res, Mapping) and res.get("status") == "succeeded":
                return cp
            return None
        return None

    def _close_session(self, session: _Session) -> None:
        with self._sessions_lock:
            self._open_sessions.discard(session)
        session.finished.set()

    def cancel(self, job_id: int) -> None:
        """Signal active turns; their owner threads clean up and reap processes."""
        with self._sessions_lock:
            for session in self._open_sessions:
                if session.job_id == job_id:
                    session.cancel_event.set()

    def _require_ready(self) -> None:
        if self._preflight is not None and self._preflight.get("status") != "ready":
            reasons = self._preflight.get("reasons", ())
            detail = "; ".join(str(reason) for reason in reasons) if isinstance(reasons, (tuple, list)) else ""
            raise AuthoringError("authoring preflight is not ready" + (f": {detail}" if detail else ""))
        if self._topic is None:
            raise AuthoringError("generation subject term is unavailable")

    def _read_global_notes_mode(self) -> GlobalNotesMode:
        with self._database() as db:
            auto = AuthoringPolicyRepository().read(db).global_notes_auto
        return GlobalNotesMode.AUTO if auto else GlobalNotesMode.MANUAL

    def global_notes_reviews(self) -> list[dict[str, object]]:
        with self.global_notes_reviews_lock:
            return [
                {
                    "job_id": job_id,
                    "turn_id": turn_id,
                    "diff": review.diff,
                    "conflicted": review.conflicted,
                    "revision": review.revision,
                }
                for (job_id, turn_id), review in self.pending_global_notes_reviews.items()
            ]

    def decide_global_notes_review(
        self, job_id: int, turn_id: str, expected_revision: int, *, approve: bool,
    ) -> bool:
        key = (job_id, turn_id)
        with self.global_notes_reviews_lock:
            review = self.pending_global_notes_reviews.get(key)
            if review is None:
                raise LookupError("Pending global notes review not found")
            if expected_revision != review.revision:
                raise GlobalNotesReviewStale("Global notes review changed; refresh the diff before deciding")
            changed = review.approve() if approve else False
            del self.pending_global_notes_reviews[key]
            return changed

    @contextmanager
    def _notes_turn(
        self,
        workspace: Path,
        *,
        job_id: int,
        turn_id: str,
        run_id: str,
        preserve_existing: bool = False,
    ) -> Iterator[None]:
        mode = self._global_notes_mode()
        turn = prepare_global_notes_turn(
            self.direct_capabilities.approved_knowledge_root,
            workspace,
            preserve_existing=preserve_existing,
        )
        runner = self.executor.runner
        if preserve_existing and runner.get_run(run_id) is not None:
            baseline = runner.read_json_artifact(run_id, "global-notes-baseline.json")
            turn = replace(turn, before=baseline["before"])
        else:
            runner.save_artifact(run_id, "global-notes-baseline.json", {"before": turn.before})
        primary_error: BaseException | None = None
        suspended = False
        try:
            yield
        except RunDeferred:
            suspended = True
            raise
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                review = None if suspended else finish_global_notes_turn(turn, mode)
                if review is not None:
                    with self.global_notes_reviews_lock:
                        self.pending_global_notes_reviews[(job_id, turn_id)] = review
            except (OSError, GlobalNotesError) as exc:
                if primary_error is not None:
                    primary_error.add_note(f"GLOBAL_NOTES could not be applied: {exc}")
                else:
                    raise AuthoringError("turn GLOBAL_NOTES must be a regular UTF-8 file") from exc

    def close(self) -> None:
        with self._sessions_lock:
            self._closed = True
            sessions = tuple(self._open_sessions)
            for session in sessions:
                session.cancel_event.set()
        failures: list[Exception] = []
        deadline = time.monotonic() + 15
        for session in sessions:
            try:
                if session.owner_thread == get_ident():
                    self._close_session(session)
                elif not session.finished.wait(timeout=max(0, deadline - time.monotonic())):
                    raise AuthoringError("authoring turn did not stop after cancellation")
            except Exception as exc:  # noqa: BLE001
                failures.append(exc)
        if failures:
            raise ExceptionGroup("authoring sessions did not finish", failures)
