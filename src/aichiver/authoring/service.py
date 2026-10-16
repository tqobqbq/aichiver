"""Discovery and authoring turns over one workflow-owned candidate workspace."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event, Lock, get_ident
from tempfile import TemporaryDirectory
from uuid import uuid4

from aichiver.authoring.generation.terminal import (
    ControlEnvelope, DiscoveryEnvelope, control_envelope_schema, discovery_envelope_schema,
)
from aichiver.authoring.generation.capabilities import DirectAuthoringCapabilities
from aichiver.authoring.generation.errors import AuthoringError
from aichiver.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    VALIDATION_REVISION_PROMPT,
    build_autonomous_prompt,
)
from aichiver.authoring.generation.target_catalog import TargetCatalog, target_prompt
from aichiver.authoring.generation.workflow_inputs import (
    SessionScope,
    load_authoring_inputs,
)
from aichiver.authoring.llm import (
    AdapterContext,
    AdapterFactory,
    LLMAdapter,
    LLMConfig,
    LLMError,
    LLMResult,
    LLMRequest,
    TurnMetrics,
    create_llm_adapter,
)
from aichiver.authoring.global_notes import (
    GlobalNotesError,
    GlobalNotesMode,
    GlobalNotesReview,
    finish_global_notes_turn,
    prepare_global_notes_turn,
)
from aichiver.authoring.policy import AuthoringPolicyRepository
from aichiver.infra.process.tree import AuthoringProcessCancelled
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.packages.source.exports import CommitExportStore
from aichiver.authoring.job_models import (
    GenerationDisposition,
    GenerationRequest,
    TargetDecision,
    TargetKind,
)
from aichiver.authoring.state import JobSnapshot, OP_CREATE, OP_REPAIR


@dataclass(slots=True, eq=False)
class _Session:
    job_id: int
    package_id: int | None
    root: Path
    llm_config: LLMConfig
    workspace: Path | None = None
    adapter: LLMAdapter | None = None
    context: AdapterContext | None = None
    continuation: str | None = None
    turn_count: int = 0
    last_checkpoint: float = 0.0
    resume_notice_pending: bool = False
    claim_epoch: int = 0
    checkpoint_state: str = "idle"
    phase: str | None = None
    prompt_file: str | None = None
    remaining_seconds: float | None = None
    budget_updated_monotonic: float | None = None
    interrupted_turn: bool = False
    metrics: list[TurnMetrics] = field(default_factory=list)
    cancel_event: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    owner_thread: int = field(default_factory=get_ident)

    def checkpoint(
        self,
        *,
        state: str,
        phase: str | None = None,
        prompt_file: str | None = None,
    ) -> None:
        """Durably describe the turn before its provider process starts.

        The parent process can disappear without emitting a provider abort
        event.  This small atomic record is therefore the recovery authority;
        the event stream remains the detailed audit trail.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        self.checkpoint_state = state
        if phase is not None:
            self.phase = phase
        if prompt_file is not None:
            self.prompt_file = prompt_file
        now = time.monotonic()
        self.last_checkpoint = now
        if self.budget_updated_monotonic is not None and self.remaining_seconds is not None:
            self.remaining_seconds = max(0.0, self.remaining_seconds - (now - self.budget_updated_monotonic))
            self.budget_updated_monotonic = now
        payload: dict[str, object] = {
            "job_id": self.job_id,
            "package_id": self.package_id,
            "claim_epoch": self.claim_epoch,
            "workspace": str(self.workspace) if self.workspace is not None else None,
            "config": asdict(self.llm_config),
            "phase": self.phase,
            "turn_count": self.turn_count,
            "continuation": self.continuation,
            "state": state,
            "prompt_file": self.prompt_file,
            "remaining_seconds": self.remaining_seconds,
            "turns": [m.as_dict() for m in self.metrics],
        }
        atomic_replace_bytes(
            self.root / "session.json",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"),
            mode=0o600,
        )

    def event(self, value: Mapping[str, object]) -> None:
        """Append one audit event; refresh the recovery checkpoint at most every 30 s."""
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(dict(value), ensure_ascii=False, allow_nan=False) + "\n")
        if time.monotonic() - self.last_checkpoint >= 30:
            self.checkpoint(state=self.checkpoint_state)

    def remember_session(self, continuation: str | None) -> None:
        self.continuation = continuation
        self.checkpoint(state=self.checkpoint_state)

    def result(
        self,
        status: str,
        value: Mapping[str, object],
        *,
        recoverable: bool = False,
    ) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "status": status,
            "result": dict(value),
            "turns": [m.as_dict() for m in self.metrics],
        }
        if recoverable:
            payload["recoverable"] = True
        atomic_replace_bytes(
            self.root / "result.json",
            (json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8"),
            mode=0o600,
        )

    def close(self) -> None:
        if self.adapter is not None:
            self.adapter.close()
            self.adapter = None
        self.continuation = None


class AuthoringService:
    """Run one LLM turn, leaving validation and job transitions to the workflow."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        exports: CommitExportStore,
        selection_root: str | Path,
        run_root: str | Path,
        authoring_cgroup_root: str | Path,
        direct_capabilities: DirectAuthoringCapabilities,
        llm_config: LLMConfig,
        turn_timeout_seconds: float,
        authoring_subject: str | None = None,
        adapter_factory: AdapterFactory = create_llm_adapter,
        global_notes_mode: Callable[[], GlobalNotesMode] | None = None,
        build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
        repair_prompt: str = VALIDATION_REVISION_PROMPT,
        discovery_prompt: Callable[..., str] = target_prompt,
        preflight: Mapping[str, object] | None = None,
    ) -> None:
        self._database = session_scope
        self._run_root = Path(run_root).expanduser().resolve()
        self._selection_root = Path(selection_root).expanduser().resolve()
        self._cgroup_root = Path(authoring_cgroup_root)
        self.direct_capabilities = direct_capabilities
        self.llm_config = llm_config
        self._turn_timeout_seconds = turn_timeout_seconds
        self.build_prompt = build_prompt
        self.repair_prompt = repair_prompt
        self.discovery_prompt = discovery_prompt
        self._adapter_factory = adapter_factory
        self._topic = authoring_subject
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

    @contextmanager
    def generation_conversation(
        self, job: JobSnapshot, *, cancel_event: Event | None = None
    ) -> Iterator[None]:
        if self._active.get() is not None:
            raise AuthoringError("an authoring conversation is already active")
        session = self._new_session(job, "authoring", cancel_event=cancel_event)
        token = self._active.set(session)
        try:
            yield
        finally:
            self._active.reset(token)
            self._close_session(session)

    def select_target(
        self,
        job: JobSnapshot,
        *,
        deadline_monotonic: float | None = None,
        cancel_event: Event | None = None,
    ) -> TargetDecision:
        self._require_ready()
        if job.apex_domain_id is None:
            raise AuthoringError("target-selection job has no apex")
        snapshot = self._catalog.snapshot(job.apex_domain_id)
        self._selection_root.mkdir(parents=True, exist_ok=True)
        session = self._new_session(job, "discovery", cancel_event=cancel_event)
        try:
            with TemporaryDirectory(prefix=f"job-{job.job_id}-", dir=self._selection_root) as raw:
                workspace = Path(raw)
                self._catalog.materialize(workspace, job=job, snapshot=snapshot)
                result = self._run_turn(
                    session,
                    workspace=workspace,
                    prompt=self.discovery_prompt(
                        job,
                        snapshot.apex_hostname,
                        subject_term=self._topic,
                    ),
                    phase="discovery",
                    environment=self.direct_capabilities.environment(),
                    deadline=deadline_monotonic,
                )
            envelope = DiscoveryEnvelope.model_validate(result.value)
            if envelope.action == "skip" and envelope.reason == "none":
                return TargetDecision(TargetKind.NONE)
            if envelope.action == "generate" and envelope.reason == "create":
                return TargetDecision(TargetKind.CREATE)
            if envelope.action == "generate" and envelope.reason.startswith("reuse:"):
                package_id = int(envelope.reason.removeprefix("reuse:"))
                if envelope.reason == f"reuse:{package_id}" and package_id in {package.package_id for package in snapshot.packages}:
                    return TargetDecision(TargetKind.EXISTING, package_id)
            raise AuthoringError("Discovery returned an unavailable package decision")
        finally:
            self._close_session(session)

    def generate(self, request: GenerationRequest) -> GenerationDisposition:
        self._require_ready()
        session = self._active.get()
        if session is None:
            with self.generation_conversation(request.job):
                return self.generate(request)
        job = request.job
        workspace = session.workspace = request.workspace
        inputs = load_authoring_inputs(self._database, self._topic, job.apex_domain_id)
        context: dict[str, object] = {
            "target_package_id": job.target_package_id,
            "operation": "create" if job.operation == OP_CREATE else "repair" if job.operation == OP_REPAIR else "reuse",
        }
        if job.review_instruction:
            context["review_instruction"] = job.review_instruction
        if request.validation_feedback is not None:
            context["validation_summary"] = request.validation_feedback.to_prompt()
        prompt = build_autonomous_prompt(
            apex_hostname=inputs.apex.apex_hostname,
            apex_domain_id=inputs.apex.id,
            subject_term=str(inputs.model_context["subject_term"]),
            context=context,
            base_prompt=(
                self.repair_prompt
                if request.validation_feedback is not None
                else self.build_prompt
            ),
        )
        turn_id = f"{session.root.name}-turn-{session.turn_count + 1}"
        with self.notes_turn(
            workspace,
            job_id=job.job_id,
            turn_id=turn_id,
            preserve_existing=session.interrupted_turn,
        ):
            result = self._run_turn(
                session,
                workspace=workspace,
                prompt=prompt,
                phase="repair" if request.validation_feedback is not None else "authoring",
                environment=self.direct_capabilities.environment(workspace),
                deadline=request.deadline_monotonic,
            )
        envelope = ControlEnvelope.model_validate(result.value)
        return GenerationDisposition.READY if envelope.action == "submit" else GenerationDisposition.STOP

    def _run_turn(
        self,
        session: _Session,
        *,
        workspace: Path,
        prompt: str,
        phase: str,
        environment: dict[str, str],
        deadline: float | None,
    ) -> LLMResult:
        if session.cancel_event.is_set():
            raise AuthoringProcessCancelled("authoring job was cancelled")
        config = self.llm_config
        if session.adapter is None:
            session.context = AdapterContext(
                environment=environment,
                authoring_cgroup_root=self._cgroup_root,
                package_id=session.package_id,
                on_event=session.event,
                on_session=session.remember_session,
                cancel_event=session.cancel_event,
            )
            session.adapter = self._adapter_factory(config.adapter, session.context)
        else:
            assert session.context is not None
            session.context.environment = environment
        if session.interrupted_turn:
            if session.prompt_file is None:
                raise AuthoringError("interrupted turn has no saved task prompt")
            prompt = (session.root / session.prompt_file).read_text(encoding="utf-8")
            phase = session.phase or phase
        timeout = (
            session.remaining_seconds
            if session.interrupted_turn and session.remaining_seconds is not None
            else self._turn_timeout_seconds
        )
        turn_deadline = _turn_deadline(deadline, timeout)
        if session.resume_notice_pending:
            prompt += (
                "\n\nThis authoring attempt is resuming after an interrupted process. "
                "The existing workspace is the current work product: inspect it, preserve "
                "completed work, and continue from its actual state. Do not restart or "
                "discard valid work merely because the previous process ended."
            )
            session.resume_notice_pending = False
        session.turn_count += 1
        session.remaining_seconds = max(0, turn_deadline - time.monotonic())
        session.budget_updated_monotonic = time.monotonic()
        session.interrupted_turn = False
        session.root.mkdir(parents=True, exist_ok=True)
        prompt_file = session.root / f"prompt-{session.turn_count:02d}-{phase}.md"
        prompt_file.write_text(prompt, encoding="utf-8")
        session.checkpoint(
            state="running",
            phase=phase,
            prompt_file=prompt_file.name,
        )
        try:
            result = session.adapter.run(LLMRequest(
                workspace=workspace,
                prompt=prompt,
                schema=discovery_envelope_schema() if phase == "discovery" else control_envelope_schema(),
                config=config,
                deadline=turn_deadline,
                continuation=session.continuation,
            ))
            session.metrics.append(result.metrics)
            session.continuation = result.continuation
            session.checkpoint(
                state="completed",
                phase=phase,
                prompt_file=prompt_file.name,
            )
            session.budget_updated_monotonic = None
            session.event({"event": "turn_completed", "turn": session.turn_count, "phase": phase})
            session.result("completed", result.value)
            return result
        except AuthoringProcessCancelled as exc:
            metrics = getattr(exc, "metrics", None)
            if isinstance(metrics, TurnMetrics):
                session.metrics.append(metrics)
            session.checkpoint(
                state="interrupted",
                phase=phase,
                prompt_file=prompt_file.name,
            )
            session.budget_updated_monotonic = None
            session.event({"event": "turn_interrupted", "turn": session.turn_count, "phase": phase})
            # The checkpoint, not a prior turn's result, owns recovery.
            raise
        except Exception as exc:
            metrics = getattr(exc, "metrics", None)
            if isinstance(metrics, TurnMetrics):
                session.metrics.append(metrics)
            recoverable = isinstance(exc, LLMError) and exc.recoverable
            session.checkpoint(
                state="retryable" if recoverable else "failed",
                phase=phase,
                prompt_file=prompt_file.name,
            )
            session.budget_updated_monotonic = None
            session.event({"event": "turn_failed", "turn": session.turn_count, "error": type(exc).__name__})
            session.result("failed", {"error": type(exc).__name__}, recoverable=recoverable)
            raise

    def _new_session(
        self, job: JobSnapshot, phase: str, *, cancel_event: Event | None = None
    ) -> _Session:
        session = self._resume_session(job, phase) or _Session(
            job.job_id, job.target_package_id,
            self._run_root / f"job-{job.job_id}-{phase}-{uuid4().hex}",
            llm_config=self.llm_config,
        )
        session.claim_epoch = job.claim_epoch
        if cancel_event is not None:
            session.cancel_event = cancel_event
        with self._sessions_lock:
            if self._closed:
                raise AuthoringError("authoring service is closed")
            self._open_sessions.add(session)
        return session

    def _resume_session(self, job: JobSnapshot, phase: str) -> _Session | None:
        """Only the latest checkpoint decides recovery; events are audit data."""
        roots = sorted(
            self._run_root.glob(f"job-{job.job_id}-{phase}-*"),
            key=lambda path: path.stat().st_mtime_ns,
            reverse=True,
        )
        for root in roots:
            try:
                checkpoint = json.loads((root / "session.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                raise AuthoringError("authoring checkpoint is unreadable") from exc
            try:
                if checkpoint["job_id"] != job.job_id or checkpoint["package_id"] != job.target_package_id:
                    raise ValueError("checkpoint job/package identity changed")
                if checkpoint["state"] not in {"running", "interrupted", "retryable"}:
                    # Never resurrect an older interrupted run after completion.
                    return None
                saved_config = LLMConfig(**checkpoint["config"])
                return _Session(
                    job.job_id, job.target_package_id, root,
                    # Changing CLI/model/effort starts a fresh provider session,
                    # while keeping the candidate, task and remaining deadline.
                    continuation=checkpoint["continuation"] if saved_config == self.llm_config else None,
                    turn_count=checkpoint["turn_count"],
                    llm_config=self.llm_config,
                    checkpoint_state=checkpoint["state"],
                    phase=checkpoint["phase"],
                    prompt_file=checkpoint["prompt_file"],
                    remaining_seconds=checkpoint["remaining_seconds"],
                    metrics=[TurnMetrics(**item) for item in checkpoint["turns"]],
                    resume_notice_pending=True,
                    interrupted_turn=True,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise AuthoringError("authoring checkpoint is invalid") from exc
        return None

    def _close_session(self, session: _Session) -> None:
        try:
            session.close()
        finally:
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

    def _read_global_notes_mode(self) -> GlobalNotesMode:
        with self._database() as db:
            auto = AuthoringPolicyRepository().read(db).global_notes_auto
        return GlobalNotesMode.AUTO if auto else GlobalNotesMode.MANUAL

    @contextmanager
    def _notes_turn(
        self,
        workspace: Path,
        *,
        job_id: int,
        turn_id: str,
        preserve_existing: bool = False,
    ) -> Iterator[None]:
        mode = self._global_notes_mode()
        turn = prepare_global_notes_turn(
            self.direct_capabilities.approved_knowledge_root,
            workspace,
            preserve_existing=preserve_existing,
        )
        primary_error: BaseException | None = None
        try:
            yield
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                review = finish_global_notes_turn(turn, mode)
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
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise ExceptionGroup("authoring adapters could not be closed", failures)


def _turn_deadline(job_deadline: float | None, timeout_seconds: float) -> float:
    deadline = time.monotonic() + timeout_seconds
    if job_deadline is not None:
        deadline = min(deadline, job_deadline)
    if deadline <= time.monotonic():
        raise TimeoutError("authoring deadline has expired")
    return deadline
