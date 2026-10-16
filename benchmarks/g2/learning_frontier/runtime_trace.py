"""Gold-blind runtime evidence with explicit case identities and frozen facts.

The trace schema is closed: events carry typed measurements, existing IDs,
and structured operational values. Generic metrics, assertions, gold labels,
and caller-supplied pass/fail values have no input field.

A run profile freezes an opaque pre-trace challenge, the exact case census,
typed grouping facts, minimum cases per ``(kind, stratum)``, and hard byte/event
bounds. The collector is permanently poisoned by overflow or census drift;
there is no valid truncated artifact. Hidden gold stays with the evaluator;
the runner sees only the pre-registered challenge and operational case plan.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, fields
from enum import Enum
from threading import Lock
from types import MappingProxyType
from typing import ClassVar, TypeAlias

from aichiver.learning.scheduling import URGENCY_MAX

from .dataset import LearningFrontierInputError


RUNTIME_TRACE_PROFILE = "aichiver-learning-frontier-runtime-trace-v1"
RUNTIME_TRACE_RUN_PROFILE = "aichiver-learning-frontier-runtime-trace-run-profile-v1"
MAX_RUNTIME_TRACE_BYTES = 64 * 1024 * 1024
MAX_RUNTIME_EVENTS = 100_000
MAX_EXACT_INTEGER = (1 << 53) - 1
MAX_RUNTIME_JSON_DEPTH = 64
MAX_RUNTIME_IDENTIFIER_LENGTH = 4_096
EXPANSION_SAMPLE_WEIGHT_SCALE = 1_000_000

_BINDING_NAMES = (
    "challenge_id",
    "run_profile",
)


class RuntimeEventKind(str, Enum):
    RPC_CALL = "rpc_call"
    LEARNING_CYCLE = "learning_cycle"
    RESOURCE_SNAPSHOT = "resource_snapshot"
    QUEUE_CYCLE = "queue_cycle"
    DB_CYCLE = "db_cycle"
    SHADOW_CASE = "shadow_case"
    COMMIT_CASE = "commit_case"
    TRAINING_CASE = "training_case"
    EXPANSION_UPDATE_CASE = "expansion_update_case"
    ADMISSION_CASE = "admission_case"
    SWEEP_CASE = "sweep_case"
    FRAME_CASE = "frame_case"


class RuntimeWorkload(str, Enum):
    EXTRACTION_RPC = "extraction_rpc"
    LEARNING = "learning"
    OPERATION = "operation"
    FRONTIER = "frontier"
    DATABASE = "database"


class RuntimeLearningMode(str, Enum):
    DISABLED = "disabled"
    SHADOW = "shadow"
    TRAINING = "training"
    ADMISSION = "admission"
    ACTIVE = "active"
    EXPANSION_ACTIVE = "expansion_active"


class RootTransactionOutcome(str, Enum):
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    UNKNOWN = "unknown"


class RuntimeCaseScenario(str, Enum):
    MEASUREMENT = "measurement"


class FrameTerminalKind(str, Enum):
    DIRECT_ONLY_COMPLETED = "direct_only_completed"
    EXACT_EXPANSION_COMPLETED = "exact_expansion_completed"
    TOP1_WEAK_CORRECTION = "top1_weak_correction"
    SELECTED_NOT_TOP1 = "selected_not_top1"
    NO_CHILDREN = "no_children"
    NO_ELIGIBLE_CANDIDATE = "no_eligible_candidate"
    QUEUE_FULL = "queue_full"
    DUPLICATE = "duplicate"
    IN_FLIGHT = "in_flight"
    SKIPPED = "skipped"
    DEFERRED = "deferred"
    PACKAGE_FAILURE = "package_failure"
    TIMEOUT = "timeout"
    COMMIT_UNKNOWN_READBACK_COMMITTED = "commit_unknown_readback_committed"
    COMMIT_UNKNOWN_READBACK_ROLLED_BACK = "commit_unknown_readback_rolled_back"
    COMMIT_UNKNOWN_READBACK_BLOCKED = "commit_unknown_readback_blocked"
    RECOVERY_EXCLUSION = "recovery_exclusion"
    ROUTE_CANCELLATION = "route_cancellation"
    INVALID_PAGE_VALUE = "invalid_page_value"
    LEARNING_FAILURE = "learning_failure"
    SHUTDOWN = "shutdown"
    CLEAR = "clear"
    ROLLOVER = "rollover"


class SweepCasOutcome(str, Enum):
    APPLIED = "applied"
    STALE_RETRY = "stale_retry"
    READBACK_MATCH = "readback_match"
    READBACK_MISMATCH = "readback_mismatch"


class SweepScenario(str, Enum):
    CONTROLLER_OVERSHOOT = "controller_overshoot"
    CONTROLLER_UNDERSHOOT = "controller_undershoot"
    CONTROLLER_DEADBAND = "controller_deadband"
    CONTROLLER_NO_OBSERVATIONS = "controller_no_observations"
    FAILURE_INVARIANCE = "failure_invariance"
    NEVER_ATTEMPTED_HORIZON = "never_attempted_horizon"
    RECOVERED_RESTART = "recovered_restart"
    ROLLOVER_APPLIED = "rollover_applied"
    ROLLOVER_STALE_RETRY = "rollover_stale_retry"
    ROLLOVER_STALE_TERMINAL = "rollover_stale_terminal"
    CURSOR_READBACK_MATCH = "cursor_readback_match"
    CURSOR_READBACK_MISMATCH = "cursor_readback_mismatch"


class ExpansionUpdateScenario(str, Enum):
    EXACT_EXPANSION = "exact_expansion"
    LOWER_BOUND_TELEMETRY = "lower_bound_telemetry"
    TOP1_WEAK_CORRECTION = "top1_weak_correction"


_ENUM_FACT_TYPES: dict[str, type[Enum]] = {
    "root_outcome": RootTransactionOutcome,
    "cas_outcome": SweepCasOutcome,
    "terminal_kind": FrameTerminalKind,
}
_SCENARIO_FACT_TYPES: dict[RuntimeEventKind, type[Enum]] = {
    RuntimeEventKind.SWEEP_CASE: SweepScenario,
    RuntimeEventKind.EXPANSION_UPDATE_CASE: ExpansionUpdateScenario,
}


RuntimeCaseScenarioValue: TypeAlias = (
    RuntimeCaseScenario
    | RootTransactionOutcome
    | SweepScenario
    | ExpansionUpdateScenario
    | FrameTerminalKind
)


_FRAME_WITHOUT_OWNER = frozenset(
    {
        FrameTerminalKind.NO_ELIGIBLE_CANDIDATE,
        FrameTerminalKind.QUEUE_FULL,
        FrameTerminalKind.DUPLICATE,
        FrameTerminalKind.IN_FLIGHT,
    }
)


_KIND_WORKLOAD = {
    RuntimeEventKind.RPC_CALL: RuntimeWorkload.EXTRACTION_RPC,
    RuntimeEventKind.LEARNING_CYCLE: RuntimeWorkload.LEARNING,
    RuntimeEventKind.RESOURCE_SNAPSHOT: RuntimeWorkload.FRONTIER,
    RuntimeEventKind.QUEUE_CYCLE: RuntimeWorkload.FRONTIER,
    RuntimeEventKind.DB_CYCLE: RuntimeWorkload.DATABASE,
    RuntimeEventKind.SHADOW_CASE: RuntimeWorkload.OPERATION,
    RuntimeEventKind.COMMIT_CASE: RuntimeWorkload.LEARNING,
    RuntimeEventKind.TRAINING_CASE: RuntimeWorkload.LEARNING,
    RuntimeEventKind.EXPANSION_UPDATE_CASE: RuntimeWorkload.LEARNING,
    RuntimeEventKind.ADMISSION_CASE: RuntimeWorkload.OPERATION,
    RuntimeEventKind.SWEEP_CASE: RuntimeWorkload.FRONTIER,
    RuntimeEventKind.FRAME_CASE: RuntimeWorkload.FRONTIER,
}


_KIND_MODES = {
    RuntimeEventKind.RPC_CALL: frozenset({RuntimeLearningMode.SHADOW}),
    RuntimeEventKind.LEARNING_CYCLE: frozenset({RuntimeLearningMode.TRAINING}),
    RuntimeEventKind.RESOURCE_SNAPSHOT: frozenset(
        {
            RuntimeLearningMode.TRAINING,
            RuntimeLearningMode.ACTIVE,
            RuntimeLearningMode.EXPANSION_ACTIVE,
        }
    ),
    RuntimeEventKind.QUEUE_CYCLE: frozenset({RuntimeLearningMode.ACTIVE}),
    RuntimeEventKind.DB_CYCLE: frozenset({RuntimeLearningMode.ACTIVE}),
    RuntimeEventKind.SHADOW_CASE: frozenset({RuntimeLearningMode.SHADOW}),
    RuntimeEventKind.COMMIT_CASE: frozenset({RuntimeLearningMode.TRAINING}),
    RuntimeEventKind.TRAINING_CASE: frozenset({RuntimeLearningMode.TRAINING}),
    RuntimeEventKind.EXPANSION_UPDATE_CASE: frozenset(
        {RuntimeLearningMode.TRAINING}
    ),
    RuntimeEventKind.ADMISSION_CASE: frozenset({RuntimeLearningMode.ADMISSION}),
    RuntimeEventKind.SWEEP_CASE: frozenset({RuntimeLearningMode.ACTIVE}),
    RuntimeEventKind.FRAME_CASE: frozenset(
        {RuntimeLearningMode.EXPANSION_ACTIVE}
    ),
}


@dataclass(frozen=True, slots=True)
class RuntimeTraceBindings:
    """Runner-visible plan; hidden input authority remains with the evaluator."""

    challenge_id: str
    run_profile: RuntimeTraceRunProfile

    def __post_init__(self) -> None:
        _identifier(self.challenge_id, "challenge_id")
        if type(self.run_profile) is not RuntimeTraceRunProfile:
            raise TypeError("run_profile must be RuntimeTraceRunProfile")
        if self.challenge_id != self.run_profile.challenge_id:
            _error("runtime_trace_run_profile_mismatch", "challenge differs from run profile")

    def as_dict(self) -> dict[str, object]:
        return {
            "challenge_id": self.challenge_id,
            "run_profile": self.run_profile.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class TraceBudget:
    max_events: int
    max_bytes: int

    def __post_init__(self) -> None:
        _positive_int(self.max_events, "max_events")
        _positive_int(self.max_bytes, "max_bytes")
        if self.max_events > MAX_RUNTIME_EVENTS or self.max_bytes > MAX_RUNTIME_TRACE_BYTES:
            _error("runtime_trace_budget_invalid", "trace budget exceeds the hard file contract")

    def as_dict(self) -> dict[str, int]:
        return {"max_events": self.max_events, "max_bytes": self.max_bytes}


@dataclass(frozen=True, slots=True)
class RuntimeGroupingFacts:
    """Existing leakage-group identities that define one workload stratum."""

    workload: RuntimeWorkload
    apex_group: str
    template_group: str

    def __post_init__(self) -> None:
        if type(self.workload) is not RuntimeWorkload:
            raise TypeError("workload must be RuntimeWorkload")
        _identifier(self.apex_group, "apex_group")
        _identifier(self.template_group, "template_group")
        _identifier(self.stratum, "stratum")

    def as_dict(self) -> dict[str, str]:
        return {
            "workload": self.workload.value,
            "apex_group": self.apex_group,
            "template_group": self.template_group,
        }

    @property
    def stratum(self) -> str:
        return _json(self.as_dict()).decode("ascii")


@dataclass(frozen=True, slots=True)
class RuntimeCasePlan:
    kind: RuntimeEventKind
    ordinal: int
    grouping: RuntimeGroupingFacts
    scenario: RuntimeCaseScenarioValue
    mode: RuntimeLearningMode
    subject_id: str
    oracle_facts: Mapping[str, object]

    def __post_init__(self) -> None:
        if type(self.kind) is not RuntimeEventKind:
            raise TypeError("kind must be RuntimeEventKind")
        _nonnegative_int(self.ordinal, "ordinal")
        if type(self.grouping) is not RuntimeGroupingFacts:
            raise TypeError("grouping must be RuntimeGroupingFacts")
        _require_case_scenario(self.kind, self.scenario)
        _require_case_mode(self.kind, self.mode)
        _identifier(self.subject_id, "subject_id")
        if self.grouping.workload is not _KIND_WORKLOAD[self.kind]:
            _error(
                "runtime_trace_run_profile_invalid",
                f"{self.kind.value} requires {_KIND_WORKLOAD[self.kind].value} workload",
            )
        object.__setattr__(self, "oracle_facts", runtime_case_oracle_facts(
            kind=self.kind,
            mode=self.mode,
            subject_id=self.subject_id,
            expected_facts=self.oracle_facts,
        ))


@dataclass(frozen=True, slots=True)
class RuntimeExpectedCase:
    kind: RuntimeEventKind
    ordinal: int
    case_id: str
    stratum: str
    scenario: RuntimeCaseScenarioValue
    mode: RuntimeLearningMode
    subject_id: str
    oracle_facts: Mapping[str, object]

    def __post_init__(self) -> None:
        if type(self.kind) is not RuntimeEventKind:
            raise TypeError("kind must be RuntimeEventKind")
        _nonnegative_int(self.ordinal, "ordinal")
        _identifier(self.case_id, "case_id")
        _identifier(self.stratum, "stratum")
        _require_case_scenario(self.kind, self.scenario)
        _require_case_mode(self.kind, self.mode)
        _identifier(self.subject_id, "subject_id")
        object.__setattr__(self, "oracle_facts", runtime_case_oracle_facts(
            kind=self.kind,
            mode=self.mode,
            subject_id=self.subject_id,
            expected_facts=self.oracle_facts,
        ))


@dataclass(frozen=True, slots=True)
class RuntimeTraceRunProfile:
    """Expected case manifest frozen before any benchmark operation.

    ``challenge_id`` identifies the evaluator's pre-registered run. The case
    plan is compared directly; an identifier is never proof of matching facts.
    """

    challenge_id: str
    budget: TraceBudget
    minimum_cases_per_stratum: int
    cases: tuple[RuntimeCasePlan, ...]

    def __post_init__(self) -> None:
        _identifier(self.challenge_id, "challenge_id")
        if type(self.budget) is not TraceBudget:
            raise TypeError("budget must be TraceBudget")
        minimum = _positive_int(self.minimum_cases_per_stratum, "minimum_cases_per_stratum")
        if minimum < 2:
            _error("runtime_trace_run_profile_invalid", "singleton strata are forbidden")
        if type(self.cases) is not tuple or not self.cases:
            _error("runtime_trace_run_profile_invalid", "expected case census is required")
        if any(type(case) is not RuntimeCasePlan for case in self.cases):
            raise TypeError("cases must contain only RuntimeCasePlan")
        if len(self.cases) > self.budget.max_events:
            _error("runtime_trace_run_profile_invalid", "case census exceeds event budget")
        keys = {(case.kind, case.ordinal) for case in self.cases}
        if len(keys) != len(self.cases):
            _error("runtime_trace_run_profile_invalid", "case kind/ordinal must be unique")
        subjects = {(case.kind, case.subject_id) for case in self.cases}
        if len(subjects) != len(self.cases):
            _error(
                "runtime_trace_run_profile_invalid",
                "case kind/subject must be unique",
            )
        census: dict[tuple[RuntimeEventKind, RuntimeLearningMode, str], int] = {}
        for case in self.cases:
            key = case.kind, case.mode, case.grouping.stratum
            census[key] = census.get(key, 0) + 1
        if any(count < minimum for count in census.values()):
            _error(
                "runtime_trace_run_profile_invalid",
                "every kind/stratum must meet minimum_cases_per_stratum",
            )
        for kind in RuntimeEventKind:
            observed_modes = {
                case.mode for case in self.cases if case.kind is kind
            }
            if observed_modes and observed_modes != _KIND_MODES[kind]:
                _error(
                    "runtime_trace_run_profile_invalid",
                    f"{kind.value} cases must freeze the complete rollout-mode census",
                )
        commit_scenarios = {
            case.scenario
            for case in self.cases
            if case.kind is RuntimeEventKind.COMMIT_CASE
        }
        if commit_scenarios and commit_scenarios != set(RootTransactionOutcome):
            _error(
                "runtime_trace_run_profile_invalid",
                "commit cases must freeze committed, rolled-back, and unknown outcomes",
            )
        training_subjects = {
            case.subject_id
            for case in self.cases
            if case.kind is RuntimeEventKind.TRAINING_CASE
        }
        committed_subjects = {
            case.subject_id
            for case in self.cases
            if case.kind is RuntimeEventKind.COMMIT_CASE
            and case.scenario is RootTransactionOutcome.COMMITTED
        }
        if training_subjects and training_subjects != committed_subjects:
            _error(
                "runtime_trace_run_profile_invalid",
                "direct training cases must exactly bind committed root subjects",
            )
        expansion_scenarios = {
            case.scenario
            for case in self.cases
            if case.kind is RuntimeEventKind.EXPANSION_UPDATE_CASE
        }
        if expansion_scenarios and expansion_scenarios != set(ExpansionUpdateScenario):
            _error(
                "runtime_trace_run_profile_invalid",
                "expansion update cases must freeze the complete receipt matrix",
            )
        sweep_scenarios = {
            case.scenario
            for case in self.cases
            if case.kind is RuntimeEventKind.SWEEP_CASE
        }
        if sweep_scenarios and sweep_scenarios != set(SweepScenario):
            _error(
                "runtime_trace_run_profile_invalid",
                "sweep cases must freeze the complete Gate D scenario matrix",
            )
        frame_scenarios = {
            case.scenario
            for case in self.cases
            if case.kind is RuntimeEventKind.FRAME_CASE
        }
        if frame_scenarios and frame_scenarios != set(FrameTerminalKind):
            _error(
                "runtime_trace_run_profile_invalid",
                "frame cases must freeze the complete terminal matrix",
            )
        object.__setattr__(
            self,
            "cases",
            tuple(
                sorted(
                    self.cases,
                    key=lambda case: runtime_case_id(
                        challenge_id=self.challenge_id,
                        kind=case.kind,
                        ordinal=case.ordinal,
                    ),
                )
            ),
        )

    @property
    def expected_cases(self) -> tuple[RuntimeExpectedCase, ...]:
        return tuple(
            RuntimeExpectedCase(
                kind=plan.kind,
                ordinal=plan.ordinal,
                case_id=runtime_case_id(
                    challenge_id=self.challenge_id,
                    kind=plan.kind,
                    ordinal=plan.ordinal,
                ),
                stratum=plan.grouping.stratum,
                scenario=plan.scenario,
                mode=plan.mode,
                subject_id=plan.subject_id,
                oracle_facts=plan.oracle_facts,
            )
            for plan in self.cases
        )

    def case(self, kind: RuntimeEventKind, ordinal: int) -> RuntimeExpectedCase:
        if type(kind) is not RuntimeEventKind:
            raise TypeError("kind must be RuntimeEventKind")
        _nonnegative_int(ordinal, "ordinal")
        for case in self.expected_cases:
            if case.kind is kind and case.ordinal == ordinal:
                return case
        _error("runtime_trace_case_unplanned", "case is absent from the frozen census")

    def as_dict(self) -> dict[str, object]:
        plans = {(plan.kind, plan.ordinal): plan for plan in self.cases}
        cases: list[dict[str, object]] = []
        for case in sorted(self.expected_cases, key=lambda item: item.case_id):
            grouping = plans[(case.kind, case.ordinal)].grouping
            cases.append(
                {
                    "case_id": case.case_id,
                    "kind": case.kind.value,
                    "ordinal": case.ordinal,
                    "scenario": case.scenario.value,
                    "mode": case.mode.value,
                    "subject_id": case.subject_id,
                    "oracle_facts": _wire_value(case.oracle_facts),
                    "grouping": grouping.as_dict(),
                    "stratum": case.stratum,
                }
            )
        return {
            "profile": RUNTIME_TRACE_RUN_PROFILE,
            "challenge_id": self.challenge_id,
            "budget": self.budget.as_dict(),
            "minimum_cases_per_stratum": self.minimum_cases_per_stratum,
            "cases": cases,
        }

    @property
    def payload(self) -> bytes:
        return _json(self.as_dict())


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    """Closed base; the collector accepts only exact concrete event classes."""

    case_id: str
    stratum: str
    mode: RuntimeLearningMode
    subject_id: str
    kind: ClassVar[RuntimeEventKind]

    def __post_init__(self) -> None:
        _identifier(self.case_id, "case_id")
        _identifier(self.stratum, "stratum")
        _require_case_mode(self.kind, self.mode)
        _identifier(self.subject_id, "subject_id")
        for field in fields(self):
            if field.name in _STRUCTURED_FACT_FIELDS:
                object.__setattr__(self, field.name, freeze_runtime_fact(
                    getattr(self, field.name), name=field.name,
                ))
            expected = (
                _SCENARIO_FACT_TYPES.get(self.kind)
                if field.name == "scenario"
                else _ENUM_FACT_TYPES.get(field.name)
            )
            if expected is not None and type(getattr(self, field.name)) is not expected:
                _error(
                    "runtime_trace_event_invalid",
                    f"{field.name} must be {expected.__name__}",
                )
        _validate_facts(self.kind, self.facts)
        _validate_subject_binding(self)

    @property
    def facts(self) -> dict[str, object]:
        facts: dict[str, object] = {}
        for field in fields(self):
            if field.name in {"case_id", "stratum", "mode", "subject_id"}:
                continue
            value = getattr(self, field.name)
            facts[field.name] = _wire_value(value)
        return facts

    @property
    def event_id(self) -> str:
        return self.case_id

    def as_dict(self) -> dict[str, object]:
        return {
            "event_id": self.event_id,
            "case_id": self.case_id,
            "kind": self.kind.value,
            "mode": self.mode.value,
            "stratum": self.stratum,
            "subject_id": self.subject_id,
            "facts": self.facts,
        }


@dataclass(frozen=True, slots=True)
class RpcCallEvent(RuntimeEvent):
    extracted_candidates: int
    extraction_seconds: float
    rpc_calls: int
    rpc_seconds: float
    rpc_errors: int
    telemetry_items: int
    telemetry_bytes: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.RPC_CALL


@dataclass(frozen=True, slots=True)
class LearningCycleEvent(RuntimeEvent):
    update_count: int
    update_seconds: float
    checkpoint_count: int
    checkpoint_seconds: float
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.LEARNING_CYCLE


@dataclass(frozen=True, slots=True)
class ResourceSnapshotEvent(RuntimeEvent):
    ticket_live: int
    frame_live: int
    normal_backlog_waiting: int
    normal_backlog_served: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.RESOURCE_SNAPSHOT


@dataclass(frozen=True, slots=True)
class QueueCycleEvent(RuntimeEvent):
    queue_attempts: int
    queue_full: int
    queue_dropped: int
    restart_pending: int
    restart_lost: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.QUEUE_CYCLE


@dataclass(frozen=True, slots=True)
class DbCycleEvent(RuntimeEvent):
    """DB cost counts; ``application_bytes`` is a typed result projection, not wire I/O."""

    queries: int
    rows: int
    application_bytes: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.DB_CYCLE


@dataclass(frozen=True, slots=True)
class ShadowCaseEvent(RuntimeEvent):
    baseline_insertion: object
    learned_insertion: object
    baseline_inserted_count: int
    learned_inserted_count: int
    baseline_dispatch: object
    learned_dispatch: object
    baseline_dispatched_count: int
    learned_dispatched_count: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.SHADOW_CASE


@dataclass(frozen=True, slots=True)
class CommitCaseEvent(RuntimeEvent):
    root_outcome: RootTransactionOutcome
    eligible_updates_before: int
    eligible_updates_after: int
    applied_updates_before: int
    applied_updates_after: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.COMMIT_CASE


@dataclass(frozen=True, slots=True)
class TrainingCaseEvent(RuntimeEvent):
    direct_value: float
    one_hop_value: float
    served_value: float
    direct_decision: object
    served_decision: object
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.TRAINING_CASE


@dataclass(frozen=True, slots=True)
class ExpansionUpdateCaseEvent(RuntimeEvent):
    scenario: ExpansionUpdateScenario
    eligible_count: int
    applied_update_count: int
    telemetry_count: int
    sample_weight_ppm: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.EXPANSION_UPDATE_CASE


@dataclass(frozen=True, slots=True)
class AdmissionCaseEvent(RuntimeEvent):
    fast_override_selection: object
    normal_persist_path: object
    observed_persist_path: object
    persist_invocation: object
    insert_result: object
    disabled_decision: object
    baseline_decision: object
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.ADMISSION_CASE


@dataclass(frozen=True, slots=True)
class SweepCaseEvent(RuntimeEvent):
    round_id: str
    candidate_id: str
    scenario: SweepScenario
    transition_chain_id: str
    transition_index: int
    transition_length: int
    expected_transition_terminal_count: int
    observed_transition_terminal_count: int
    round_index: int
    threshold_before: int
    expected_threshold_after: int
    observed_threshold_after: int
    expected_fixed_tail: object
    observed_fixed_tail: object
    expected_policy: object
    observed_policy: object
    expected_round_facts: object
    observed_round_facts: object
    cas_outcome: SweepCasOutcome
    horizon_index: int
    horizon_length: int
    attempt_count_before: int
    attempt_count_after: int
    considered_count: int
    controller_target_count: int
    selected_count: int
    network_failures: int
    process_failures: int
    urgency_without_failure: int
    urgency_with_failure: int
    cursor_before: object
    expected_cursor_after: object
    observed_cursor_after: object
    expected_cursor_advance_count: int
    observed_cursor_advance_count: int
    expected_retry_count: int
    observed_retry_count: int
    expected_blocked_count: int
    observed_blocked_count: int
    expected_publish_suppressed_count: int
    observed_publish_suppressed_count: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.SWEEP_CASE


@dataclass(frozen=True, slots=True)
class FrameCaseEvent(RuntimeEvent):
    frame_token_id: str
    terminal_kind: FrameTerminalKind
    acquired_count: int
    terminal_count: int
    released_count: int
    live_before: int
    live_after: int
    kind: ClassVar[RuntimeEventKind] = RuntimeEventKind.FRAME_CASE


TraceEvent: TypeAlias = (
    RpcCallEvent
    | LearningCycleEvent
    | ResourceSnapshotEvent
    | QueueCycleEvent
    | DbCycleEvent
    | ShadowCaseEvent
    | CommitCaseEvent
    | TrainingCaseEvent
    | ExpansionUpdateCaseEvent
    | AdmissionCaseEvent
    | SweepCaseEvent
    | FrameCaseEvent
)
_EVENT_CLASSES = {
    cls.kind: cls
    for cls in (
        RpcCallEvent,
        LearningCycleEvent,
        ResourceSnapshotEvent,
        QueueCycleEvent,
        DbCycleEvent,
        ShadowCaseEvent,
        CommitCaseEvent,
        TrainingCaseEvent,
        ExpansionUpdateCaseEvent,
        AdmissionCaseEvent,
        SweepCaseEvent,
        FrameCaseEvent,
    )
}
_FACT_FIELDS = {
    kind: frozenset(field.name for field in fields(cls))
    - {"case_id", "stratum", "mode", "subject_id"}
    for kind, cls in _EVENT_CLASSES.items()
}

_IDENTITY_FACT_FIELDS = frozenset({
    "round_id", "candidate_id", "transition_chain_id", "frame_token_id",
})
_STRUCTURED_FACT_FIELDS = frozenset({
    "baseline_insertion", "learned_insertion", "baseline_dispatch", "learned_dispatch",
    "direct_decision", "served_decision", "fast_override_selection",
    "normal_persist_path", "observed_persist_path", "persist_invocation", "insert_result",
    "disabled_decision", "baseline_decision", "expected_fixed_tail", "observed_fixed_tail",
    "expected_policy", "observed_policy", "expected_round_facts", "observed_round_facts",
    "cursor_before", "expected_cursor_after", "observed_cursor_after",
})


_ORACLE_FACT_FIELDS = {
    RuntimeEventKind.RPC_CALL: frozenset(),
    RuntimeEventKind.LEARNING_CYCLE: frozenset(),
    RuntimeEventKind.RESOURCE_SNAPSHOT: frozenset(),
    RuntimeEventKind.QUEUE_CYCLE: frozenset(),
    RuntimeEventKind.DB_CYCLE: frozenset(),
    RuntimeEventKind.SHADOW_CASE: frozenset(
        {
            "baseline_insertion",
            "baseline_inserted_count",
            "baseline_dispatch",
            "baseline_dispatched_count",
        }
    ),
    RuntimeEventKind.COMMIT_CASE: frozenset(
        {
            "root_outcome",
            "eligible_updates_before",
            "eligible_updates_after",
            "applied_updates_before",
        }
    ),
    RuntimeEventKind.TRAINING_CASE: frozenset(
        {"direct_value", "direct_decision"}
    ),
    RuntimeEventKind.EXPANSION_UPDATE_CASE: frozenset(
        {
            "scenario",
            "eligible_count",
            "applied_update_count",
            "telemetry_count",
            "sample_weight_ppm",
        }
    ),
    RuntimeEventKind.ADMISSION_CASE: frozenset(
        {
            "fast_override_selection",
            "normal_persist_path",
            "baseline_decision",
        }
    ),
    RuntimeEventKind.SWEEP_CASE: frozenset(
        {
            "round_id",
            "candidate_id",
            "scenario",
            "transition_chain_id",
            "transition_index",
            "transition_length",
            "expected_transition_terminal_count",
            "round_index",
            "threshold_before",
            "expected_threshold_after",
            "expected_fixed_tail",
            "expected_policy",
            "expected_round_facts",
            "horizon_index",
            "horizon_length",
            "considered_count",
            "controller_target_count",
            "selected_count",
            "cas_outcome",
            "cursor_before",
            "expected_cursor_after",
            "expected_cursor_advance_count",
            "expected_retry_count",
            "expected_blocked_count",
            "expected_publish_suppressed_count",
        }
    ),
    RuntimeEventKind.FRAME_CASE: frozenset(
        {"frame_token_id", "terminal_kind"}
    ),
}


@dataclass(frozen=True, slots=True)
class RuntimeTraceArtifact:
    payload: bytes
    event_count: int

    def __post_init__(self) -> None:
        if type(self.payload) is not bytes:
            raise TypeError("payload must be bytes")
        _nonnegative_int(self.event_count, "event_count")
        if len(self.payload) > MAX_RUNTIME_TRACE_BYTES or self.event_count > MAX_RUNTIME_EVENTS:
            _error("runtime_trace_artifact_invalid", "artifact exceeds the hard contract")

    @property
    def byte_count(self) -> int:
        return len(self.payload)


_FINALIZED_TOKEN = object()


@dataclass(frozen=True, slots=True, init=False)
class FinalizedRuntimeTrace:
    """Authoritatively decoded trace after bindings, budget, and census checks."""

    bindings: RuntimeTraceBindings
    events: tuple[TraceEvent, ...]
    artifact: RuntimeTraceArtifact

    def __init__(
        self,
        *,
        _token: object,
        bindings: RuntimeTraceBindings,
        events: tuple[TraceEvent, ...],
        artifact: RuntimeTraceArtifact,
    ) -> None:
        if _token is not _FINALIZED_TOKEN:
            raise TypeError("FinalizedRuntimeTrace must come from authoritative decode")
        object.__setattr__(self, "bindings", bindings)
        object.__setattr__(self, "events", events)
        object.__setattr__(self, "artifact", artifact)

    @classmethod
    def _verified(
        cls,
        bindings: RuntimeTraceBindings,
        events: tuple[TraceEvent, ...],
        artifact: RuntimeTraceArtifact,
    ) -> FinalizedRuntimeTrace:
        return cls(
            _token=_FINALIZED_TOKEN,
            bindings=bindings,
            events=events,
            artifact=artifact,
        )


class RuntimeTraceCollector:
    """Deterministic, thread-safe collector with exact census enforcement."""

    __slots__ = (
        "_artifact",
        "_base_size",
        "_bindings_json",
        "_budget",
        "_event_bytes",
        "_events",
        "_expected",
        "_failure",
        "_lock",
        "_total_event_bytes",
    )

    def __init__(
        self,
        *,
        bindings: RuntimeTraceBindings,
        run_profile: RuntimeTraceRunProfile,
    ) -> None:
        if type(bindings) is not RuntimeTraceBindings:
            raise TypeError("bindings must be RuntimeTraceBindings")
        if type(run_profile) is not RuntimeTraceRunProfile:
            raise TypeError("run_profile must be RuntimeTraceRunProfile")
        if not runtime_facts_equal(bindings.run_profile.as_dict(), run_profile.as_dict()):
            _error("runtime_trace_run_profile_mismatch", "bindings differ from run profile")
        self._bindings_json = _json(bindings.as_dict())
        self._budget = run_profile.budget
        self._expected = {case.case_id: case for case in run_profile.expected_cases}
        self._event_bytes: dict[str, bytes] = {}
        self._events: dict[str, TraceEvent] = {}
        self._total_event_bytes = 0
        self._artifact: RuntimeTraceArtifact | None = None
        self._failure: tuple[str, str] | None = None
        self._lock = Lock()
        self._base_size = len(_encode_trace(self._bindings_json, ()))
        if self._base_size > self._budget.max_bytes:
            _error("runtime_trace_budget_invalid", "byte budget cannot hold an empty envelope")

    @property
    def event_count(self) -> int:
        with self._lock:
            return len(self._event_bytes)

    @property
    def projected_bytes(self) -> int:
        with self._lock:
            return self._projected_bytes()

    @property
    def finalized(self) -> bool:
        with self._lock:
            return self._artifact is not None

    def append(self, event: TraceEvent) -> str:
        with self._lock:
            if self._artifact is not None:
                _error("runtime_trace_finalized", "cannot append after finalization")
            self._raise_failure()
            if type(event) not in _EVENT_CLASSES.values():
                self._poison("runtime_trace_event_invalid", "event type is outside the closed schema")
            expected = self._expected.get(event.case_id)
            if expected is None:
                self._poison("runtime_trace_case_unplanned", "case is outside the frozen census")
            if event.kind is not expected.kind or event.stratum != expected.stratum:
                self._poison("runtime_trace_case_mismatch", "event differs from its frozen case")
            if (
                event.mode is not expected.mode
                or event.subject_id != expected.subject_id
            ):
                self._poison(
                    "runtime_trace_case_mismatch",
                    "event differs from its frozen mode or subject",
                )
            if not runtime_facts_equal(runtime_event_oracle_facts(event), expected.oracle_facts):
                self._poison(
                    "runtime_trace_case_mismatch",
                    "event differs from its frozen expected-fact oracle",
                )
            if not _event_matches_scenario(expected, event):
                self._poison(
                    "runtime_trace_case_mismatch",
                    "event differs from its frozen scenario",
                )
            if event.case_id in self._event_bytes:
                self._poison("runtime_trace_duplicate_case", "case_id must be unique")
            encoded = _json(event.as_dict())
            count = len(self._event_bytes) + 1
            projected = self._base_size + self._total_event_bytes + len(encoded) + count - 1
            if count > self._budget.max_events or projected > self._budget.max_bytes:
                self._poison("runtime_trace_budget_exceeded", "runtime trace budget exceeded")
            self._event_bytes[event.case_id] = encoded
            self._events[event.case_id] = event
            self._total_event_bytes += len(encoded)
            return event.event_id

    def finalize(self) -> RuntimeTraceArtifact:
        with self._lock:
            self._raise_failure()
            if self._artifact is None:
                if set(self._event_bytes) != set(self._expected):
                    self._poison(
                        "runtime_trace_case_census_incomplete",
                        "runtime trace is missing expected cases",
                    )
                try:
                    _validate_event_sequences(tuple(self._events.values()))
                except LearningFrontierInputError as exc:
                    self._poison(exc.code, str(exc))
                ordered = tuple(value for _, value in sorted(self._event_bytes.items()))
                payload = _encode_trace(self._bindings_json, ordered)
                if len(payload) > self._budget.max_bytes:
                    self._poison("runtime_trace_budget_exceeded", "final trace exceeds byte budget")
                self._artifact = RuntimeTraceArtifact(
                    payload=payload,
                    event_count=len(ordered),
                )
            return self._artifact

    def _projected_bytes(self) -> int:
        return self._base_size + self._total_event_bytes + max(0, len(self._event_bytes) - 1)

    def _raise_failure(self) -> None:
        if self._failure is not None:
            _error(*self._failure)

    def _poison(self, code: str, message: str) -> None:
        self._failure = code, message
        _error(code, message)


def runtime_case_id(
    *,
    challenge_id: str,
    kind: RuntimeEventKind,
    ordinal: int,
) -> str:
    """Name a census entry using its existing challenge, kind, and ordinal."""

    _identifier(challenge_id, "challenge_id")
    if type(kind) is not RuntimeEventKind:
        raise TypeError("kind must be RuntimeEventKind")
    _nonnegative_int(ordinal, "ordinal")
    return _identifier(
        _json([challenge_id, kind.value, ordinal]).decode("ascii"),
        "case_id",
    )


def runtime_case_oracle_facts(
    *,
    kind: RuntimeEventKind,
    mode: RuntimeLearningMode,
    subject_id: str,
    expected_facts: Mapping[str, object],
) -> Mapping[str, object]:
    """Freeze the evaluator's gold-free expected operational facts before a run."""

    if type(kind) is not RuntimeEventKind:
        raise TypeError("kind must be RuntimeEventKind")
    _require_case_mode(kind, mode)
    _identifier(subject_id, "subject_id")
    if not isinstance(expected_facts, Mapping):
        raise TypeError("expected_facts must be a mapping")
    facts = dict(expected_facts)
    if set(facts) != set(_ORACLE_FACT_FIELDS[kind]):
        _error(
            "runtime_trace_oracle_invalid",
            f"{kind.value} expected-fact fields are not exact",
        )
    _validate_fact_values(kind, facts)
    return MappingProxyType({
        name: freeze_runtime_fact(value, name=name) for name, value in facts.items()
    })


