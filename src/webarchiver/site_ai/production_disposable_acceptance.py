"""Host-only production authority for disposable Site-AI acceptance.

The model, candidate, public CLI and report are adversarial.  This module is
physically absent from model reference snapshots and accepts evidence only
from one exact, owner-thread-bound OS fixture.  A seal is minted after both the
rollback-only run and complete fixture cleanup; observations never mint one.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
import os
import secrets
from threading import Condition, Lock, Thread, current_thread
import time
from typing import Protocol
import weakref

from webarchiver.site_ai.disposable_acceptance import (
    ACCEPTANCE_WALL_SECONDS,
    CLEANUP_SECONDS,
    AcceptanceCleanup,
    AcceptanceExecutionRequest,
    AcceptanceObservation,
    DisposableAcceptanceCapabilityError,
    DisposableAcceptanceUnavailable,
    _ProductionAdmissionToken,
    _ProductionQualificationBinding,
    _claim_production_admission_for_executor,
    _consume_transferred_production_admission,
    _revoke_production_admission,
)
from webarchiver.site_ai.acceptance_source_set import require_acceptance_source_set


_EXECUTOR_ISSUER = object()
_FIXTURE_ISSUER = object()
_RUN_EVIDENCE_ISSUER = object()
_CLEANUP_EVIDENCE_ISSUER = object()
_STATE_LOCK = Lock()
_CANDIDATE_CLASSIFICATIONS = frozenset(
    {"qualified", "candidate_not_qualified", "candidate_failure"}
)


class _FixtureBackend(Protocol):
    """Effectful backend owned exclusively by one sealed fixture wrapper."""

    def run(
        self,
        request: AcceptanceExecutionRequest,
        binding: _ProductionQualificationBinding,
    ) -> "_FixtureRunEvidence": ...

    def cleanup(self) -> "_FixtureCleanupEvidence": ...

    def emergency_cleanup(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _FixtureRunEvidence:
    """Private business/oracle evidence; never serialized into a receipt."""

    classification: str
    observation: AcceptanceObservation | None
    business_proof: object
    oracle_proof: object
    issuer: object

    def __post_init__(self) -> None:
        if (
            self.issuer is not _RUN_EVIDENCE_ISSUER
            or self.classification not in _CANDIDATE_CLASSIFICATIONS
            or (
                self.observation is not None
                and type(self.observation) is not AcceptanceObservation
            )
            or self.business_proof is None
            or self.oracle_proof is None
            or self.business_proof is self.oracle_proof
            or (
                self.classification == "candidate_failure"
                and self.observation is not None
            )
            or (
                self.classification != "candidate_failure"
                and self.observation is None
            )
        ):
            raise ValueError("production fixture run evidence is unavailable")


@dataclass(frozen=True, slots=True)
class _FixtureCleanupEvidence:
    """Private absence evidence behind one public cleanup projection."""

    cleanup: AcceptanceCleanup
    absence_proof: object
    issuer: object

    def __post_init__(self) -> None:
        if (
            self.issuer is not _CLEANUP_EVIDENCE_ISSUER
            or type(self.cleanup) is not AcceptanceCleanup
            or self.absence_proof is None
        ):
            raise ValueError("production fixture cleanup evidence is unavailable")


class _ProductionFixture:
    """One-use owner-bound wrapper around the real disposable OS fixture."""

    __slots__ = (
        "_backend",
        "_cleanup_lock",
        "_cleanup_state",
        "_issuer",
        "_owner_pid",
        "_owner_thread",
        "_ran",
    )

    def __init__(self, issuer: object, backend: _FixtureBackend) -> None:
        if issuer is not _FIXTURE_ISSUER:
            raise DisposableAcceptanceCapabilityError(
                "production disposable fixture is unavailable"
            )
        for name in ("run", "cleanup", "emergency_cleanup"):
            if not callable(getattr(backend, name, None)):
                raise TypeError("production disposable fixture is invalid")
        self._issuer = issuer
        self._backend = backend
        self._owner_pid = os.getpid()
        self._owner_thread = current_thread()
        self._ran = False
        self._cleanup_lock = Condition()
        self._cleanup_state = "open"

    def _assert_owner(self) -> None:
        if (
            self._issuer is not _FIXTURE_ISSUER
            or self._owner_pid != os.getpid()
            or self._owner_thread is not current_thread()
        ):
            raise DisposableAcceptanceCapabilityError(
                "production disposable fixture is unavailable"
            )

    def run(
        self,
        request: AcceptanceExecutionRequest,
        binding: _ProductionQualificationBinding,
    ) -> _FixtureRunEvidence:
        self._assert_owner()
        with self._cleanup_lock:
            cleanup_state = self._cleanup_state
        if self._ran or cleanup_state != "open":
            raise DisposableAcceptanceCapabilityError(
                "production disposable fixture is unavailable"
            )
        self._ran = True
        evidence = self._backend.run(request, binding)
        if type(evidence) is not _FixtureRunEvidence:
            raise DisposableAcceptanceCapabilityError(
                "production fixture run evidence is unavailable"
            )
        return evidence

    def cleanup(self) -> _FixtureCleanupEvidence:
        self._assert_owner()
        with self._cleanup_lock:
            if self._cleanup_state != "open":
                raise DisposableAcceptanceCapabilityError(
                    "production disposable fixture is unavailable"
                )
            self._cleanup_state = "normal_running"
        try:
            evidence = self._backend.cleanup()
        except BaseException:
            with self._cleanup_lock:
                if self._cleanup_state == "normal_running":
                    self._cleanup_state = "normal_failed"
                self._cleanup_lock.notify_all()
            raise
        if type(evidence) is not _FixtureCleanupEvidence:
            with self._cleanup_lock:
                self._cleanup_state = "normal_failed"
                self._cleanup_lock.notify_all()
            raise DisposableAcceptanceCapabilityError(
                "production fixture cleanup evidence is unavailable"
            )
        with self._cleanup_lock:
            if self._cleanup_state != "normal_running":
                raise DisposableAcceptanceCapabilityError(
                    "production disposable fixture is unavailable"
                )
            self._cleanup_state = (
                "settled" if evidence.cleanup.ready else "normal_failed"
            )
            self._cleanup_lock.notify_all()
        return evidence

    def emergency_cleanup(self) -> None:
        # Finalizers and outer error paths may run on another thread.  Keep
        # this exact fixture process-bound so a forked child cannot touch its
        # parent's guardian.
        if self._issuer is not _FIXTURE_ISSUER or self._owner_pid != os.getpid():
            return
        with self._cleanup_lock:
            deadline = time.monotonic() + CLEANUP_SECONDS
            while self._cleanup_state == "normal_running":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DisposableAcceptanceUnavailable(
                        "production disposable normal cleanup is still running"
                    )
                self._cleanup_lock.wait(timeout=remaining)
            if self._cleanup_state in {"settled", "emergency_running"}:
                return
            self._cleanup_state = "emergency_running"
        try:
            self._backend.emergency_cleanup()
        except BaseException:
            with self._cleanup_lock:
                self._cleanup_state = "emergency_failed"
                self._cleanup_lock.notify_all()
            raise
        else:
            with self._cleanup_lock:
                self._cleanup_state = "settled"
                self._cleanup_lock.notify_all()


class _AttestedCandidateFailure(RuntimeError):
    """Internal signal projected as candidate_failure after cleanup."""


@dataclass(frozen=True, slots=True)
class _SealState:
    owner_pid: int
    owner_thread: Thread
    executor_id: int
    nonce: bytes
    admission: _ProductionAdmissionToken
    binding: _ProductionQualificationBinding
    request: AcceptanceExecutionRequest
    run_evidence: _FixtureRunEvidence
    cleanup_evidence: _FixtureCleanupEvidence
    observation: AcceptanceObservation | None
    cleanup: AcceptanceCleanup
    classification: str
    consumed: bool = False
    transferred: bool = False


@dataclass(frozen=True, slots=True)
class _ExecutorState:
    owner_pid: int
    owner_thread: Thread
    nonce: bytes
    fixture: _ProductionFixture
    finalizer: weakref.finalize
    phase: str = "unbound"
    admission: _ProductionAdmissionToken | None = None
    binding: _ProductionQualificationBinding | None = None
    request: AcceptanceExecutionRequest | None = None
    run_evidence: _FixtureRunEvidence | None = None
    cleanup_evidence: _FixtureCleanupEvidence | None = None
    platform_failure: BaseException | None = None
    cleanup_failure: BaseException | None = None
    classification: str | None = None
    seal: _SealState | None = None


class _ProductionAcceptanceExecutor:
    """Exact built-in executor; direct construction is unavailable."""

    __slots__ = ("_issuer", "_nonce", "__weakref__")

    def __init__(self, issuer: object = None, nonce: bytes | None = None) -> None:
        if issuer is not _EXECUTOR_ISSUER or type(nonce) is not bytes or len(nonce) != 32:
            raise DisposableAcceptanceCapabilityError(
                "production acceptance executor is unavailable"
            )
        self._issuer = issuer
        self._nonce = nonce

    def __repr__(self) -> str:
        return "<_ProductionAcceptanceExecutor>"

    def __reduce__(self) -> object:
        raise DisposableAcceptanceCapabilityError(
            "production acceptance executor is unavailable"
        )

    def run_rollback_only(
        self,
        request: AcceptanceExecutionRequest,
    ) -> AcceptanceObservation:
        if type(request) is not AcceptanceExecutionRequest:
            raise TypeError("production acceptance request is invalid")
        with _STATE_LOCK:
            state = _require_state(self, phase="bound")
            binding = state.binding
            if binding is None or state.admission is None:
                raise DisposableAcceptanceCapabilityError(
                    "production acceptance admission is unavailable"
                )
            if (
                request.candidate.digest != binding.candidate_digest
                or request.target_apex != "www.pixiv.net"
                or request.entry_urls
                != (
                    "https://www.pixiv.net/tags/マリア様がみてる/novels",
                    "https://www.pixiv.net/tags/マリア様がみてる/manga",
                    "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
                )
                or request.target_subject != "マリア様がみてる"
                or request.wall_seconds != 120.0
                or request.slice_wall_seconds != 30.0
                or request.cleanup_seconds != 30.0
            ):
                raise DisposableAcceptanceCapabilityError(
                    "production acceptance request is unavailable"
                )
            _EXECUTOR_STATES[self] = replace(
                state,
                phase="running",
                request=request,
            )
        try:
            run_evidence = state.fixture.run(request, binding)
        except BaseException as exc:
            with _STATE_LOCK:
                current = _EXECUTOR_STATES.get(self)
                if current is not None:
                    _EXECUTOR_STATES[self] = replace(
                        current,
                        phase="run_platform_failure",
                        platform_failure=exc,
                    )
            raise
        with _STATE_LOCK:
            current = _require_state(self, phase="running")
            _EXECUTOR_STATES[self] = replace(
                current,
                phase="ran",
                run_evidence=run_evidence,
            )
        if run_evidence.classification == "candidate_failure":
            raise _AttestedCandidateFailure("candidate execution failed")
        assert run_evidence.observation is not None
        return run_evidence.observation

    def cleanup(self) -> AcceptanceCleanup:
        with _STATE_LOCK:
            state = _require_state(
                self,
                phases={"ran", "run_platform_failure"},
            )
            _EXECUTOR_STATES[self] = replace(state, phase="cleaning")
        try:
            cleanup_evidence = state.fixture.cleanup()
        except BaseException as exc:
            with _STATE_LOCK:
                current = _EXECUTOR_STATES.get(self)
                if current is not None:
                    _EXECUTOR_STATES[self] = replace(
                        current,
                        phase="cleanup_failure",
                        cleanup_failure=exc,
                    )
            raise

        with _STATE_LOCK:
            current = _require_state(self, phase="cleaning")
            run_evidence = current.run_evidence
            if current.platform_failure is not None:
                classification = "platform_failure"
            elif run_evidence is None:
                classification = "measurement_integrity_failure"
            elif not cleanup_evidence.cleanup.ready:
                classification = "cleanup_failure"
            else:
                classification = run_evidence.classification
            attested_cleanup = bool(
                classification in _CANDIDATE_CLASSIFICATIONS
                and cleanup_evidence.cleanup.ready
                and current.admission is not None
                and current.binding is not None
                and current.request is not None
                and run_evidence is not None
            )
            _EXECUTOR_STATES[self] = replace(
                current,
                # Outer wall-clock measurement is not known until this method
                # returns.  This is cleanup evidence, not yet a seal.
                phase="cleanup_attested" if attested_cleanup else classification,
                cleanup_evidence=cleanup_evidence,
                classification=classification,
                seal=None,
            )
            if cleanup_evidence.cleanup.ready:
                current.finalizer.detach()
        return cleanup_evidence.cleanup


_EXECUTOR_STATES: weakref.WeakKeyDictionary[
    _ProductionAcceptanceExecutor,
    _ExecutorState,
] = weakref.WeakKeyDictionary()


def _prepare_production_fork() -> None:
    _STATE_LOCK.acquire()


def _finish_production_fork_parent() -> None:
    _STATE_LOCK.release()


def _clear_inherited_production_authority() -> None:
    global _EXECUTOR_STATES, _STATE_LOCK
    _EXECUTOR_STATES.clear()
    _EXECUTOR_STATES = weakref.WeakKeyDictionary()
    _STATE_LOCK = Lock()


os.register_at_fork(
    before=_prepare_production_fork,
    after_in_parent=_finish_production_fork_parent,
    after_in_child=_clear_inherited_production_authority,
)


def _require_state(
    executor: _ProductionAcceptanceExecutor,
    *,
    phase: str | None = None,
    phases: set[str] | None = None,
) -> _ExecutorState:
    state = _EXECUTOR_STATES.get(executor)
    allowed = {phase} if phase is not None else phases
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not current_thread()
        or not secrets.compare_digest(state.nonce, executor._nonce)
        or (allowed is not None and state.phase not in allowed)
    ):
        raise DisposableAcceptanceCapabilityError(
            "production acceptance executor is unavailable"
        )
    return state


def _create_production_fixture() -> _ProductionFixture:
    """Create the real fixture lazily; missing prerequisites fail closed."""

    from webarchiver.site_ai.production_disposable_fixture import (
        build_production_disposable_fixture_backend,
    )

    backend = build_production_disposable_fixture_backend(
        run_evidence_factory=lambda **values: _FixtureRunEvidence(
            issuer=_RUN_EVIDENCE_ISSUER,
            **values,
        ),
        cleanup_evidence_factory=lambda **values: _FixtureCleanupEvidence(
            issuer=_CLEANUP_EVIDENCE_ISSUER,
            **values,
        ),
    )
    return _ProductionFixture(_FIXTURE_ISSUER, backend)


def build_production_disposable_executor() -> _ProductionAcceptanceExecutor:
    """Establish one complete unbound OS fixture or fail before admission."""

    try:
        fixture = _create_production_fixture()
    except DisposableAcceptanceUnavailable:
        raise
    except BaseException as exc:
        raise DisposableAcceptanceUnavailable(
            "production disposable OS fixture is unavailable"
        ) from exc
    nonce = secrets.token_bytes(32)
    executor = _ProductionAcceptanceExecutor(_EXECUTOR_ISSUER, nonce)
    finalizer = weakref.finalize(executor, fixture.emergency_cleanup)
    state = _ExecutorState(
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        nonce=nonce,
        fixture=fixture,
        finalizer=finalizer,
    )
    try:
        with _STATE_LOCK:
            if executor in _EXECUTOR_STATES:
                raise DisposableAcceptanceCapabilityError(
                    "production acceptance executor is unavailable"
                )
            _EXECUTOR_STATES[executor] = state
    except BaseException:
        finalizer.detach()
        fixture.emergency_cleanup()
        raise
    return executor


def _bind_production_acceptance_admission(
    executor: object,
    admission: object,
    binding: object,
) -> None:
    if (
        type(executor) is not _ProductionAcceptanceExecutor
        or type(admission) is not _ProductionAdmissionToken
        or type(binding) is not _ProductionQualificationBinding
    ):
        raise DisposableAcceptanceCapabilityError(
            "production acceptance admission is unavailable"
        )
    _claim_production_admission_for_executor(
        admission,
        executor=executor,
        binding=binding,
    )
    try:
        with _STATE_LOCK:
            state = _require_state(executor, phase="unbound")
            _EXECUTOR_STATES[executor] = replace(
                state,
                phase="bound",
                admission=admission,
                binding=binding,
            )
    except BaseException:
        _revoke_production_admission(admission)
        raise


def _consume_production_acceptance_seal(
    executor: object,
    binding: object,
    observation: object,
    cleanup: object,
    *,
    execution_failed: object,
    cleanup_failed: object,
    live_elapsed_seconds: object,
    cleanup_elapsed_seconds: object,
) -> str:
    if (
        type(executor) is not _ProductionAcceptanceExecutor
        or type(binding) is not _ProductionQualificationBinding
        or (observation is not None and type(observation) is not AcceptanceObservation)
        or type(cleanup) is not AcceptanceCleanup
        or type(execution_failed) is not bool
        or type(cleanup_failed) is not bool
        or type(live_elapsed_seconds) not in {int, float}
        or isinstance(live_elapsed_seconds, bool)
        or type(cleanup_elapsed_seconds) not in {int, float}
        or isinstance(cleanup_elapsed_seconds, bool)
    ):
        raise DisposableAcceptanceCapabilityError(
            "production acceptance seal is unavailable"
        )
    live_elapsed = float(live_elapsed_seconds)
    cleanup_elapsed = float(cleanup_elapsed_seconds)
    if (
        not math.isfinite(live_elapsed)
        or not math.isfinite(cleanup_elapsed)
        or live_elapsed < 0
        or cleanup_elapsed < 0
        or live_elapsed > ACCEPTANCE_WALL_SECONDS
        or cleanup_elapsed > CLEANUP_SECONDS
        or cleanup_failed
        or not cleanup.ready
    ):
        raise DisposableAcceptanceCapabilityError(
            "production acceptance seal is unavailable"
        )
    require_acceptance_source_set(binding.acceptance_source_set_sha256)
    with _STATE_LOCK:
        state = _require_state(executor, phase="cleanup_attested")
        run_evidence = state.run_evidence
        cleanup_evidence = state.cleanup_evidence
        classification = state.classification
        if (
            run_evidence is None
            or cleanup_evidence is None
            or state.admission is None
            or state.binding is not binding
            or state.request is None
            or run_evidence.observation is not observation
            or cleanup_evidence.cleanup is not cleanup
            or classification not in _CANDIDATE_CLASSIFICATIONS
            or (
                classification == "candidate_failure"
                and execution_failed is not True
            )
            or (
                classification != "candidate_failure"
                and execution_failed is not False
            )
        ):
            raise DisposableAcceptanceCapabilityError(
                "production acceptance seal is unavailable"
            )
        seal = _SealState(
            owner_pid=state.owner_pid,
            owner_thread=state.owner_thread,
            executor_id=id(executor),
            nonce=state.nonce,
            admission=state.admission,
            binding=binding,
            request=state.request,
            run_evidence=run_evidence,
            cleanup_evidence=cleanup_evidence,
            observation=observation,
            cleanup=cleanup,
            classification=classification,
        )
        _EXECUTOR_STATES[executor] = replace(
            state,
            phase="consuming",
            seal=seal,
        )
    try:
        _consume_transferred_production_admission(
            seal.admission,
            executor=executor,
            binding=binding,
        )
        require_acceptance_source_set(binding.acceptance_source_set_sha256)
    except BaseException:
        with _STATE_LOCK:
            _EXECUTOR_STATES.pop(executor, None)
        raise
    with _STATE_LOCK:
        current = _require_state(executor, phase="consuming")
        if current.seal is not seal:
            _EXECUTOR_STATES.pop(executor, None)
            raise DisposableAcceptanceCapabilityError(
                "production acceptance seal is unavailable"
            )
        _EXECUTOR_STATES[executor] = replace(
            current,
            phase="consumed",
            seal=replace(seal, consumed=True),
        )
    return seal.classification


def _claim_consumed_production_acceptance_binding(
    executor: object,
    binding: object,
) -> None:
    if (
        type(executor) is not _ProductionAcceptanceExecutor
        or type(binding) is not _ProductionQualificationBinding
    ):
        raise DisposableAcceptanceCapabilityError(
            "production acceptance seal is unavailable"
        )
    require_acceptance_source_set(binding.acceptance_source_set_sha256)
    with _STATE_LOCK:
        state = _EXECUTOR_STATES.get(executor)
        seal = None if state is None else state.seal
        if (
            state is None
            or state.owner_pid != os.getpid()
            or state.owner_thread is not current_thread()
            or state.phase != "consumed"
            or not secrets.compare_digest(state.nonce, executor._nonce)
            or seal is None
            or seal.executor_id != id(executor)
            or seal.owner_pid != state.owner_pid
            or seal.owner_thread is not state.owner_thread
            or not secrets.compare_digest(seal.nonce, executor._nonce)
            or seal.binding is not binding
            or seal.classification != "qualified"
            or seal.observation is None
            or seal.request.candidate.digest != binding.candidate_digest
            or not seal.consumed
            or seal.transferred
        ):
            raise DisposableAcceptanceCapabilityError(
                "production acceptance seal is unavailable"
            )
        _EXECUTOR_STATES.pop(executor, None)
    require_acceptance_source_set(binding.acceptance_source_set_sha256)


def _revoke_production_acceptance_seal(executor: object) -> None:
    if type(executor) is not _ProductionAcceptanceExecutor:
        return
    with _STATE_LOCK:
        state = _EXECUTOR_STATES.pop(executor, None)
    if state is None:
        return
    cleanup_failure: BaseException | None = None
    if (
        state.cleanup_evidence is None
        or not state.cleanup_evidence.cleanup.ready
    ):
        try:
            state.fixture.emergency_cleanup()
        except BaseException as exc:
            cleanup_failure = exc
    if state.admission is not None:
        _revoke_production_admission(state.admission)
    if cleanup_failure is not None:
        raise DisposableAcceptanceUnavailable(
            "production disposable emergency cleanup failed"
        ) from cleanup_failure


__all__: list[str] = []
