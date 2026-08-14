"""Report-bound, rollback-only acceptance boundary for Site-AI candidates.

This module deliberately stops short of publication.  It admits only the final
candidate named by a completed real-generation report, copies that immutable
tree into host memory through the existing read-only review capability, and
issues a process-local one-use capability to a rollback-only executor.

The executor interface contains no workflow runner, candidate selector,
repository, release store, runtime pointer, arbitrary command, SQL, URL,
subject or proxy input.  A production adapter must exercise the ordinary
supervisor/helper/DB-broker stack in disposable resources and prove cleanup.
Only bounded counters, booleans and digests cross the receipt boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
from threading import Lock, Thread, current_thread
import time
from typing import Protocol

from webarchiver.site_ai.authoring_tool_contract import (
    SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
)
from webarchiver.site_ai.acceptance_source_set import (
    ACCEPTANCE_SOURCE_SET_PROFILE,
    AcceptanceSourceSetError,
    capture_acceptance_source_set,
    require_acceptance_source_set,
)
from webarchiver.site_ai.candidate_review_isolation import (
    AWAITING_CANDIDATE_READ_MAX_BYTES,
    CandidateReviewIsolationError,
    list_awaiting_report_candidate,
    open_awaiting_report_candidate,
    read_awaiting_report_candidate,
)
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry

DISPOSABLE_ACCEPTANCE_PROFILE = "webarchiver-site-ai-disposable-acceptance-v1"
DISPOSABLE_CLEANUP_PROFILE = "webarchiver-site-ai-disposable-cleanup-v1"
GENERATION_REPORT_PROFILE = "webarchiver-site-ai-real-generation-v1"

GENERATION_TIMEOUT_SECONDS = 5_400
ACCEPTANCE_WALL_SECONDS = 120.0
SLICE_WALL_SECONDS = 30.0
CLEANUP_SECONDS = 30.0
QUALIFICATION_PLAN_PROBE_ATTEMPTS = 6
QUALIFICATION_PLAN_PROBES_PER_ENTRY = 2

_MODELS = frozenset({"gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol"})
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max", "ultra"})
_ROUND_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_REPORT_MAX_BYTES = 8 * 1024 * 1024
_HARNESS_MAX_BYTES = 1024 * 1024
_COUNTER_MAX = 10**12
_PRODUCTION_OUTCOME_CLASSIFICATIONS = frozenset(
    {
        "qualified",
        "candidate_not_qualified",
        "candidate_failure",
        "platform_failure",
        "cleanup_failure",
        "measurement_integrity_failure",
    }
)
_ISSUER = object()
_CAPABILITY_LOCK = Lock()
_CAPABILITIES: dict["DisposableAcceptanceCapability", "_CapabilityState"] = {}
_PRODUCTION_QUALIFICATION_ISSUER = object()
_PRODUCTION_QUALIFICATION_LOCK = Lock()
_PRODUCTION_QUALIFICATIONS: dict[
    "_ProductionQualification", "_ProductionQualificationState"
] = {}
_ACTIVE_PRODUCTION_BINDINGS: dict[int, "_ActiveProductionBindingState"] = {}
_PRODUCTION_ADMISSION_ISSUER = object()
_PRODUCTION_ADMISSIONS: dict[
    "_ProductionAdmissionToken", "_ProductionAdmissionState"
] = {}
_CAPABILITY_PRODUCTION_ADMISSIONS: dict[
    "DisposableAcceptanceCapability", "_ProductionAdmissionToken"
] = {}


def _prepare_acceptance_fork() -> None:
    """Freeze both authority registries in one documented lock order."""

    _CAPABILITY_LOCK.acquire()
    _PRODUCTION_QUALIFICATION_LOCK.acquire()


def _finish_acceptance_fork_parent() -> None:
    _PRODUCTION_QUALIFICATION_LOCK.release()
    _CAPABILITY_LOCK.release()


def _clear_inherited_acceptance_authority() -> None:
    """Drop authority and replace possibly inherited locked mutexes."""

    global _CAPABILITY_LOCK, _PRODUCTION_QUALIFICATION_LOCK
    _CAPABILITIES.clear()
    _PRODUCTION_QUALIFICATIONS.clear()
    _ACTIVE_PRODUCTION_BINDINGS.clear()
    _PRODUCTION_ADMISSIONS.clear()
    _CAPABILITY_PRODUCTION_ADMISSIONS.clear()
    _CAPABILITY_LOCK = Lock()
    _PRODUCTION_QUALIFICATION_LOCK = Lock()


os.register_at_fork(
    before=_prepare_acceptance_fork,
    after_in_parent=_finish_acceptance_fork_parent,
    after_in_child=_clear_inherited_acceptance_authority,
)

# The current real-generation harness is deliberately site-neutral in its
# prompt, but its host-owned target fixture is fixed.  The report predates an
# explicit target_spec field, so admission binds both this canonical spec and
# the exact current harness digest.  A changed target/harness therefore needs
# a newly generated report; it cannot be supplied by this CLI.
_TARGET_SPEC = {
    "apex": "www.pixiv.net",
    "entry_urls": [
        "https://www.pixiv.net/tags/マリア様がみてる/novels",
        "https://www.pixiv.net/tags/マリア様がみてる/manga",
        "https://www.pixiv.net/tags/マリア様がみてる/illustrations",
    ],
    "subject": "マリア様がみてる",
}
_TARGET_SPEC_SHA256 = hashlib.sha256(
    json.dumps(
        _TARGET_SPEC,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()

# Exact host contract bound into every matrix unlock.  The implementation
# module may evolve internally, but a changed qualification requirement must
# change this canonical document and therefore its digest.
_PRODUCTION_ACCEPTANCE_CONTRACT = {
    "profile": "webarchiver-site-ai-production-qualification-v1",
    "validation_invocations": 1,
    "entry_url_count": 3,
    "qualification_plan_probes_per_entry_url": (QUALIFICATION_PLAN_PROBES_PER_ENTRY),
    "qualification_plan_probe_attempts_total": (QUALIFICATION_PLAN_PROBE_ATTEMPTS),
    "slice_wall_seconds": SLICE_WALL_SECONDS,
    "live_wall_seconds": ACCEPTANCE_WALL_SECONDS,
    "cleanup_wall_seconds": CLEANUP_SECONDS,
    "transaction": "brokered-settled-committable-readback-before-rollback",
    "cleanup": "database-roles-files-cgroup-process-socket-publication-absence",
    "outcome_classifications": sorted(_PRODUCTION_OUTCOME_CLASSIFICATIONS),
}
_PRODUCTION_ACCEPTANCE_CONTRACT_SHA256 = hashlib.sha256(
    json.dumps(
        _PRODUCTION_ACCEPTANCE_CONTRACT,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
).hexdigest()


class DisposableAcceptanceError(RuntimeError):
    """A candidate could not be admitted or evaluated safely."""


class DisposableAcceptanceCapabilityError(DisposableAcceptanceError):
    """A rollback-only execution lacked a live one-use capability."""


class DisposableAcceptanceUnavailable(DisposableAcceptanceError):
    """The production disposable adapter is not available."""


class DisposableAcceptanceCapability:
    """Opaque, issuing-thread-bound authority for one acceptance execution."""

    __slots__ = ("_issuer",)

    def __init__(self, issuer: object = None) -> None:
        if issuer is not _ISSUER:
            raise DisposableAcceptanceCapabilityError(
                "disposable acceptance capability is unavailable"
            )
        self._issuer = issuer

    def __repr__(self) -> str:
        return "<DisposableAcceptanceCapability>"

    def __reduce__(self) -> object:
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )


class _ProductionQualification:
    """Opaque same-process authority minted only by the excluded evaluator."""

    __slots__ = ("_issuer", "_nonce")

    def __init__(self, issuer: object = None, nonce: bytes | None = None) -> None:
        if (
            issuer is not _PRODUCTION_QUALIFICATION_ISSUER
            or type(nonce) is not bytes
            or len(nonce) != 32
        ):
            raise DisposableAcceptanceCapabilityError(
                "production qualification is unavailable"
            )
        self._issuer = issuer
        self._nonce = nonce

    def __repr__(self) -> str:
        return "<_ProductionQualification>"

    def __reduce__(self) -> object:
        raise DisposableAcceptanceCapabilityError(
            "production qualification is unavailable"
        )


class _ProductionAdmissionToken:
    """Opaque transfer from one live report admission into exact execution."""

    __slots__ = ("_issuer", "_nonce")

    def __init__(self, issuer: object = None, nonce: bytes | None = None) -> None:
        if (
            issuer is not _PRODUCTION_ADMISSION_ISSUER
            or type(nonce) is not bytes
            or len(nonce) != 32
        ):
            raise DisposableAcceptanceCapabilityError(
                "production admission is unavailable"
            )
        self._issuer = issuer
        self._nonce = nonce

    def __repr__(self) -> str:
        return "<_ProductionAdmissionToken>"

    def __reduce__(self) -> object:
        raise DisposableAcceptanceCapabilityError("production admission is unavailable")


@dataclass(frozen=True, slots=True)
class _ProductionQualificationBinding:
    """Only immutable digests cross from acceptance into the matrix gate."""

    generation_report_sha256: str
    harness_sha256: str
    acceptance_source_set_sha256: str
    candidate_digest: str
    target_spec_sha256: str
    acceptance_contract_sha256: str

    def __post_init__(self) -> None:
        for value in (
            self.generation_report_sha256,
            self.harness_sha256,
            self.acceptance_source_set_sha256,
            self.candidate_digest,
            self.target_spec_sha256,
            self.acceptance_contract_sha256,
        ):
            if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
                raise ValueError("production qualification binding is invalid")


@dataclass(frozen=True, slots=True)
class _ProductionQualificationState:
    owner_pid: int
    owner_thread: Thread
    nonce: bytes
    binding: _ProductionQualificationBinding


@dataclass(frozen=True, slots=True)
class _ActiveProductionBindingState:
    binding: _ProductionQualificationBinding
    owner_pid: int
    owner_thread: Thread
    claimed: bool = False


@dataclass(frozen=True, slots=True)
class _ProductionAdmissionState:
    owner_pid: int
    owner_thread: Thread
    nonce: bytes
    capability: DisposableAcceptanceCapability
    capability_state: "_CapabilityState"
    executor: object
    binding: _ProductionQualificationBinding
    transferred: bool = False
    claimed: bool = False


@dataclass(frozen=True, slots=True)
class AcceptanceIdentity:
    round: str
    model: str
    reasoning_effort: str

    def __post_init__(self) -> None:
        if type(self.round) is not str or _ROUND_RE.fullmatch(self.round) is None:
            raise ValueError("generation round is invalid")
        if type(self.model) is not str or self.model not in _MODELS:
            raise ValueError("generation model is invalid")
        if (
            type(self.reasoning_effort) is not str
            or self.reasoning_effort not in _EFFORTS
        ):
            raise ValueError("generation reasoning effort is invalid")


@dataclass(frozen=True, slots=True)
class AcceptanceExecutionRequest:
    """Host-only immutable input to a rollback-only production adapter."""

    candidate: PackageTree
    apex_domain_id: int
    target_apex: str
    target_subject: str
    entry_urls: tuple[str, ...]
    qualification_plan_probe_attempts: int = QUALIFICATION_PLAN_PROBE_ATTEMPTS
    qualification_plan_probes_per_entry: int = QUALIFICATION_PLAN_PROBES_PER_ENTRY
    wall_seconds: float = ACCEPTANCE_WALL_SECONDS
    slice_wall_seconds: float = SLICE_WALL_SECONDS
    cleanup_seconds: float = CLEANUP_SECONDS


@dataclass(frozen=True, slots=True)
class AcceptanceObservation:
    """Value-free evidence returned by the production rollback adapter."""

    production_runtime: bool
    targets_exercised: int
    qualification_plan_probe_attempts: int
    successful_qualification_plan_probe_attempts: int
    durable_content: bool
    fetch_time: bool
    invocations: int = 1
    budget_exhausted: bool = False
    budget_exhausted_reason: str | None = None
    new_table_count: int = 0
    saved_row_count: int = 0
    artifact_count: int = 0
    capture_count: int = 0
    crawl_plan_count: int = 0

    def __post_init__(self) -> None:
        for name in ("production_runtime", "durable_content", "fetch_time"):
            if type(getattr(self, name)) is not bool:
                raise ValueError("acceptance observation boolean is invalid")
        if type(self.budget_exhausted) is not bool:
            raise ValueError("acceptance budget evidence is invalid")
        for name in (
            "targets_exercised",
            "qualification_plan_probe_attempts",
            "successful_qualification_plan_probe_attempts",
            "invocations",
            "new_table_count",
            "saved_row_count",
            "artifact_count",
            "capture_count",
            "crawl_plan_count",
        ):
            _bounded_counter(getattr(self, name), label=name)
        if (
            self.successful_qualification_plan_probe_attempts
            > self.qualification_plan_probe_attempts
        ):
            raise ValueError("successful qualification probes exceed attempts")
        if self.qualification_plan_probe_attempts > QUALIFICATION_PLAN_PROBE_ATTEMPTS:
            raise ValueError("qualification plan-probe budget was exceeded")
        reason = self.budget_exhausted_reason
        if reason is not None and (
            type(reason) is not str or _TOKEN_RE.fullmatch(reason) is None
        ):
            raise ValueError("acceptance budget reason is invalid")
        if not self.budget_exhausted and reason is not None:
            raise ValueError("non-exhausted acceptance has a budget reason")


@dataclass(frozen=True, slots=True)
class AcceptanceCleanup:
    """Complete absence proof for all disposable acceptance resources."""

    database_absent: bool
    roles_absent: bool
    verified_role_count: int
    candidate_absent: bool
    release_absent: bool
    runtime_root_absent: bool
    invocation_root_absent: bool
    artifact_root_absent: bool
    cgroup_empty: bool
    processes_absent: bool
    sockets_absent: bool
    accepted_ref_unchanged: bool
    runtime_pointer_unchanged: bool

    def __post_init__(self) -> None:
        for name in (
            "database_absent",
            "roles_absent",
            "candidate_absent",
            "release_absent",
            "runtime_root_absent",
            "invocation_root_absent",
            "artifact_root_absent",
            "cgroup_empty",
            "processes_absent",
            "sockets_absent",
            "accepted_ref_unchanged",
            "runtime_pointer_unchanged",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError("acceptance cleanup boolean is invalid")
        if type(self.verified_role_count) is not int or not (
            0 <= self.verified_role_count <= 4
        ):
            raise ValueError("acceptance cleanup role count is invalid")

    @property
    def ready(self) -> bool:
        return bool(
            self.database_absent
            and self.roles_absent
            and self.verified_role_count == 4
            and self.candidate_absent
            and self.release_absent
            and self.runtime_root_absent
            and self.invocation_root_absent
            and self.artifact_root_absent
            and self.cgroup_empty
            and self.processes_absent
            and self.sockets_absent
            and self.accepted_ref_unchanged
            and self.runtime_pointer_unchanged
        )


class RollbackOnlyAcceptanceExecutor(Protocol):
    """Narrow adapter implemented by the disposable production fixture."""

    def run_rollback_only(
        self,
        request: AcceptanceExecutionRequest,
    ) -> AcceptanceObservation: ...

    def cleanup(self) -> AcceptanceCleanup: ...


@dataclass(frozen=True, slots=True)
class _LoadedReport:
    document: Mapping[str, object]
    sha256: str


@dataclass(frozen=True, slots=True)
class _CapabilityState:
    owner_pid: int
    owner_thread: Thread
    identity: AcceptanceIdentity
    report_sha256: str
    harness_sha256: str
    acceptance_source_set_sha256: str
    candidate: PackageTree
    candidate_bytes: int
    apex_domain_id: int


@dataclass(frozen=True, slots=True)
class _AcceptanceExecutionFacts:
    observation: AcceptanceObservation | None
    cleanup: AcceptanceCleanup | None
    execution_failed: bool
    cleanup_failed: bool
    started_at: datetime
    live_elapsed_seconds: float
    cleanup_elapsed_seconds: float


@contextmanager
def admit_disposable_acceptance(
    report_path: str | Path,
    *,
    identity: AcceptanceIdentity,
) -> Iterator[DisposableAcceptanceCapability]:
    """Admit the final report candidate and issue one rollback-only capability."""

    if not isinstance(identity, AcceptanceIdentity):
        raise TypeError("acceptance identity is required")
    report = Path(report_path).expanduser().absolute()
    harness_before = _current_harness_sha256()
    acceptance_source_set_before = _current_acceptance_source_set_sha256()
    loaded_before = _load_report(report)
    apex_domain_id = _require_generation_binding(
        loaded_before.document,
        identity=identity,
        harness_sha256=harness_before,
    )

    try:
        with open_awaiting_report_candidate(report) as read_capability:
            # The shared context above owns the complete awaiting-review,
            # preflight, epoch, inventory and source-immutability admission.
            loaded = _load_report(report)
            if loaded.sha256 != loaded_before.sha256:
                raise DisposableAcceptanceError(
                    "generation report changed during acceptance admission"
                )
            listing = list_awaiting_report_candidate(read_capability)
            entries: list[PackageTreeEntry] = []
            for file in listing.files:
                offset = 0
                payload = bytearray()
                while offset < file.byte_count:
                    chunk = read_awaiting_report_candidate(
                        read_capability,
                        file.path,
                        offset=offset,
                        max_bytes=min(
                            AWAITING_CANDIDATE_READ_MAX_BYTES,
                            file.byte_count - offset,
                        ),
                    )
                    if not chunk:
                        raise DisposableAcceptanceError(
                            "awaiting candidate ended before its inventory"
                        )
                    payload.extend(chunk)
                    offset += len(chunk)
                if read_awaiting_report_candidate(
                    read_capability,
                    file.path,
                    offset=file.byte_count,
                    max_bytes=1,
                ):
                    raise DisposableAcceptanceError(
                        "awaiting candidate exceeds its inventory"
                    )
                entries.append(
                    PackageTreeEntry(
                        path=file.path,
                        mode=file.mode,
                        data=bytes(payload),
                    )
                )
            tree = PackageTree.from_entries(entries)
            if (
                len(tree.entries) != listing.file_count
                or sum(len(entry.data) for entry in tree.entries) != listing.total_bytes
                or tree.digest != _report_candidate_digest(loaded.document)
            ):
                raise DisposableAcceptanceError(
                    "awaiting candidate does not match its report binding"
                )
            state = _CapabilityState(
                owner_pid=os.getpid(),
                owner_thread=current_thread(),
                identity=identity,
                report_sha256=loaded.sha256,
                harness_sha256=harness_before,
                acceptance_source_set_sha256=acceptance_source_set_before,
                candidate=tree,
                candidate_bytes=listing.total_bytes,
                apex_domain_id=apex_domain_id,
            )
            capability = _issue_capability(state)
            try:
                yield capability
            finally:
                _revoke_capability(capability)
                if (
                    _current_acceptance_source_set_sha256()
                    != acceptance_source_set_before
                ):
                    raise DisposableAcceptanceError(
                        "acceptance source set changed during acceptance"
                    )
                if _current_harness_sha256() != harness_before:
                    raise DisposableAcceptanceError(
                        "generation harness changed during acceptance"
                    )
    except CandidateReviewIsolationError as exc:
        raise DisposableAcceptanceError(
            "generation report candidate is not admissible"
        ) from exc


def execute_disposable_acceptance(
    capability: DisposableAcceptanceCapability,
    executor: RollbackOnlyAcceptanceExecutor,
    *,
    clock: object = time.monotonic,
) -> dict[str, object]:
    """Consume one capability, execute rollback-only work, and build a receipt.

    Ordinary execution/cleanup failures are projected to fixed low-cardinality
    states.  ``BaseException`` values still propagate after cleanup so an
    interrupt or forced termination can never publish an apparent verdict.
    """

    state = _peek_capability_state(capability)
    facts = _execute_disposable_acceptance_facts(
        capability,
        executor,
        clock=clock,
    )
    return _receipt(
        state,
        observation=facts.observation,
        cleanup=facts.cleanup,
        execution_failed=facts.execution_failed,
        cleanup_failed=facts.cleanup_failed,
        started_at=facts.started_at,
        live_elapsed_seconds=facts.live_elapsed_seconds,
        cleanup_elapsed_seconds=facts.cleanup_elapsed_seconds,
    )


def _execute_disposable_acceptance_facts(
    capability: DisposableAcceptanceCapability,
    executor: RollbackOnlyAcceptanceExecutor,
    *,
    clock: object = time.monotonic,
) -> _AcceptanceExecutionFacts:
    """Shared execution mechanics; this helper never decides qualification."""

    state = _consume_capability(capability)
    run = getattr(executor, "run_rollback_only", None)
    cleanup = getattr(executor, "cleanup", None)
    if not callable(cleanup):
        # There is no cleanup operation that can be attempted on this object.
        raise TypeError("rollback-only acceptance executor is invalid")
    setup_failure: BaseException | None = None
    started_clock = 0.0
    try:
        if not callable(run):
            raise TypeError("rollback-only acceptance executor is invalid")
        if not callable(clock):
            raise TypeError("acceptance clock is invalid")
        started_clock = float(clock())
        if not math.isfinite(started_clock):
            raise ValueError("acceptance clock is invalid")
    except BaseException as exc:
        setup_failure = exc
    if setup_failure is not None:
        failures = [setup_failure]
        try:
            cleanup_result = cleanup()
            if type(cleanup_result) is not AcceptanceCleanup:
                raise TypeError("acceptance executor returned invalid cleanup proof")
        except BaseException as exc:
            failures.append(exc)
        _raise_acceptance_failures(
            "acceptance setup and cleanup failed",
            failures,
        )
        raise AssertionError("unreachable")
    started_at = datetime.now(UTC)
    observation: AcceptanceObservation | None = None
    execution_failed = False
    interrupted: BaseException | None = None
    live_finished_clock: float | None = None
    cleanup_finished_clock: float | None = None
    try:
        try:
            value = run(
                AcceptanceExecutionRequest(
                    candidate=state.candidate,
                    apex_domain_id=state.apex_domain_id,
                    target_apex=str(_TARGET_SPEC["apex"]),
                    target_subject=str(_TARGET_SPEC["subject"]),
                    entry_urls=tuple(str(url) for url in _TARGET_SPEC["entry_urls"]),
                )
            )
            if type(value) is not AcceptanceObservation:
                raise TypeError("acceptance executor returned invalid evidence")
            observation = value
        except Exception:
            execution_failed = True
        except BaseException as exc:
            interrupted = exc
    finally:
        try:
            live_finished_clock = _read_acceptance_clock(
                clock,
                minimum=started_clock,
            )
        except BaseException as exc:
            interrupted = _combine_acceptance_interruptions(interrupted, exc)
        cleanup_value: AcceptanceCleanup | None = None
        cleanup_failed = False
        try:
            cleanup_result = cleanup()
            if type(cleanup_result) is not AcceptanceCleanup:
                raise TypeError("acceptance executor returned invalid cleanup proof")
            cleanup_value = cleanup_result
            cleanup_failed = not cleanup_result.ready
        except Exception:
            cleanup_failed = True
        except BaseException as exc:
            interrupted = _combine_acceptance_interruptions(interrupted, exc)
        try:
            cleanup_finished_clock = _read_acceptance_clock(
                clock,
                minimum=(
                    live_finished_clock
                    if live_finished_clock is not None
                    else started_clock
                ),
            )
        except BaseException as exc:
            interrupted = _combine_acceptance_interruptions(interrupted, exc)
    if interrupted is not None:
        raise interrupted
    assert live_finished_clock is not None and cleanup_finished_clock is not None
    live_elapsed = live_finished_clock - started_clock
    cleanup_elapsed = cleanup_finished_clock - live_finished_clock
    if live_elapsed > ACCEPTANCE_WALL_SECONDS:
        execution_failed = True
    if cleanup_elapsed > CLEANUP_SECONDS:
        cleanup_failed = True
    return _AcceptanceExecutionFacts(
        observation=observation,
        cleanup=cleanup_value,
        execution_failed=execution_failed,
        cleanup_failed=cleanup_failed,
        started_at=started_at,
        live_elapsed_seconds=live_elapsed,
        cleanup_elapsed_seconds=cleanup_elapsed,
    )


def _read_acceptance_clock(
    clock: Callable[[], object],
    *,
    minimum: float,
) -> float:
    value = float(clock())
    if not math.isfinite(value) or value < minimum:
        raise ValueError("acceptance clock is invalid")
    return value


def _combine_acceptance_interruptions(
    current: BaseException | None,
    added: BaseException,
) -> BaseException:
    if current is None:
        return added
    return BaseExceptionGroup(
        "acceptance execution, timing, or cleanup failed",
        [current, added],
    )


def _raise_acceptance_failures(
    message: str,
    failures: list[BaseException],
) -> None:
    if len(failures) == 1:
        failure = failures[0]
        raise failure.with_traceback(failure.__traceback__)
    if all(isinstance(failure, Exception) for failure in failures):
        raise ExceptionGroup(
            message,
            [failure for failure in failures if isinstance(failure, Exception)],
        )
    raise BaseExceptionGroup(message, failures)


def evaluate_disposable_acceptance(
    report_path: str | Path,
    *,
    identity: AcceptanceIdentity,
    executor: RollbackOnlyAcceptanceExecutor,
) -> dict[str, object]:
    """Run admission and execution while retaining end-of-context checks."""

    with admit_disposable_acceptance(report_path, identity=identity) as capability:
        receipt = execute_disposable_acceptance(capability, executor)
    return receipt


def _evaluate_production_disposable_acceptance(
    report_path: str | Path,
    *,
    identity: AcceptanceIdentity,
    on_qualified: Callable[[object], None],
) -> dict[str, object]:
    """Evaluate with the built-in adapter and synchronously expose authority.

    The public evaluator deliberately cannot unlock follow-on experiments.
    This private path first completes rollback and OS cleanup, then asks the
    excluded production module to atomically consume its host evidence seal.
    The outer callback runs only after every fixture/repository lock is gone.
    """

    if not callable(on_qualified):
        raise TypeError("production qualification callback is invalid")
    from webarchiver.site_ai.production_disposable_acceptance import (
        _ProductionAcceptanceExecutor,
        _bind_production_acceptance_admission,
        _consume_production_acceptance_seal,
        _revoke_production_acceptance_seal,
    )

    executor = build_production_disposable_executor()
    admission: object | None = None
    # The production builder may already have registered an executor-owned
    # fixture/seal.  From the first instruction after it returns, every path is
    # therefore covered by this revocation guard: admission, report/harness
    # end checks, execution/clock handling, receipt construction, qualification
    # transfer and the synchronous matrix callback.
    try:
        if type(executor) is not _ProductionAcceptanceExecutor:
            raise DisposableAcceptanceUnavailable(
                "production disposable acceptance adapter is unavailable"
            )
        with admit_disposable_acceptance(
            report_path,
            identity=identity,
        ) as capability:
            state = _peek_capability_state(capability)
            binding = _ProductionQualificationBinding(
                generation_report_sha256=state.report_sha256,
                harness_sha256=state.harness_sha256,
                acceptance_source_set_sha256=(state.acceptance_source_set_sha256),
                candidate_digest=state.candidate.digest,
                target_spec_sha256=_TARGET_SPEC_SHA256,
                acceptance_contract_sha256=(_PRODUCTION_ACCEPTANCE_CONTRACT_SHA256),
            )
            admission = _issue_production_admission(
                capability,
                executor=executor,
                binding=binding,
            )
            try:
                _bind_production_acceptance_admission(
                    executor,
                    admission,
                    binding,
                )
            except BaseException:
                _revoke_production_admission(admission)
                raise
            execution = _execute_disposable_acceptance_facts(
                capability,
                executor,
            )
        # Exact production-module registry consumption is the only attestation
        # authority. This occurs after cleanup and outside report/repository
        # locks.
        if execution.cleanup is None:
            raise DisposableAcceptanceError(
                "production acceptance facts are incomplete"
            )
        outcome_classification = _consume_production_acceptance_seal(
            executor,
            binding,
            execution.observation,
            execution.cleanup,
            execution_failed=execution.execution_failed,
            cleanup_failed=execution.cleanup_failed,
            live_elapsed_seconds=execution.live_elapsed_seconds,
            cleanup_elapsed_seconds=execution.cleanup_elapsed_seconds,
        )
        receipt = _receipt(
            state,
            observation=execution.observation,
            cleanup=execution.cleanup,
            execution_failed=execution.execution_failed,
            cleanup_failed=execution.cleanup_failed,
            started_at=execution.started_at,
            live_elapsed_seconds=execution.live_elapsed_seconds,
            cleanup_elapsed_seconds=execution.cleanup_elapsed_seconds,
            attested=True,
            production_outcome_classification=outcome_classification,
        )
        if outcome_classification != "qualified":
            return receipt
        if receipt.get("verdict") != "qualified":
            raise DisposableAcceptanceError(
                "qualified production seal conflicts with acceptance facts"
            )
        qualification = _issue_production_qualification_from_attested_binding(
            binding,
            executor=executor,
        )
        try:
            on_qualified(qualification)
        finally:
            _revoke_production_qualification(qualification)
        return receipt
    finally:
        _revoke_production_admission(admission)
        _revoke_production_acceptance_seal(executor)


def build_production_disposable_executor() -> RollbackOnlyAcceptanceExecutor:
    """Return the production adapter when its disposable fixture is installed.

    The admission/receipt boundary is intentionally usable before that larger
    adapter lands.  Failing here is safer than silently evaluating against the
    live project database or calling the formal acceptance workflow.
    """

    try:
        from webarchiver.site_ai.production_disposable_acceptance import (
            build_production_disposable_executor as build,
        )
    except (ImportError, OSError):
        raise DisposableAcceptanceUnavailable(
            "production disposable acceptance adapter is unavailable"
        ) from None
    try:
        executor = build()
    except DisposableAcceptanceUnavailable:
        raise
    except Exception:
        raise DisposableAcceptanceUnavailable(
            "production disposable acceptance adapter is unavailable"
        ) from None
    if not callable(getattr(executor, "run_rollback_only", None)) or not callable(
        getattr(executor, "cleanup", None)
    ):
        raise DisposableAcceptanceUnavailable(
            "production disposable acceptance adapter is unavailable"
        )
    return executor


def _consume_production_qualification(
    capability: object,
    callback: Callable[[object], None],
) -> None:
    """Atomically consume one qualification, then call outside every lock."""

    if not callable(callback):
        raise TypeError("production qualification callback is invalid")
    if type(capability) is not _ProductionQualification:
        raise DisposableAcceptanceCapabilityError(
            "production qualification is unavailable"
        )
    with _PRODUCTION_QUALIFICATION_LOCK:
        state = _PRODUCTION_QUALIFICATIONS.pop(capability, None)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not current_thread()
        or not secrets.compare_digest(state.nonce, capability._nonce)
    ):
        raise DisposableAcceptanceCapabilityError(
            "production qualification is unavailable"
        )
    _require_current_acceptance_source_set(state.binding.acceptance_source_set_sha256)
    active = _ActiveProductionBindingState(
        binding=state.binding,
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
    )
    with _PRODUCTION_QUALIFICATION_LOCK:
        key = id(state.binding)
        if key in _ACTIVE_PRODUCTION_BINDINGS:
            raise DisposableAcceptanceCapabilityError(
                "production qualification is unavailable"
            )
        _ACTIVE_PRODUCTION_BINDINGS[key] = active
    # No acceptance registry or repository/package lock is held across the
    # callback. Failure propagates and the authority remains consumed.
    callback_failure: BaseException | None = None
    try:
        callback(state.binding)
    except BaseException as exc:
        callback_failure = exc
    finally:
        with _PRODUCTION_QUALIFICATION_LOCK:
            _ACTIVE_PRODUCTION_BINDINGS.pop(id(state.binding), None)
    source_failure: BaseException | None = None
    try:
        _require_current_acceptance_source_set(
            state.binding.acceptance_source_set_sha256
        )
    except BaseException as exc:
        source_failure = exc
    failures = [
        failure for failure in (callback_failure, source_failure) if failure is not None
    ]
    if failures:
        _raise_acceptance_failures(
            "production qualification callback or source revalidation failed",
            failures,
        )


def _claim_active_production_qualification_binding(binding: object) -> None:
    """Claim exact callback identity once; digest equality is not authority."""

    if type(binding) is not _ProductionQualificationBinding:
        raise DisposableAcceptanceCapabilityError(
            "production qualification binding is unavailable"
        )
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    with _PRODUCTION_QUALIFICATION_LOCK:
        key = id(binding)
        active = _ACTIVE_PRODUCTION_BINDINGS.get(key)
        if (
            active is None
            or active.binding is not binding
            or active.owner_pid != os.getpid()
            or active.owner_thread is not current_thread()
            or active.claimed
        ):
            raise DisposableAcceptanceCapabilityError(
                "production qualification binding is unavailable"
            )
        _ACTIVE_PRODUCTION_BINDINGS[key] = _ActiveProductionBindingState(
            binding=active.binding,
            owner_pid=active.owner_pid,
            owner_thread=active.owner_thread,
            claimed=True,
        )
    try:
        _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    except BaseException:
        with _PRODUCTION_QUALIFICATION_LOCK:
            current = _ACTIVE_PRODUCTION_BINDINGS.get(key)
            if current is not None and current.binding is binding:
                _ACTIVE_PRODUCTION_BINDINGS.pop(key, None)
        raise


def canonical_receipt_json(receipt: Mapping[str, object], *, pretty: bool) -> str:
    return json.dumps(
        receipt,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )


def write_receipt_exclusive(
    output_path: str | Path,
    receipt: Mapping[str, object],
    *,
    pretty: bool = False,
) -> None:
    """Atomically create a receipt without following or replacing its target."""

    payload = (canonical_receipt_json(receipt, pretty=pretty) + "\n").encode("ascii")
    output = Path(output_path).expanduser().absolute()
    if output.name in {"", ".", ".."}:
        raise ValueError("receipt output path is invalid")
    directory = output.parent
    directory_fd = os.open(
        directory,
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0),
    )
    temporary_name = f".{output.name}.{secrets.token_hex(8)}.tmp"
    descriptor = -1
    temporary_exists = False
    try:
        descriptor = os.open(
            temporary_name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=directory_fd,
        )
        temporary_exists = True
        written = 0
        while written < len(payload):
            count = os.write(descriptor, payload[written:])
            if count <= 0:
                raise OSError("receipt write made no progress")
            written += count
        os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        os.link(
            temporary_name,
            output.name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        os.fsync(directory_fd)
        os.unlink(temporary_name, dir_fd=directory_fd)
        temporary_exists = False
        os.fsync(directory_fd)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary_exists:
            try:
                os.unlink(temporary_name, dir_fd=directory_fd)
            except OSError:
                pass
        os.close(directory_fd)


def _receipt(
    state: _CapabilityState,
    *,
    observation: AcceptanceObservation | None,
    cleanup: AcceptanceCleanup | None,
    execution_failed: bool,
    cleanup_failed: bool,
    started_at: datetime,
    live_elapsed_seconds: float,
    cleanup_elapsed_seconds: float,
    attested: bool = False,
    production_outcome_classification: str | None = None,
) -> dict[str, object]:
    if type(state) is not _CapabilityState:
        raise DisposableAcceptanceCapabilityError(
            "acceptance receipt binding is unavailable"
        )
    _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    target_count = len(_TARGET_SPEC["entry_urls"])
    if type(attested) is not bool:
        raise TypeError("production attestation is invalid")
    if attested:
        if (
            type(production_outcome_classification) is not str
            or production_outcome_classification
            not in _PRODUCTION_OUTCOME_CLASSIFICATIONS
        ):
            raise ValueError("production outcome classification is invalid")
        outcome_classification = production_outcome_classification
    else:
        if production_outcome_classification is not None:
            raise ValueError("unattested outcome classification is invalid")
        outcome_classification = "unattested"
    factually_qualified = bool(
        not execution_failed
        and not cleanup_failed
        and attested
        and observation is not None
        and observation.production_runtime
        and observation.targets_exercised == target_count
        and observation.qualification_plan_probe_attempts
        == QUALIFICATION_PLAN_PROBE_ATTEMPTS
        and observation.successful_qualification_plan_probe_attempts
        == QUALIFICATION_PLAN_PROBE_ATTEMPTS
        and observation.durable_content
        and observation.fetch_time
        and observation.invocations == 1
        and not observation.budget_exhausted
    )
    if attested:
        if outcome_classification == "qualified" and not factually_qualified:
            raise ValueError("qualified production facts are inconsistent")
        if outcome_classification != "qualified" and factually_qualified:
            raise ValueError("production outcome conflicts with qualified facts")
        if outcome_classification == "candidate_not_qualified" and (
            execution_failed or cleanup_failed or observation is None
        ):
            raise ValueError("candidate non-qualification facts are incomplete")
        status, verdict = {
            "qualified": ("complete", "qualified"),
            "candidate_not_qualified": ("complete", "not_qualified"),
            "candidate_failure": ("failed", "inconclusive"),
            "platform_failure": ("failed", "inconclusive"),
            "cleanup_failure": ("cleanup_failed", "inconclusive"),
            "measurement_integrity_failure": ("failed", "inconclusive"),
        }[outcome_classification]
    else:
        verdict = (
            "inconclusive" if execution_failed or cleanup_failed else "not_qualified"
        )
        status = (
            "cleanup_failed"
            if cleanup_failed
            else "failed" if execution_failed else "complete"
        )
    zero = AcceptanceObservation(
        production_runtime=False,
        targets_exercised=0,
        qualification_plan_probe_attempts=0,
        successful_qualification_plan_probe_attempts=0,
        durable_content=False,
        fetch_time=False,
        invocations=0,
    )
    observed = observation if observation is not None else zero
    cleanup_document = _cleanup_document(cleanup)
    cleanup_document["elapsed_seconds"] = round(cleanup_elapsed_seconds, 6)
    checks = [
        _check("production_runtime", observed.production_runtime, observation),
        _check(
            "target_coverage",
            observed.targets_exercised == target_count,
            observation,
        ),
        _check(
            "qualification_plan_probes",
            observed.qualification_plan_probe_attempts
            == QUALIFICATION_PLAN_PROBE_ATTEMPTS
            and observed.successful_qualification_plan_probe_attempts
            == QUALIFICATION_PLAN_PROBE_ATTEMPTS,
            observation,
        ),
        _check("durable_content", observed.durable_content, observation),
        _check("fetch_time", observed.fetch_time, observation),
    ]
    return {
        "profile": DISPOSABLE_ACCEPTANCE_PROFILE,
        "status": status,
        "verdict": verdict,
        "outcome_classification": outcome_classification,
        "binding": {
            "generation_report_sha256": state.report_sha256,
            "generation_round": state.identity.round,
            "model": state.identity.model,
            "reasoning_effort": state.identity.reasoning_effort,
            "generation_timeout_seconds": GENERATION_TIMEOUT_SECONDS,
            "candidate_digest": state.candidate.digest,
            "candidate_file_count": len(state.candidate.entries),
            "candidate_bytes": state.candidate_bytes,
            "harness_sha256": state.harness_sha256,
            "acceptance_source_set_profile": (ACCEPTANCE_SOURCE_SET_PROFILE),
            "acceptance_source_set_sha256": (state.acceptance_source_set_sha256),
            "target_spec_sha256": _TARGET_SPEC_SHA256,
        },
        "limits": {
            "qualification_plan_probe_attempts": (QUALIFICATION_PLAN_PROBE_ATTEMPTS),
            "qualification_plan_probes_per_entry": (
                QUALIFICATION_PLAN_PROBES_PER_ENTRY
            ),
            "max_seconds": ACCEPTANCE_WALL_SECONDS,
            "max_seconds_per_slice": SLICE_WALL_SECONDS,
            "cleanup_seconds": CLEANUP_SECONDS,
        },
        "execution": {
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": round(live_elapsed_seconds, 6),
            "invocations": observed.invocations,
            "qualification_plan_probe_attempts": (
                observed.qualification_plan_probe_attempts
            ),
            "successful_qualification_plan_probe_attempts": (
                observed.successful_qualification_plan_probe_attempts
            ),
            "budget_exhausted": observed.budget_exhausted,
            "budget_exhausted_reason": observed.budget_exhausted_reason,
        },
        "checks": checks,
        "observations": {
            "target_count": target_count,
            "targets_exercised": observed.targets_exercised,
            "new_table_count": observed.new_table_count,
            "saved_row_count": observed.saved_row_count,
            "artifact_count": observed.artifact_count,
            "capture_count": observed.capture_count,
            "crawl_plan_count": observed.crawl_plan_count,
        },
        "cleanup": cleanup_document,
        "production_attestation": "verified" if attested else "not_verified",
        "formal_acceptance_performed": False,
        "publication_exercised": False,
    }


def _check(
    name: str,
    passed: bool,
    observation: AcceptanceObservation | None,
) -> dict[str, str]:
    return {
        "name": name,
        "status": (
            "not_observed" if observation is None else "pass" if passed else "fail"
        ),
    }


def _cleanup_document(value: AcceptanceCleanup | None) -> dict[str, object]:
    if value is None:
        return {
            "profile": DISPOSABLE_CLEANUP_PROFILE,
            "status": "failed",
            "database_absent": False,
            "roles_absent": False,
            "verified_role_count": 0,
            "candidate_absent": False,
            "release_absent": False,
            "runtime_root_absent": False,
            "invocation_root_absent": False,
            "artifact_root_absent": False,
            "cgroup_empty": False,
            "processes_absent": False,
            "sockets_absent": False,
            "accepted_ref_unchanged": False,
            "runtime_pointer_unchanged": False,
        }
    return {
        "profile": DISPOSABLE_CLEANUP_PROFILE,
        "status": "ready" if value.ready else "failed",
        "database_absent": value.database_absent,
        "roles_absent": value.roles_absent,
        "verified_role_count": value.verified_role_count,
        "candidate_absent": value.candidate_absent,
        "release_absent": value.release_absent,
        "runtime_root_absent": value.runtime_root_absent,
        "invocation_root_absent": value.invocation_root_absent,
        "artifact_root_absent": value.artifact_root_absent,
        "cgroup_empty": value.cgroup_empty,
        "processes_absent": value.processes_absent,
        "sockets_absent": value.sockets_absent,
        "accepted_ref_unchanged": value.accepted_ref_unchanged,
        "runtime_pointer_unchanged": value.runtime_pointer_unchanged,
    }


def _require_generation_binding(
    document: Mapping[str, object],
    *,
    identity: AcceptanceIdentity,
    harness_sha256: str,
) -> int:
    requested = document.get("requested_limits")
    apex_id = document.get("apex_id")
    ready = bool(
        document.get("profile") == GENERATION_REPORT_PROFILE
        and document.get("mode") == "run"
        and document.get("round") == identity.round
        and document.get("model") == identity.model
        and document.get("reasoning_effort") == identity.reasoning_effort
        and document.get("generation_budget_profile")
        == SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
        and type(requested) is dict
        and set(requested) == {"timeout_seconds"}
        and type(requested.get("timeout_seconds")) is int
        and requested.get("timeout_seconds") == GENERATION_TIMEOUT_SECONDS
        and document.get("uses_real_llm") is True
        and document.get("status") == "complete"
        and document.get("candidate_outcome") == "awaiting_review"
        and document.get("harness_sha256") == harness_sha256
        and type(apex_id) is int
        and apex_id > 0
    )
    if not ready:
        raise DisposableAcceptanceError(
            "generation report does not match the acceptance identity"
        )
    return apex_id


def _report_candidate_digest(document: Mapping[str, object]) -> str:
    workflow = document.get("workflow")
    job = workflow.get("job") if type(workflow) is dict else None
    digest = job.get("candidate_digest") if type(job) is dict else None
    if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
        raise DisposableAcceptanceError("generation candidate digest is unavailable")
    return digest


def _load_report(path: Path) -> _LoadedReport:
    payload = _read_stable_plain_file(path, max_bytes=_REPORT_MAX_BYTES)
    try:
        document = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=lambda _value: (_ for _ in ()).throw(
                ValueError("non-finite JSON value")
            ),
        )
    except (UnicodeDecodeError, ValueError, RecursionError, OverflowError):
        raise DisposableAcceptanceError("generation report is malformed") from None
    if type(document) is not dict:
        raise DisposableAcceptanceError("generation report is malformed")
    return _LoadedReport(document=document, sha256=hashlib.sha256(payload).hexdigest())


def _current_harness_sha256() -> str:
    root = Path(__file__).resolve().parents[3]
    harness = root / "scripts" / "benchmark_site_ai_real_generation.py"
    return hashlib.sha256(
        _read_stable_plain_file(harness, max_bytes=_HARNESS_MAX_BYTES)
    ).hexdigest()


def _current_acceptance_source_set_sha256() -> str:
    try:
        return capture_acceptance_source_set().sha256
    except AcceptanceSourceSetError:
        raise DisposableAcceptanceError(
            "acceptance source set is unavailable"
        ) from None


def _require_current_acceptance_source_set(expected_sha256: object) -> None:
    try:
        require_acceptance_source_set(expected_sha256)
    except AcceptanceSourceSetError:
        raise DisposableAcceptanceCapabilityError(
            "acceptance source set binding is unavailable"
        ) from None


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = -1
    try:
        descriptor = os.open(path, flags)
        before = os.fstat(descriptor)
        if (
            not os.path.isfile(path)
            or before.st_size <= 0
            or before.st_size > max_bytes
        ):
            raise OSError("unbounded file")
        payload = bytearray()
        while len(payload) <= max_bytes:
            chunk = os.read(descriptor, min(64 * 1024, max_bytes + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
        os.lseek(descriptor, 0, os.SEEK_SET)
        confirmed = bytearray()
        while len(confirmed) <= max_bytes:
            chunk = os.read(
                descriptor,
                min(64 * 1024, max_bytes + 1 - len(confirmed)),
            )
            if not chunk:
                break
            confirmed.extend(chunk)
        after = os.fstat(descriptor)
        identity = lambda item: (
            item.st_dev,
            item.st_ino,
            item.st_mode,
            item.st_size,
            item.st_mtime_ns,
        )
        if (
            payload != confirmed
            or len(payload) != before.st_size
            or len(payload) > max_bytes
            or identity(before) != identity(after)
        ):
            raise OSError("unstable file")
        return bytes(payload)
    except OSError:
        raise DisposableAcceptanceError(
            "generation report or harness is unavailable"
        ) from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _object_without_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _issue_capability(state: _CapabilityState) -> DisposableAcceptanceCapability:
    if type(state) is not _CapabilityState:
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )
    _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    capability = DisposableAcceptanceCapability(_ISSUER)
    with _CAPABILITY_LOCK:
        _CAPABILITIES[capability] = state
    try:
        _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    except BaseException:
        _revoke_capability(capability)
        raise
    return capability


def _consume_capability(
    capability: DisposableAcceptanceCapability,
) -> _CapabilityState:
    if type(capability) is not DisposableAcceptanceCapability:
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )
    with _CAPABILITY_LOCK:
        state = _CAPABILITIES.get(capability)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not current_thread()
    ):
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )
    _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    admission: _ProductionAdmissionToken | None = None
    with _CAPABILITY_LOCK:
        if _CAPABILITIES.get(capability) is not state:
            raise DisposableAcceptanceCapabilityError(
                "disposable acceptance capability is unavailable"
            )
        admission = _CAPABILITY_PRODUCTION_ADMISSIONS.get(capability)
        if admission is not None:
            admission_state = _PRODUCTION_ADMISSIONS.get(admission)
            if (
                admission_state is None
                or admission_state.capability is not capability
                or admission_state.capability_state is not state
                or admission_state.binding.acceptance_source_set_sha256
                != state.acceptance_source_set_sha256
                or not admission_state.claimed
                or admission_state.transferred
            ):
                _CAPABILITIES.pop(capability, None)
                _CAPABILITY_PRODUCTION_ADMISSIONS.pop(capability, None)
                _PRODUCTION_ADMISSIONS.pop(admission, None)
                raise DisposableAcceptanceCapabilityError(
                    "production admission is unavailable"
                )
            _PRODUCTION_ADMISSIONS[admission] = _ProductionAdmissionState(
                owner_pid=admission_state.owner_pid,
                owner_thread=admission_state.owner_thread,
                nonce=admission_state.nonce,
                capability=admission_state.capability,
                capability_state=admission_state.capability_state,
                executor=admission_state.executor,
                binding=admission_state.binding,
                transferred=True,
                claimed=True,
            )
        _CAPABILITIES.pop(capability, None)
        _CAPABILITY_PRODUCTION_ADMISSIONS.pop(capability, None)
    try:
        _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    except BaseException:
        _revoke_production_admission(admission)
        raise
    return state


def _peek_capability_state(
    capability: DisposableAcceptanceCapability,
) -> _CapabilityState:
    """Read the immutable admission binding before the one-use execution."""

    if type(capability) is not DisposableAcceptanceCapability:
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )
    with _CAPABILITY_LOCK:
        state = _CAPABILITIES.get(capability)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not current_thread()
    ):
        raise DisposableAcceptanceCapabilityError(
            "disposable acceptance capability is unavailable"
        )
    _require_current_acceptance_source_set(state.acceptance_source_set_sha256)
    with _CAPABILITY_LOCK:
        if _CAPABILITIES.get(capability) is not state:
            raise DisposableAcceptanceCapabilityError(
                "disposable acceptance capability is unavailable"
            )
    return state


def _revoke_capability(capability: DisposableAcceptanceCapability) -> None:
    with _CAPABILITY_LOCK:
        _CAPABILITIES.pop(capability, None)
        admission = _CAPABILITY_PRODUCTION_ADMISSIONS.pop(capability, None)
        if admission is not None:
            _PRODUCTION_ADMISSIONS.pop(admission, None)


def _issue_production_admission(
    capability: DisposableAcceptanceCapability,
    *,
    executor: object,
    binding: _ProductionQualificationBinding,
) -> _ProductionAdmissionToken:
    """Atomically bind one live report capability to exact production work."""

    if (
        type(capability) is not DisposableAcceptanceCapability
        or type(binding) is not _ProductionQualificationBinding
    ):
        raise DisposableAcceptanceCapabilityError("production admission is unavailable")
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    nonce = secrets.token_bytes(32)
    token = _ProductionAdmissionToken(_PRODUCTION_ADMISSION_ISSUER, nonce)
    with _CAPABILITY_LOCK:
        state = _CAPABILITIES.get(capability)
        if (
            state is None
            or state.owner_pid != os.getpid()
            or state.owner_thread is not current_thread()
            or capability in _CAPABILITY_PRODUCTION_ADMISSIONS
            or state.report_sha256 != binding.generation_report_sha256
            or state.harness_sha256 != binding.harness_sha256
            or state.acceptance_source_set_sha256
            != binding.acceptance_source_set_sha256
            or state.candidate.digest != binding.candidate_digest
            or binding.target_spec_sha256 != _TARGET_SPEC_SHA256
            or binding.acceptance_contract_sha256
            != _PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ):
            raise DisposableAcceptanceCapabilityError(
                "production admission is unavailable"
            )
        admission = _ProductionAdmissionState(
            owner_pid=os.getpid(),
            owner_thread=current_thread(),
            nonce=nonce,
            capability=capability,
            capability_state=state,
            executor=executor,
            binding=binding,
        )
        _PRODUCTION_ADMISSIONS[token] = admission
        _CAPABILITY_PRODUCTION_ADMISSIONS[capability] = token
    try:
        _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    except BaseException:
        _revoke_production_admission(token)
        raise
    return token


def _claim_production_admission_for_executor(
    token: object,
    *,
    executor: object,
    binding: object,
) -> None:
    """Claim exact admission identity; transfer completes on cap consumption."""

    if (
        type(token) is not _ProductionAdmissionToken
        or type(binding) is not _ProductionQualificationBinding
    ):
        raise DisposableAcceptanceCapabilityError("production admission is unavailable")
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    with _CAPABILITY_LOCK:
        state = _PRODUCTION_ADMISSIONS.get(token)
        if (
            state is None
            or state.owner_pid != os.getpid()
            or state.owner_thread is not current_thread()
            or not secrets.compare_digest(state.nonce, token._nonce)
            or state.executor is not executor
            or state.binding is not binding
            or state.transferred
            or state.claimed
            or _CAPABILITIES.get(state.capability) is not state.capability_state
            or _CAPABILITY_PRODUCTION_ADMISSIONS.get(state.capability) is not token
        ):
            raise DisposableAcceptanceCapabilityError(
                "production admission is unavailable"
            )
        _PRODUCTION_ADMISSIONS[token] = _ProductionAdmissionState(
            owner_pid=state.owner_pid,
            owner_thread=state.owner_thread,
            nonce=state.nonce,
            capability=state.capability,
            capability_state=state.capability_state,
            executor=state.executor,
            binding=state.binding,
            claimed=True,
        )
    try:
        _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    except BaseException:
        _revoke_production_admission(token)
        raise


def _consume_transferred_production_admission(
    token: object,
    *,
    executor: object,
    binding: object,
) -> None:
    """Consume the report authority only after execution consumed its cap."""

    if (
        type(token) is not _ProductionAdmissionToken
        or type(binding) is not _ProductionQualificationBinding
    ):
        raise DisposableAcceptanceCapabilityError("production admission is unavailable")
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    with _CAPABILITY_LOCK:
        state = _PRODUCTION_ADMISSIONS.pop(token, None)
    if (
        state is None
        or state.owner_pid != os.getpid()
        or state.owner_thread is not current_thread()
        or not secrets.compare_digest(state.nonce, token._nonce)
        or state.executor is not executor
        or state.binding is not binding
        or not state.claimed
        or not state.transferred
    ):
        raise DisposableAcceptanceCapabilityError("production admission is unavailable")
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)


def _revoke_production_admission(token: object) -> None:
    if type(token) is not _ProductionAdmissionToken:
        return
    with _CAPABILITY_LOCK:
        state = _PRODUCTION_ADMISSIONS.pop(token, None)
        if state is not None:
            if _CAPABILITY_PRODUCTION_ADMISSIONS.get(state.capability) is token:
                _CAPABILITY_PRODUCTION_ADMISSIONS.pop(state.capability, None)
        else:
            stale = tuple(
                capability
                for capability, admission in _CAPABILITY_PRODUCTION_ADMISSIONS.items()
                if admission is token
            )
            for capability in stale:
                _CAPABILITY_PRODUCTION_ADMISSIONS.pop(capability, None)


def _issue_production_qualification_from_attested_binding(
    binding: _ProductionQualificationBinding,
    *,
    executor: object,
) -> _ProductionQualification:
    from webarchiver.site_ai.production_disposable_acceptance import (
        _ProductionAcceptanceExecutor,
        _claim_consumed_production_acceptance_binding,
    )

    if (
        type(binding) is not _ProductionQualificationBinding
        or type(executor) is not _ProductionAcceptanceExecutor
    ):
        raise DisposableAcceptanceCapabilityError(
            "production qualification is unavailable"
        )
    _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    # The production module registers this exact binding identity only while a
    # genuine, already-consumed host seal is being transferred.  A direct call
    # with a freely constructed binding/executor cannot pass the claim.
    _claim_consumed_production_acceptance_binding(executor, binding)
    nonce = secrets.token_bytes(32)
    capability = _ProductionQualification(
        _PRODUCTION_QUALIFICATION_ISSUER,
        nonce,
    )
    state = _ProductionQualificationState(
        owner_pid=os.getpid(),
        owner_thread=current_thread(),
        nonce=nonce,
        binding=binding,
    )
    with _PRODUCTION_QUALIFICATION_LOCK:
        _PRODUCTION_QUALIFICATIONS[capability] = state
    try:
        _require_current_acceptance_source_set(binding.acceptance_source_set_sha256)
    except BaseException:
        _revoke_production_qualification(capability)
        raise
    return capability


def _revoke_production_qualification(capability: object) -> None:
    with _PRODUCTION_QUALIFICATION_LOCK:
        _PRODUCTION_QUALIFICATIONS.pop(capability, None)


def _bounded_counter(value: object, *, label: str) -> int:
    if type(value) is not int or not 0 <= value <= _COUNTER_MAX:
        raise ValueError(f"{label} is invalid")
    return value


__all__ = [
    "ACCEPTANCE_WALL_SECONDS",
    "CLEANUP_SECONDS",
    "DISPOSABLE_ACCEPTANCE_PROFILE",
    "DISPOSABLE_CLEANUP_PROFILE",
    "GENERATION_TIMEOUT_SECONDS",
    "QUALIFICATION_PLAN_PROBE_ATTEMPTS",
    "QUALIFICATION_PLAN_PROBES_PER_ENTRY",
    "SLICE_WALL_SECONDS",
    "AcceptanceCleanup",
    "AcceptanceExecutionRequest",
    "AcceptanceIdentity",
    "AcceptanceObservation",
    "DisposableAcceptanceCapability",
    "DisposableAcceptanceCapabilityError",
    "DisposableAcceptanceError",
    "DisposableAcceptanceUnavailable",
    "RollbackOnlyAcceptanceExecutor",
    "admit_disposable_acceptance",
    "build_production_disposable_executor",
    "canonical_receipt_json",
    "evaluate_disposable_acceptance",
    "execute_disposable_acceptance",
    "write_receipt_exclusive",
]