def runtime_event_oracle_facts(event: TraceEvent) -> Mapping[str, object]:
    """Project one event for comparison with the independently frozen oracle."""

    if type(event) not in _EVENT_CLASSES.values():
        raise TypeError("event is outside the closed runtime trace schema")
    facts = event.facts
    return runtime_case_oracle_facts(
        kind=event.kind,
        mode=event.mode,
        subject_id=event.subject_id,
        expected_facts={name: facts[name] for name in _ORACLE_FACT_FIELDS[event.kind]},
    )


def sweep_case_subject_id(
    *,
    round_id: str,
    candidate_id: str,
    transition_chain_id: str,
    transition_index: int,
) -> str:
    """Bind one planned sweep observation to its transition-chain position."""

    return _identifier(
        _json({
            "candidate_id": _identifier(candidate_id, "candidate_id"),
            "round_id": _identifier(round_id, "round_id"),
            "transition_chain_id": _identifier(transition_chain_id, "transition_chain_id"),
            "transition_index": _nonnegative_int(transition_index, "transition_index"),
        }).decode("ascii"),
        "subject_id",
    )


def _require_case_scenario(
    kind: RuntimeEventKind,
    scenario: RuntimeCaseScenarioValue,
) -> None:
    if kind is RuntimeEventKind.COMMIT_CASE:
        if type(scenario) is not RootTransactionOutcome:
            raise TypeError("commit scenario must be RootTransactionOutcome")
        return
    if kind is RuntimeEventKind.FRAME_CASE:
        if type(scenario) is not FrameTerminalKind:
            raise TypeError("frame scenario must be FrameTerminalKind")
        return
    if kind is RuntimeEventKind.SWEEP_CASE:
        if type(scenario) is not SweepScenario:
            raise TypeError("sweep scenario must be SweepScenario")
        return
    if kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
        if type(scenario) is not ExpansionUpdateScenario:
            raise TypeError("expansion update scenario must be ExpansionUpdateScenario")
        return
    if scenario is not RuntimeCaseScenario.MEASUREMENT:
        raise TypeError("non-commit/frame scenario must be MEASUREMENT")


def _require_case_mode(
    kind: RuntimeEventKind,
    mode: RuntimeLearningMode,
) -> None:
    if type(mode) is not RuntimeLearningMode:
        raise TypeError("mode must be RuntimeLearningMode")
    if mode not in _KIND_MODES[kind]:
        _error(
            "runtime_trace_mode_invalid",
            f"{kind.value} cannot provide {mode.value} rollout evidence",
        )


def _decode_case_scenario(
    kind: RuntimeEventKind,
    value: object,
) -> RuntimeCaseScenarioValue:
    try:
        if kind is RuntimeEventKind.COMMIT_CASE:
            return RootTransactionOutcome(value)
        if kind is RuntimeEventKind.FRAME_CASE:
            return FrameTerminalKind(value)
        if kind is RuntimeEventKind.SWEEP_CASE:
            return SweepScenario(value)
        if kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
            return ExpansionUpdateScenario(value)
        return RuntimeCaseScenario(value)
    except (TypeError, ValueError) as exc:
        _error("runtime_trace_run_profile_invalid", f"invalid case scenario: {exc}")


def _event_matches_scenario(
    case: RuntimeExpectedCase,
    event: TraceEvent,
) -> bool:
    if case.kind is RuntimeEventKind.COMMIT_CASE:
        return type(event) is CommitCaseEvent and event.root_outcome is case.scenario
    if case.kind is RuntimeEventKind.FRAME_CASE:
        return type(event) is FrameCaseEvent and event.terminal_kind is case.scenario
    if case.kind is RuntimeEventKind.SWEEP_CASE:
        return type(event) is SweepCaseEvent and event.scenario is case.scenario
    if case.kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
        return (
            type(event) is ExpansionUpdateCaseEvent
            and event.scenario is case.scenario
        )
    return case.scenario is RuntimeCaseScenario.MEASUREMENT


def require_expected_case(
    case: object,
    kind: RuntimeEventKind,
    *,
    mode: RuntimeLearningMode,
    subject_id: str,
) -> RuntimeExpectedCase:
    """Validate a wrapper's case authority without accepting raw identifiers."""

    if type(case) is not RuntimeExpectedCase:
        raise TypeError("case must be RuntimeExpectedCase")
    if case.kind is not kind:
        _error("runtime_trace_case_mismatch", f"wrapper requires a {kind.value} case")
    if case.mode is not mode or case.subject_id != subject_id:
        _error(
            "runtime_trace_case_mismatch",
            "wrapper mode or subject differs from the frozen case",
        )
    return case


def decode_runtime_trace_run_profile(raw: bytes | str) -> RuntimeTraceRunProfile:
    encoded, root = _decode_canonical_object(raw, "runtime_trace_run_profile_invalid")
    _fields(root, {"profile", "challenge_id", "budget", "minimum_cases_per_stratum", "cases"})
    if root["profile"] != RUNTIME_TRACE_RUN_PROFILE:
        _error("runtime_trace_run_profile_invalid", "unsupported run profile")
    budget = _object(root["budget"], "budget")
    _fields(budget, {"max_events", "max_bytes"})
    raw_cases = root["cases"]
    if type(raw_cases) is not list:
        _error("runtime_trace_run_profile_invalid", "cases must be a list")
    plans: list[RuntimeCasePlan] = []
    for index, value in enumerate(raw_cases):
        case = _object(value, f"cases[{index}]")
        _fields(
            case,
            {
                "case_id",
                "kind",
                "ordinal",
                "scenario",
                "mode",
                "subject_id",
                "oracle_facts",
                "grouping",
                "stratum",
            },
        )
        group = _object(case["grouping"], f"cases[{index}].grouping")
        _fields(group, {"workload", "apex_group", "template_group"})
        try:
            kind = RuntimeEventKind(case["kind"])
            workload = RuntimeWorkload(group["workload"])
            mode = RuntimeLearningMode(case["mode"])
        except (TypeError, ValueError) as exc:
            _error("runtime_trace_run_profile_invalid", f"unsupported case enum: {exc}")
        plans.append(
            RuntimeCasePlan(
                kind=kind,
                ordinal=_nonnegative_int(case["ordinal"], "ordinal"),
                grouping=RuntimeGroupingFacts(
                    workload=workload,
                    apex_group=_identifier(group["apex_group"], "apex_group"),
                    template_group=_identifier(group["template_group"], "template_group"),
                ),
                scenario=_decode_case_scenario(kind, case["scenario"]),
                mode=mode,
                subject_id=_identifier(
                    case["subject_id"], "subject_id"
                ),
                oracle_facts=_object(case["oracle_facts"], "oracle_facts"),
            )
        )
    profile = RuntimeTraceRunProfile(
        challenge_id=_identifier(root["challenge_id"], "challenge_id"),
        budget=TraceBudget(
            max_events=_positive_int(budget["max_events"], "max_events"),
            max_bytes=_positive_int(budget["max_bytes"], "max_bytes"),
        ),
        minimum_cases_per_stratum=_positive_int(
            root["minimum_cases_per_stratum"], "minimum_cases_per_stratum"
        ),
        cases=tuple(plans),
    )
    if encoded != profile.payload:
        _error("runtime_trace_run_profile_invalid", "run profile is not canonical")
    return profile


def decode_and_verify_runtime_trace(
    raw: bytes | str,
    *,
    bindings: RuntimeTraceBindings,
    run_profile: RuntimeTraceRunProfile,
) -> FinalizedRuntimeTrace:
    """Decode through the same schema, census, and budget authority as writing."""

    encoded, root = _decode_canonical_object(raw, "runtime_trace_invalid")
    _fields(root, {"profile", "bindings", "events"})
    if root["profile"] != RUNTIME_TRACE_PROFILE:
        _error("runtime_trace_invalid", "unsupported runtime trace")
    observed_bindings = _object(root["bindings"], "bindings")
    _fields(observed_bindings, set(_BINDING_NAMES))
    parsed_bindings = RuntimeTraceBindings(
        challenge_id=_identifier(observed_bindings["challenge_id"], "challenge_id"),
        run_profile=decode_runtime_trace_run_profile(_json(observed_bindings["run_profile"])),
    )
    if not runtime_facts_equal(parsed_bindings.as_dict(), bindings.as_dict()):
        _error("runtime_trace_binding_mismatch", "runtime trace bindings differ")
    raw_events = root["events"]
    if type(raw_events) is not list or len(raw_events) > MAX_RUNTIME_EVENTS:
        _error("runtime_trace_invalid", "events must be a bounded list")
    collector = RuntimeTraceCollector(bindings=bindings, run_profile=run_profile)
    parsed: list[TraceEvent] = []
    for index, value in enumerate(raw_events):
        item = _object(value, f"events[{index}]")
        _fields(
            item,
            {
                "event_id",
                "case_id",
                "kind",
                "mode",
                "stratum",
                "subject_id",
                "facts",
            },
        )
        try:
            kind = RuntimeEventKind(item["kind"])
            mode = RuntimeLearningMode(item["mode"])
        except (TypeError, ValueError) as exc:
            _error("runtime_trace_invalid", f"unsupported event kind: {exc}")
        facts = _object(item["facts"], f"events[{index}].facts")
        _fields(facts, set(_FACT_FIELDS[kind]))
        arguments = dict(facts)
        try:
            if kind is RuntimeEventKind.COMMIT_CASE:
                arguments["root_outcome"] = RootTransactionOutcome(
                    arguments["root_outcome"]
                )
            elif kind is RuntimeEventKind.SWEEP_CASE:
                arguments["scenario"] = SweepScenario(arguments["scenario"])
                arguments["cas_outcome"] = SweepCasOutcome(
                    arguments["cas_outcome"]
                )
            elif kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
                arguments["scenario"] = ExpansionUpdateScenario(
                    arguments["scenario"]
                )
            elif kind is RuntimeEventKind.FRAME_CASE:
                arguments["terminal_kind"] = FrameTerminalKind(
                    arguments["terminal_kind"]
                )
        except (TypeError, ValueError) as exc:
            _error("runtime_trace_event_invalid", f"invalid event enum: {exc}")
        event = _EVENT_CLASSES[kind](
            case_id=_identifier(item["case_id"], "case_id"),
            stratum=_identifier(item["stratum"], "stratum"),
            mode=mode,
            subject_id=_identifier(
                item["subject_id"], "subject_id"
            ),
            **arguments,
        )
        if item["event_id"] != event.event_id:
            _error("runtime_trace_invalid", "event identity is noncanonical")
        collector.append(event)
        parsed.append(event)
    artifact = collector.finalize()
    if encoded != artifact.payload:
        _error("runtime_trace_invalid", "runtime trace is not canonical")
    return FinalizedRuntimeTrace._verified(parsed_bindings, tuple(parsed), artifact)


def _validate_fact_values(kind: RuntimeEventKind, facts: Mapping[str, object]) -> None:
    enum_fields = dict(_ENUM_FACT_TYPES)
    scenario_type = _SCENARIO_FACT_TYPES.get(kind)
    if scenario_type is not None:
        enum_fields["scenario"] = scenario_type
    number_fields = {
        "extraction_seconds",
        "rpc_seconds",
        "update_seconds",
        "checkpoint_seconds",
        "direct_value",
        "one_hop_value",
        "served_value",
    }
    for name, enum_type in enum_fields.items():
        if name in facts:
            try:
                enum_type(facts[name])
            except (TypeError, ValueError):
                _error("runtime_trace_event_invalid", f"{name} has an invalid enum value")
    for name in _IDENTITY_FACT_FIELDS & set(facts):
        _identifier(facts[name], name)
    for name in _STRUCTURED_FACT_FIELDS & set(facts):
        freeze_runtime_fact(facts[name], name=name)
    for name in number_fields & set(facts):
        if name.endswith("_seconds"):
            _positive_number(facts[name], name)
        else:
            _range_number(facts[name], name, 0.0, 100.0)
    classified = set(enum_fields) | _IDENTITY_FACT_FIELDS | _STRUCTURED_FACT_FIELDS | number_fields
    for name in set(facts) - classified:
        _nonnegative_int(facts[name], name)


def _validate_facts(kind: RuntimeEventKind, facts: Mapping[str, object]) -> None:
    if set(facts) != set(_FACT_FIELDS[kind]):
        _error("runtime_trace_event_invalid", "event fact fields are not exact")
    _validate_fact_values(kind, facts)

    # Each assertion/ratio case carries non-vacuous primitive preconditions.
    if kind is RuntimeEventKind.RPC_CALL and (
        facts["rpc_calls"] == 0 or facts["rpc_errors"] > facts["rpc_calls"]
    ):
        _error("runtime_trace_event_invalid", "RPC counts are inconsistent")
    if kind is RuntimeEventKind.LEARNING_CYCLE and (
        facts["update_count"] == 0 or facts["checkpoint_count"] == 0
    ):
        _error("runtime_trace_event_invalid", "learning counts must be positive")
    if kind is RuntimeEventKind.RESOURCE_SNAPSHOT and (
        facts["normal_backlog_waiting"] == 0
        or facts["normal_backlog_served"] > facts["normal_backlog_waiting"]
    ):
        _error("runtime_trace_event_invalid", "snapshot requires a real waiting backlog")
    if kind is RuntimeEventKind.QUEUE_CYCLE and (
        facts["queue_attempts"] == 0
        or facts["queue_full"] > facts["queue_attempts"]
        or facts["queue_dropped"] > facts["queue_attempts"]
        or facts["restart_pending"] == 0
        or facts["restart_lost"] > facts["restart_pending"]
    ):
        _error("runtime_trace_event_invalid", "queue/restart counts are inconsistent")
    if kind is RuntimeEventKind.DB_CYCLE and facts["queries"] == 0:
        _error("runtime_trace_event_invalid", "DB case requires a query")
    if kind is RuntimeEventKind.COMMIT_CASE:
        eligible_delta = (
            facts["eligible_updates_after"] - facts["eligible_updates_before"]
        )
        applied_delta = (
            facts["applied_updates_after"] - facts["applied_updates_before"]
        )
        committed = facts["root_outcome"] == RootTransactionOutcome.COMMITTED.value
        if (
            eligible_delta <= 0
            or applied_delta < 0
            or (committed and applied_delta != eligible_delta)
            or (not committed and applied_delta != 0)
        ):
            _error(
                "runtime_trace_event_invalid",
                "commit case deltas disagree with the root transaction outcome",
            )
    if kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
        scenario = ExpansionUpdateScenario(facts["scenario"])
        expected = {
            ExpansionUpdateScenario.EXACT_EXPANSION: (
                1,
                1,
                0,
                EXPANSION_SAMPLE_WEIGHT_SCALE,
            ),
            ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY: (0, 0, 1, 0),
        }
        observed = (
            facts["eligible_count"],
            facts["applied_update_count"],
            facts["telemetry_count"],
            facts["sample_weight_ppm"],
        )
        if scenario is ExpansionUpdateScenario.TOP1_WEAK_CORRECTION:
            valid = (
                observed[:3] == (1, 1, 0)
                and 0 < observed[3] < EXPANSION_SAMPLE_WEIGHT_SCALE
            )
        else:
            valid = observed == expected[scenario]
        if not valid:
            _error(
                "runtime_trace_event_invalid",
                "expansion receipt disagrees with its frozen update semantics",
            )
    if kind is RuntimeEventKind.SWEEP_CASE:
        scenario = SweepScenario(facts["scenario"])
        horizon = scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
        controller = scenario in {
            SweepScenario.CONTROLLER_OVERSHOOT,
            SweepScenario.CONTROLLER_UNDERSHOOT,
            SweepScenario.CONTROLLER_DEADBAND,
            SweepScenario.CONTROLLER_NO_OBSERVATIONS,
        }
        if (
            facts["selected_count"] > facts["considered_count"]
            or facts["controller_target_count"] > facts["considered_count"]
            or facts["transition_length"] == 0
            or facts["transition_index"] >= facts["transition_length"]
            or facts["attempt_count_after"] < facts["attempt_count_before"]
            or facts["attempt_count_after"] - facts["attempt_count_before"] > 1
            or (
                horizon
                and (
                    facts["horizon_length"] < 2
                    or facts["horizon_index"] >= facts["horizon_length"]
                )
            )
            or (
                not horizon
                and (
                    facts["horizon_index"] != 0
                    or facts["horizon_length"] != 1
                )
            )
            or (
                scenario is SweepScenario.FAILURE_INVARIANCE
                and facts["network_failures"] + facts["process_failures"] == 0
            )
            or (
                scenario is not SweepScenario.FAILURE_INVARIANCE
                and facts["network_failures"] + facts["process_failures"] != 0
            )
            or (
                scenario is SweepScenario.CONTROLLER_OVERSHOOT
                and (
                    facts["considered_count"] == 0
                    or facts["controller_target_count"] == 0
                    or facts["selected_count"] <= facts["controller_target_count"]
                    or facts["expected_threshold_after"]
                    <= facts["threshold_before"]
                )
            )
            or (
                scenario is SweepScenario.CONTROLLER_UNDERSHOOT
                and (
                    facts["considered_count"] == 0
                    or facts["controller_target_count"] == 0
                    or facts["selected_count"] >= facts["controller_target_count"]
                    or facts["expected_threshold_after"]
                    >= facts["threshold_before"]
                )
            )
            or (
                scenario is SweepScenario.CONTROLLER_DEADBAND
                and (
                    facts["considered_count"] == 0
                    or facts["controller_target_count"] == 0
                    or facts["selected_count"] != facts["controller_target_count"]
                    or facts["expected_threshold_after"]
                    != facts["threshold_before"]
                )
            )
            or (
                scenario is SweepScenario.CONTROLLER_NO_OBSERVATIONS
                and (
                    facts["considered_count"] != 0
                    or facts["controller_target_count"] != 0
                    or facts["selected_count"] != 0
                    or facts["expected_threshold_after"]
                    != facts["threshold_before"]
                )
            )
            or (
                not controller
                and facts["considered_count"] == 0
            )
            or (
                scenario is SweepScenario.RECOVERED_RESTART
                and facts["expected_threshold_after"] != facts["threshold_before"]
            )
            or any(
                facts[name] > 1
                for name in {
                    "expected_cursor_advance_count",
                    "observed_cursor_advance_count",
                    "expected_retry_count",
                    "observed_retry_count",
                    "expected_blocked_count",
                    "observed_blocked_count",
                    "expected_transition_terminal_count",
                    "observed_transition_terminal_count",
                    "expected_publish_suppressed_count",
                    "observed_publish_suppressed_count",
                }
            )
        ):
            _error(
                "runtime_trace_event_invalid",
                "sweep facts disagree with the frozen scenario",
            )
        expected_cas = {
            SweepScenario.CONTROLLER_OVERSHOOT: SweepCasOutcome.APPLIED,
            SweepScenario.CONTROLLER_UNDERSHOOT: SweepCasOutcome.APPLIED,
            SweepScenario.CONTROLLER_DEADBAND: SweepCasOutcome.APPLIED,
            SweepScenario.CONTROLLER_NO_OBSERVATIONS: SweepCasOutcome.APPLIED,
            SweepScenario.FAILURE_INVARIANCE: SweepCasOutcome.APPLIED,
            SweepScenario.NEVER_ATTEMPTED_HORIZON: SweepCasOutcome.APPLIED,
            SweepScenario.RECOVERED_RESTART: SweepCasOutcome.APPLIED,
            SweepScenario.ROLLOVER_APPLIED: SweepCasOutcome.APPLIED,
            SweepScenario.ROLLOVER_STALE_RETRY: SweepCasOutcome.STALE_RETRY,
            SweepScenario.ROLLOVER_STALE_TERMINAL: SweepCasOutcome.STALE_RETRY,
            SweepScenario.CURSOR_READBACK_MATCH: SweepCasOutcome.READBACK_MATCH,
            SweepScenario.CURSOR_READBACK_MISMATCH: SweepCasOutcome.READBACK_MISMATCH,
        }[scenario]
        if facts["cas_outcome"] != expected_cas.value:
            _error(
                "runtime_trace_event_invalid",
                "sweep CAS outcome disagrees with the frozen scenario",
            )
        expected_transition = {
            SweepCasOutcome.APPLIED: (1, 0, 0),
            SweepCasOutcome.STALE_RETRY: (0, 1, 0),
            SweepCasOutcome.READBACK_MATCH: (1, 0, 0),
            SweepCasOutcome.READBACK_MISMATCH: (0, 0, 1),
        }[expected_cas]
        frozen_transition = (
            facts["expected_cursor_advance_count"],
            facts["expected_retry_count"],
            facts["expected_blocked_count"],
        )
        observed_transition = (
            facts["observed_cursor_advance_count"],
            facts["observed_retry_count"],
            facts["observed_blocked_count"],
        )
        cursor_matches = runtime_facts_equal(
            facts["expected_cursor_after"], facts["observed_cursor_after"],
        )
        continues = scenario is SweepScenario.ROLLOVER_STALE_RETRY
        expected_terminal_count = 0 if continues else 1
        expected_publish_suppressed_count = int(
            scenario is SweepScenario.CURSOR_READBACK_MISMATCH
        )
        if (
            frozen_transition != expected_transition
            or observed_transition != expected_transition
            or facts["expected_transition_terminal_count"]
            != expected_terminal_count
            or facts["observed_transition_terminal_count"]
            != expected_terminal_count
            or facts["expected_publish_suppressed_count"]
            != expected_publish_suppressed_count
            or facts["observed_publish_suppressed_count"]
            != expected_publish_suppressed_count
            or (
                continues
                and facts["transition_index"] >= facts["transition_length"] - 1
            )
            or (
                not continues
                and facts["transition_index"] != facts["transition_length"] - 1
            )
            or cursor_matches
            is not (expected_cas in {SweepCasOutcome.APPLIED, SweepCasOutcome.READBACK_MATCH})
            or (
                expected_cas in {SweepCasOutcome.APPLIED, SweepCasOutcome.READBACK_MATCH}
                and runtime_facts_equal(facts["cursor_before"], facts["expected_cursor_after"])
            )
        ):
            _error(
                "runtime_trace_event_invalid",
                "sweep cursor transition disagrees with the CAS outcome",
            )
        for name in {
            "threshold_before",
            "expected_threshold_after",
            "observed_threshold_after",
            "urgency_without_failure",
            "urgency_with_failure",
        }:
            if facts[name] > URGENCY_MAX:
                _error("runtime_trace_event_invalid", f"{name} exceeds URGENCY_MAX")
    if kind is RuntimeEventKind.FRAME_CASE:
        terminal = FrameTerminalKind(facts["terminal_kind"])
        counts = (
            facts["acquired_count"],
            facts["terminal_count"],
            facts["released_count"],
        )
        if terminal in _FRAME_WITHOUT_OWNER:
            valid = counts == (0, 0, 0)
        else:
            valid = counts == (1, 1, 1)
        if not valid or facts["live_before"] != 0 or facts["live_after"] != 0:
            _error(
                "runtime_trace_event_invalid",
                "frame lifecycle must start and finish fully released",
            )


def _validate_subject_binding(event: RuntimeEvent) -> None:
    if type(event) is SweepCaseEvent:
        expected = sweep_case_subject_id(
            round_id=event.round_id,
            candidate_id=event.candidate_id,
            transition_chain_id=event.transition_chain_id,
            transition_index=event.transition_index,
        )
        if event.subject_id != expected:
            _error(
                "runtime_trace_event_invalid",
                "sweep subject does not bind its round and candidate",
            )
    elif type(event) is FrameCaseEvent:
        if event.subject_id != event.frame_token_id:
            _error(
                "runtime_trace_event_invalid",
                "frame subject does not bind its frame token",
            )


def _validate_event_sequences(events: tuple[TraceEvent, ...]) -> None:
    committed = {
        event.subject_id: event
        for event in events
        if type(event) is CommitCaseEvent
        and event.root_outcome is RootTransactionOutcome.COMMITTED
    }
    training = tuple(event for event in events if type(event) is TrainingCaseEvent)
    if training and {event.subject_id for event in training} != set(committed):
        _error(
            "runtime_trace_sequence_invalid",
            "direct training receipts do not match committed root subjects",
        )

    transition_chains: dict[str, list[SweepCaseEvent]] = {}
    timelines: dict[str, list[SweepCaseEvent]] = {}
    for event in events:
        if type(event) is SweepCaseEvent:
            transition_chains.setdefault(event.transition_chain_id, []).append(
                event
            )
        if (
            type(event) is SweepCaseEvent
            and event.scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
        ):
            timelines.setdefault(event.candidate_id, []).append(event)
    for chain, members in transition_chains.items():
        ordered = sorted(members, key=lambda event: event.transition_index)
        lengths = {event.transition_length for event in ordered}
        if len(lengths) != 1 or len(ordered) != next(iter(lengths)):
            _error(
                "runtime_trace_sequence_invalid",
                f"transition chain {chain} is incomplete",
            )
        if [event.transition_index for event in ordered] != list(range(len(ordered))):
            _error(
                "runtime_trace_sequence_invalid",
                "transition chain indexes are not contiguous",
            )
        if len({event.stratum for event in ordered}) != 1:
            _error(
                "runtime_trace_sequence_invalid",
                "transition chain crosses frozen strata",
            )
        continuations = tuple(
            event
            for event in ordered
            if event.scenario is SweepScenario.ROLLOVER_STALE_RETRY
        )
        if continuations:
            if (
                any(
                    event.scenario is not SweepScenario.ROLLOVER_STALE_RETRY
                    for event in ordered[:-1]
                )
                or ordered[-1].scenario
                not in {
                    SweepScenario.ROLLOVER_APPLIED,
                    SweepScenario.ROLLOVER_STALE_TERMINAL,
                }
            ):
                _error(
                    "runtime_trace_sequence_invalid",
                    "stale retry chain lacks an applied or terminal outcome",
                )
        elif len(ordered) != 1:
            _error(
                "runtime_trace_sequence_invalid",
                "non-retry transitions cannot form a multi-event chain",
            )
    for candidate, members in timelines.items():
        ordered = sorted(members, key=lambda event: event.horizon_index)
        lengths = {event.horizon_length for event in ordered}
        if len(lengths) != 1 or len(ordered) != next(iter(lengths)):
            _error(
                "runtime_trace_sequence_invalid",
                f"candidate {candidate} has an incomplete horizon",
            )
        if [event.horizon_index for event in ordered] != list(range(len(ordered))):
            _error("runtime_trace_sequence_invalid", "horizon indexes are not contiguous")
        if len({event.stratum for event in ordered}) != 1:
            _error("runtime_trace_sequence_invalid", "candidate crosses frozen strata")
        if len({event.round_id for event in ordered}) != len(ordered):
            _error("runtime_trace_sequence_invalid", "round identities must be unique")
        if ordered[0].attempt_count_before != 0:
            _error("runtime_trace_sequence_invalid", "candidate was not initially unattempted")
        for previous, current in zip(ordered, ordered[1:]):
            if (
                current.attempt_count_before != previous.attempt_count_after
                or current.round_index != previous.round_index + 1
            ):
                _error(
                    "runtime_trace_sequence_invalid",
                    "attempt counters or round indexes are discontinuous",
                )


def _encode_trace(bindings: bytes, events: tuple[bytes, ...]) -> bytes:
    return (
        b'{"bindings":'
        + bindings
        + b',"events":['
        + b",".join(events)
        + b'],"profile":'
        + _json(RUNTIME_TRACE_PROFILE)
        + b"}"
    )


def _decode_canonical_object(raw: bytes | str, code: str) -> tuple[bytes, dict[str, object]]:
    if type(raw) is str:
        try:
            encoded = raw.encode("ascii")
        except UnicodeError as exc:
            _error(code, f"input is not canonical ASCII: {exc}")
    elif type(raw) is bytes:
        encoded = raw
    else:
        raise TypeError("encoded artifact must be bytes or str")
    if len(encoded) > MAX_RUNTIME_TRACE_BYTES:
        _error(code, "encoded artifact exceeds byte bound")
    try:
        value = json.loads(encoded, object_pairs_hook=_unique_object)
    except LearningFrontierInputError:
        raise
    except (
        UnicodeError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        _error(code, f"invalid JSON artifact: {exc}")
    _validate_json_depth(value, code=code)
    return encoded, _object(value, "artifact")


def _validate_json_depth(value: object, *, code: str) -> None:
    pending = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > MAX_RUNTIME_JSON_DEPTH:
            _error(code, "JSON artifact exceeds the nesting-depth bound")
        if type(current) is dict:
            pending.extend((item, depth + 1) for item in current.values())
        elif type(current) is list:
            pending.extend((item, depth + 1) for item in current)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            _error("runtime_trace_invalid", f"duplicate JSON key: {name}")
        result[name] = value
    return result


def _object(value: object, name: str) -> dict[str, object]:
    if type(value) is not dict:
        _error("runtime_trace_invalid", f"{name} must be an object")
    return value


def _fields(value: Mapping[str, object], expected: set[str]) -> None:
    if set(value) != expected:
        _error("runtime_trace_invalid", "artifact fields must be exact")


def _json(value: object) -> bytes:
    try:
        return json.dumps(
            _wire_value(value),
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError) as exc:
        _error("runtime_trace_encoding_invalid", f"cannot encode canonical JSON: {exc}")


def freeze_runtime_fact(value: object, *, name: str = "fact") -> object:
    """Copy a bounded JSON value into immutable containers before execution."""

    def freeze(current: object, depth: int) -> object:
        # Reserve the outer trace/bindings/profile/case/facts envelope levels.
        if depth > MAX_RUNTIME_JSON_DEPTH - 8:
            _error("runtime_trace_value_invalid", f"{name} exceeds the nesting-depth bound")
        if current is None or type(current) in (str, bool, int):
            return current
        if type(current) is float and math.isfinite(current):
            return current
        if type(current) in (list, tuple):
            return tuple(freeze(item, depth + 1) for item in current)
        if isinstance(current, Mapping):
            if any(type(key) is not str for key in current):
                _error("runtime_trace_value_invalid", f"{name} requires string object keys")
            return MappingProxyType({
                key: freeze(item, depth + 1) for key, item in current.items()
            })
        _error("runtime_trace_value_invalid", f"{name} must be a finite JSON value")

    return freeze(value, 1)


def _wire_value(value: object) -> object:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {name: _wire_value(item) for name, item in value.items()}
    if type(value) in (list, tuple):
        return [_wire_value(item) for item in value]
    return value


def runtime_facts_equal(left: object, right: object) -> bool:
    """Compare structured operational facts without bool/int coercion."""

    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(
            runtime_facts_equal(left[name], right[name]) for name in left
        )
    if type(left) in (list, tuple) and type(right) in (list, tuple):
        return len(left) == len(right) and all(
            runtime_facts_equal(a, b) for a, b in zip(left, right)
        )
    return type(left) is type(right) and left == right


def _identifier(value: object, name: str) -> str:
    if (
        type(value) is not str
        or not value
        or len(value) > MAX_RUNTIME_IDENTIFIER_LENGTH
    ):
        _error("runtime_trace_value_invalid", f"{name} must be a nonempty bounded identifier")
    return value


def _nonnegative_int(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= MAX_EXACT_INTEGER:
        _error("runtime_trace_value_invalid", f"{name} must be an exact nonnegative integer")
    return value


def _positive_int(value: object, name: str) -> int:
    result = _nonnegative_int(value, name)
    if result == 0:
        _error("runtime_trace_value_invalid", f"{name} must be positive")
    return result


def _positive_number(value: object, name: str) -> float:
    if type(value) not in (int, float):
        _error("runtime_trace_value_invalid", f"{name} must be numeric")
    try:
        result = float(value)
    except OverflowError:
        _error("runtime_trace_value_invalid", f"{name} must be positive and finite")
    if not math.isfinite(result) or not 0.0 < result <= MAX_EXACT_INTEGER:
        _error("runtime_trace_value_invalid", f"{name} must be positive and finite")
    return result


def _range_number(value: object, name: str, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float):
        _error("runtime_trace_value_invalid", f"{name} must be numeric")
    try:
        result = float(value)
    except OverflowError:
        _error("runtime_trace_value_invalid", f"{name} is outside its closed range")
    if not math.isfinite(result) or not minimum <= result <= maximum:
        _error("runtime_trace_value_invalid", f"{name} is outside its closed range")
    return result


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "AdmissionCaseEvent",
    "CommitCaseEvent",
    "DbCycleEvent",
    "EXPANSION_SAMPLE_WEIGHT_SCALE",
    "ExpansionUpdateCaseEvent",
    "ExpansionUpdateScenario",
    "FinalizedRuntimeTrace",
    "FrameCaseEvent",
    "FrameTerminalKind",
    "LearningCycleEvent",
    "MAX_RUNTIME_EVENTS",
    "MAX_RUNTIME_JSON_DEPTH",
    "MAX_RUNTIME_TRACE_BYTES",
    "QueueCycleEvent",
    "RUNTIME_TRACE_PROFILE",
    "RUNTIME_TRACE_RUN_PROFILE",
    "RootTransactionOutcome",
    "ResourceSnapshotEvent",
    "RpcCallEvent",
    "RuntimeCasePlan",
    "RuntimeCaseScenario",
    "RuntimeEventKind",
    "RuntimeExpectedCase",
    "RuntimeGroupingFacts",
    "RuntimeLearningMode",
    "RuntimeTraceArtifact",
    "RuntimeTraceBindings",
    "RuntimeTraceCollector",
    "RuntimeTraceRunProfile",
    "RuntimeWorkload",
    "ShadowCaseEvent",
    "SweepCaseEvent",
    "SweepCasOutcome",
    "SweepScenario",
    "TraceBudget",
    "TraceEvent",
    "TrainingCaseEvent",
    "decode_and_verify_runtime_trace",
    "decode_runtime_trace_run_profile",
    "freeze_runtime_fact",
    "require_expected_case",
    "runtime_case_id",
    "runtime_case_oracle_facts",
    "runtime_event_oracle_facts",
    "runtime_facts_equal",
    "sweep_case_subject_id",
]
