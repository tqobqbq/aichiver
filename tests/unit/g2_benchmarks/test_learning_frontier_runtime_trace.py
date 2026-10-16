from __future__ import annotations

import inspect
import json
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from benchmarks.g2.learning_frontier.dataset import LearningFrontierInputError
from benchmarks.g2.learning_frontier.evidence_producer import (
    _runtime_assertions,
)
from benchmarks.g2.learning_frontier.runtime_trace import (
    AdmissionCaseEvent,
    CommitCaseEvent,
    DbCycleEvent,
    EXPANSION_SAMPLE_WEIGHT_SCALE,
    ExpansionUpdateCaseEvent,
    ExpansionUpdateScenario,
    FinalizedRuntimeTrace,
    FrameCaseEvent,
    FrameTerminalKind,
    LearningCycleEvent,
    MAX_RUNTIME_EVENTS,
    MAX_RUNTIME_IDENTIFIER_LENGTH,
    MAX_RUNTIME_TRACE_BYTES,
    QueueCycleEvent,
    RUNTIME_TRACE_PROFILE,
    ResourceSnapshotEvent,
    RpcCallEvent,
    RootTransactionOutcome,
    RuntimeCasePlan,
    RuntimeCaseScenario,
    RuntimeEventKind,
    RuntimeGroupingFacts,
    RuntimeLearningMode,
    RuntimeTraceArtifact,
    RuntimeTraceBindings,
    RuntimeTraceCollector,
    RuntimeTraceRunProfile,
    RuntimeWorkload,
    ShadowCaseEvent,
    SweepCaseEvent,
    SweepCasOutcome,
    SweepScenario,
    TraceBudget,
    TrainingCaseEvent,
    decode_and_verify_runtime_trace,
    decode_runtime_trace_run_profile,
    runtime_case_id,
    runtime_case_oracle_facts,
    runtime_event_oracle_facts,
    sweep_case_subject_id,
)
from benchmarks.g2.learning_frontier.runtime_trace_wrappers import (
    DbCycleProbe,
    ExpansionUpdateProbe,
    FrontierProbe,
    LearningCycleProbe,
    OperationOutcome,
    OperationProbe,
    RpcCallProbe,
    WeightedUpdateResult,
)


def test_run_profile_freezes_typed_case_census_and_round_trips_canonically() -> None:
    profile = _profile()
    payload = json.loads(profile.payload)

    assert set(payload) == {
        "profile",
        "challenge_id",
        "budget",
        "minimum_cases_per_stratum",
        "cases",
    }
    special = {
        RuntimeEventKind.COMMIT_CASE,
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        RuntimeEventKind.SWEEP_CASE,
        RuntimeEventKind.FRAME_CASE,
        RuntimeEventKind.RESOURCE_SNAPSHOT,
    }
    assert len(payload["cases"]) == (
        2 * len(set(RuntimeEventKind) - special)
        + len(RootTransactionOutcome)
        + 1
        + len(ExpansionUpdateScenario)
        + len(SweepScenario)
        + 1
        + len(FrameTerminalKind)
        + 6
    )
    assert {
        case["scenario"]
        for case in payload["cases"]
        if case["kind"] == RuntimeEventKind.FRAME_CASE.value
    } == {terminal.value for terminal in FrameTerminalKind}
    assert payload["cases"] == sorted(payload["cases"], key=lambda case: case["case_id"])
    assert all(
        case["case_id"]
        == runtime_case_id(
            challenge_id=profile.challenge_id,
            kind=RuntimeEventKind(case["kind"]),
            ordinal=case["ordinal"],
        )
        for case in payload["cases"]
    )
    assert decode_runtime_trace_run_profile(profile.payload) == profile


@pytest.mark.parametrize("character", ("x", "界"))
def test_run_profile_rejects_oversized_derived_case_id_at_construction(
    character: str,
) -> None:
    profile = _profile()

    with pytest.raises(LearningFrontierInputError, match="case_id") as captured:
        replace(profile, challenge_id=character * MAX_RUNTIME_IDENTIFIER_LENGTH)

    assert captured.value.code == "runtime_trace_value_invalid"


@pytest.mark.parametrize("field", ("apex_group", "template_group"))
def test_grouping_rejects_oversized_derived_stratum_at_construction(field: str) -> None:
    group = _group(RuntimeWorkload.EXTRACTION_RPC)

    with pytest.raises(LearningFrontierInputError, match="stratum") as captured:
        replace(group, **{field: "x" * MAX_RUNTIME_IDENTIFIER_LENGTH})

    assert captured.value.code == "runtime_trace_value_invalid"


def test_sweep_subject_identity_rejects_oversized_combined_coordinates() -> None:
    with pytest.raises(LearningFrontierInputError, match="subject_id") as captured:
        sweep_case_subject_id(
            round_id="x" * MAX_RUNTIME_IDENTIFIER_LENGTH,
            candidate_id="candidate",
            transition_chain_id="transition-chain",
            transition_index=0,
        )

    assert captured.value.code == "runtime_trace_value_invalid"


def test_run_profile_rejects_singleton_strata_workload_drift_and_derived_tamper() -> None:
    group = _group(RuntimeWorkload.EXTRACTION_RPC)
    with pytest.raises(LearningFrontierInputError, match="singleton"):
        RuntimeTraceRunProfile(
            challenge_id="challenge",
            budget=TraceBudget(max_events=2, max_bytes=MAX_RUNTIME_TRACE_BYTES),
            minimum_cases_per_stratum=1,
            cases=(
                RuntimeCasePlan(
                    kind=RuntimeEventKind.RPC_CALL,
                    ordinal=0,
                    grouping=group,
                    scenario=RuntimeCaseScenario.MEASUREMENT,
                    mode=RuntimeLearningMode.SHADOW,
                    subject_id="rpc-subject",
                    oracle_facts={},
                ),
            ),
        )
    with pytest.raises(LearningFrontierInputError, match="requires"):
        RuntimeCasePlan(
            kind=RuntimeEventKind.DB_CYCLE,
            ordinal=0,
            grouping=_group(RuntimeWorkload.FRONTIER),
            scenario=RuntimeCaseScenario.MEASUREMENT,
            mode=RuntimeLearningMode.ACTIVE,
            subject_id="db-subject",
            oracle_facts={},
        )
    with pytest.raises(LearningFrontierInputError, match="cannot provide"):
        RuntimeCasePlan(
            kind=RuntimeEventKind.RPC_CALL,
            ordinal=0,
            grouping=group,
            scenario=RuntimeCaseScenario.MEASUREMENT,
            mode=RuntimeLearningMode.ACTIVE,
            subject_id="rpc-subject",
            oracle_facts={},
        )
    duplicate_subject = tuple(
        RuntimeCasePlan(
            kind=RuntimeEventKind.RPC_CALL,
            ordinal=ordinal,
            grouping=group,
            scenario=RuntimeCaseScenario.MEASUREMENT,
            mode=RuntimeLearningMode.SHADOW,
            subject_id="same-rpc-subject",
            oracle_facts={},
        )
        for ordinal in range(2)
    )
    with pytest.raises(LearningFrontierInputError, match="kind/subject"):
        RuntimeTraceRunProfile(
            challenge_id="challenge",
            budget=TraceBudget(2, MAX_RUNTIME_TRACE_BYTES),
            minimum_cases_per_stratum=2,
            cases=duplicate_subject,
        )

    raw = json.loads(_profile().payload)
    raw["cases"][0]["stratum"] = "attacker-selected-singleton"
    tampered = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("ascii")
    with pytest.raises(LearningFrontierInputError, match="not canonical"):
        decode_runtime_trace_run_profile(tampered)


@pytest.mark.parametrize(
    ("kind", "scenarios"),
    [
        (
            RuntimeEventKind.COMMIT_CASE,
            (RootTransactionOutcome.COMMITTED, RootTransactionOutcome.ROLLED_BACK),
        ),
        (
            RuntimeEventKind.SWEEP_CASE,
            (
                SweepScenario.CONTROLLER_OVERSHOOT,
                SweepScenario.FAILURE_INVARIANCE,
            ),
        ),
        (
            RuntimeEventKind.EXPANSION_UPDATE_CASE,
            (
                ExpansionUpdateScenario.EXACT_EXPANSION,
                ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY,
            ),
        ),
        (
            RuntimeEventKind.FRAME_CASE,
            (
                FrameTerminalKind.DIRECT_ONLY_COMPLETED,
                FrameTerminalKind.EXACT_EXPANSION_COMPLETED,
            ),
        ),
    ],
)
def test_run_profile_rejects_incomplete_security_scenario_matrices(
    kind, scenarios
) -> None:
    plans = tuple(
        RuntimeCasePlan(
            kind=kind,
            ordinal=ordinal,
            grouping=_group(_workload(kind)),
            scenario=scenario,
            mode=_mode(kind),
            subject_id=_planned_subject(kind, ordinal, scenario),
            oracle_facts=_planned_oracle(
                kind,
                ordinal,
                scenario,
                mode=_mode(kind),
                subject_id=_planned_subject(kind, ordinal, scenario),
            ),
        )
        for ordinal, scenario in enumerate(scenarios)
    )
    with pytest.raises(LearningFrontierInputError, match="must freeze"):
        RuntimeTraceRunProfile(
            challenge_id="challenge",
            budget=TraceBudget(len(plans), MAX_RUNTIME_TRACE_BYTES),
            minimum_cases_per_stratum=2,
            cases=plans,
        )


def test_collector_canonicalizes_parallel_order_and_strong_decoder_rechecks_it() -> None:
    profile = _profile()
    bindings = _bindings(profile)
    events = _events(profile)
    collector = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    with ThreadPoolExecutor(max_workers=4) as pool:
        tuple(pool.map(collector.append, reversed(events)))

    artifact = collector.finalize()
    payload = json.loads(artifact.payload)
    decoded = decode_and_verify_runtime_trace(
        artifact.payload,
        bindings=bindings,
        run_profile=profile,
    )

    assert artifact.event_count == len(events)
    assert artifact.byte_count == collector.projected_bytes
    assert collector.finalize() is artifact
    assert decoded.artifact == artifact
    assert {event.event_id for event in decoded.events} == {
        event.event_id for event in events
    }
    assert set(payload) == {"profile", "bindings", "events"}
    assert payload["profile"] == RUNTIME_TRACE_PROFILE
    assert payload["bindings"] == bindings.as_dict()
    assert [event["case_id"] for event in payload["events"]] == sorted(
        event.case_id for event in events
    )
    assert all(event["event_id"] == event["case_id"] for event in payload["events"])


def test_structured_oracle_and_observations_are_frozen_before_collection() -> None:
    insertion = [101, 102]
    dispatch = {"selected_ids": [101], "urgent": True}
    oracle = {
        "baseline_insertion": insertion,
        "baseline_inserted_count": 2,
        "baseline_dispatch": dispatch,
        "baseline_dispatched_count": 1,
    }
    profile = RuntimeTraceRunProfile(
        challenge_id="structured-operations",
        budget=TraceBudget(2, MAX_RUNTIME_TRACE_BYTES),
        minimum_cases_per_stratum=2,
        cases=tuple(
            RuntimeCasePlan(
                kind=RuntimeEventKind.SHADOW_CASE,
                ordinal=ordinal,
                grouping=_group(RuntimeWorkload.OPERATION),
                scenario=RuntimeCaseScenario.MEASUREMENT,
                mode=RuntimeLearningMode.SHADOW,
                subject_id=f"operation-{ordinal}",
                oracle_facts=oracle,
            )
            for ordinal in range(2)
        ),
    )
    observed = OperationOutcome(insertion, 2, dispatch, 1)
    insertion.append(999)
    dispatch["selected_ids"].append(999)
    oracle["baseline_inserted_count"] = 3

    events = tuple(
        OperationProbe.shadow_case(
            case=case,
            mode=case.mode,
            subject_id=case.subject_id,
            baseline=observed,
            learned=observed,
        )
        for case in profile.expected_cases
    )
    assert events[0].facts["baseline_insertion"] == [101, 102]
    assert events[0].facts["baseline_dispatch"] == {"selected_ids": [101], "urgent": True}
    assert profile.cases[0].oracle_facts["baseline_inserted_count"] == 2
    with pytest.raises(TypeError):
        profile.cases[0].oracle_facts["baseline_inserted_count"] = 9

    bindings = _bindings(profile)
    collector = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    for event in events:
        collector.append(event)
    artifact = collector.finalize()
    decoded = decode_and_verify_runtime_trace(
        artifact.payload, bindings=bindings, run_profile=profile,
    )
    assert decoded.events == events

    changed = replace(
        events[0], baseline_dispatch={"selected_ids": [101], "urgent": 1},
    )
    rejecting = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    with pytest.raises(LearningFrontierInputError) as mismatch:
        rejecting.append(changed)
    assert mismatch.value.code == "runtime_trace_case_mismatch"


def test_binding_rejects_changed_oracle_despite_unchanged_case_identity() -> None:
    original = _profile()
    changed = replace(
        original,
        cases=tuple(
            replace(plan, oracle_facts={**plan.oracle_facts, "baseline_inserted_count": 9})
            if plan.kind is RuntimeEventKind.SHADOW_CASE
            else plan
            for plan in original.cases
        ),
    )
    assert [case.case_id for case in original.expected_cases] == [
        case.case_id for case in changed.expected_cases
    ]
    with pytest.raises(LearningFrontierInputError) as mismatch:
        RuntimeTraceCollector(bindings=_bindings(original), run_profile=changed)
    assert mismatch.value.code == "runtime_trace_run_profile_mismatch"


def test_case_oracle_has_no_field_for_hidden_gold() -> None:
    plan = _profile().cases[0]
    with pytest.raises(LearningFrontierInputError) as invalid:
        replace(plan, oracle_facts={**plan.oracle_facts, "gold": {"label": 1}})
    assert invalid.value.code == "runtime_trace_oracle_invalid"


def test_failure_urgency_assertion_uses_only_its_frozen_scenario() -> None:
    profile = _profile()
    bindings = _bindings(profile)
    events = tuple(
        replace(event, urgency_with_failure=event.urgency_without_failure - 1)
        if type(event) is SweepCaseEvent
        and event.scenario is SweepScenario.CONTROLLER_OVERSHOOT
        else event
        for event in _events(profile)
    )
    collector = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    for event in events:
        collector.append(event)
    artifact = collector.finalize()
    payload = json.loads(artifact.payload)
    trace = decode_and_verify_runtime_trace(
        artifact.payload,
        bindings=bindings,
        run_profile=profile,
    )
    decoded = trace

    assertion = next(
        item
        for item in _runtime_assertions(trace)
        if item.assertion == "scheduler.failure_urgency_invariant"
    )
    expected = tuple(
        event.case_id
        for event in events
        if type(event) is SweepCaseEvent
        and event.scenario is SweepScenario.FAILURE_INVARIANCE
    )

    assert assertion.case_ids == expected
    assert assertion.passed

    forbidden = {
        "url",
        "text",
        "dom",
        "features",
        "sql",
        "bind_values",
        "metric",
        "assertion",
        "passed",
        "score",
        "label",
        "value",
        "threshold_persisted",
        "fixed_tail_persisted",
        "hard_cap_applied",
        "shared_persisted",
        "online_propensity_claimed",
        "acquired",
        "released",
        "terminal_path",
        "never_attempted_before",
        "attempted_after",
        "bytes",
    }
    assert all(not (set(event["facts"]) & forbidden) for event in payload["events"])
    assert b'"gold":' not in artifact.payload
    assert b"unrevealed-gold-content" not in artifact.payload
    commits = [event for event in decoded.events if type(event) is CommitCaseEvent]
    assert {event.root_outcome for event in commits} == set(RootTransactionOutcome)
    assert all(
        event.applied_updates_after - event.applied_updates_before
        == (
            event.eligible_updates_after - event.eligible_updates_before
            if event.root_outcome is RootTransactionOutcome.COMMITTED
            else 0
        )
        for event in commits
    )
    assert {
        event.terminal_kind
        for event in decoded.events
        if type(event) is FrameCaseEvent
    } == set(FrameTerminalKind)


def test_missing_extra_duplicate_and_late_cases_fail_closed() -> None:
    profile = _profile()
    bindings = _bindings(profile)
    events = _events(profile)

    missing = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    for event in events[:-1]:
        missing.append(event)
    with pytest.raises(LearningFrontierInputError) as incomplete:
        missing.finalize()
    assert incomplete.value.code == "runtime_trace_case_census_incomplete"

    extra = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    rpc_case = profile.case(RuntimeEventKind.RPC_CALL, 0)
    unplanned = _rpc_event(
        case_id="unplanned",
        stratum=rpc_case.stratum,
        mode=rpc_case.mode,
        subject_id=rpc_case.subject_id,
    )
    with pytest.raises(LearningFrontierInputError) as outside:
        extra.append(unplanned)
    assert outside.value.code == "runtime_trace_case_unplanned"
    with pytest.raises(LearningFrontierInputError) as poisoned:
        extra.finalize()
    assert poisoned.value.code == "runtime_trace_case_unplanned"

    duplicate = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    duplicate.append(events[0])
    with pytest.raises(LearningFrontierInputError) as repeated:
        duplicate.append(events[0])
    assert repeated.value.code == "runtime_trace_duplicate_case"

    wrong_subject = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    rpc_event = next(event for event in events if type(event) is RpcCallEvent)
    with pytest.raises(LearningFrontierInputError) as subject_mismatch:
        wrong_subject.append(
            replace(rpc_event, subject_id="different-subject")
        )
    assert subject_mismatch.value.code == "runtime_trace_case_mismatch"

    scenario = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    committed = _scenario_case(
        profile,
        RuntimeEventKind.COMMIT_CASE,
        RootTransactionOutcome.COMMITTED,
    )
    with pytest.raises(LearningFrontierInputError) as mismatch:
        scenario.append(
                CommitCaseEvent(
                    committed.case_id,
                    committed.stratum,
                    committed.mode,
                    committed.subject_id,
                    RootTransactionOutcome.ROLLED_BACK,
                0,
                1,
                0,
                0,
            )
        )
    assert mismatch.value.code == "runtime_trace_case_mismatch"

    complete = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    for event in events:
        complete.append(event)
    complete.finalize()
    with pytest.raises(LearningFrontierInputError) as late:
        complete.append(events[0])
    assert late.value.code == "runtime_trace_finalized"


def test_byte_overflow_is_permanent_and_cannot_be_finalized_as_truncation() -> None:
    reference_profile = _profile()
    reference = RuntimeTraceCollector(
        bindings=_bindings(reference_profile),
        run_profile=reference_profile,
    )
    for event in _events(reference_profile):
        reference.append(event)
    exact_bytes = reference.finalize().byte_count

    tight_profile = _profile(max_bytes=exact_bytes - 64)
    tight = RuntimeTraceCollector(bindings=_bindings(tight_profile), run_profile=tight_profile)
    with pytest.raises(LearningFrontierInputError) as overflow:
        for event in _events(tight_profile):
            tight.append(event)
    assert overflow.value.code == "runtime_trace_budget_exceeded"
    with pytest.raises(LearningFrontierInputError) as poisoned:
        tight.finalize()
    assert poisoned.value.code == "runtime_trace_budget_exceeded"


def test_never_attempted_horizon_requires_consecutive_rounds() -> None:
    original_profile = _profile()
    original_events = list(_events(original_profile))
    horizon_indexes = [
        index
        for index, event in enumerate(original_events)
        if type(event) is SweepCaseEvent
        and event.scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
    ]
    assert len(horizon_indexes) == 2
    original = original_events[horizon_indexes[-1]]
    assert type(original) is SweepCaseEvent
    planned_tamper = replace(original, round_index=100)
    plans = tuple(
        replace(
            plan,
            oracle_facts=runtime_event_oracle_facts(planned_tamper),
        )
        if plan.kind is RuntimeEventKind.SWEEP_CASE
        and plan.ordinal == original_profile.case(
            RuntimeEventKind.SWEEP_CASE,
            original.horizon_index,
        ).ordinal
        else plan
        for plan in original_profile.cases
    )
    profile = RuntimeTraceRunProfile(
        challenge_id=original_profile.challenge_id,
        budget=original_profile.budget,
        minimum_cases_per_stratum=original_profile.minimum_cases_per_stratum,
        cases=plans,
    )
    events = list(_events(profile))
    changed_case = profile.case(
        RuntimeEventKind.SWEEP_CASE,
        original.horizon_index,
    )
    events = [
        replace(event, round_index=100)
        if event.case_id == changed_case.case_id
        else event
        for event in events
    ]

    collector = RuntimeTraceCollector(bindings=_bindings(profile), run_profile=profile)
    for event in events:
        collector.append(event)
    with pytest.raises(LearningFrontierInputError) as discontinuous:
        collector.finalize()
    assert discontinuous.value.code == "runtime_trace_sequence_invalid"


def test_direct_training_profile_requires_matching_committed_root_subjects() -> None:
    profile = _profile()
    plans = tuple(
        plan
        for plan in profile.cases
        if not (
            plan.kind is RuntimeEventKind.COMMIT_CASE
            and plan.scenario is RootTransactionOutcome.COMMITTED
            and plan.ordinal == 1
        )
    )
    with pytest.raises(LearningFrontierInputError, match="committed root subjects"):
        RuntimeTraceRunProfile(
            challenge_id=profile.challenge_id,
            budget=profile.budget,
            minimum_cases_per_stratum=profile.minimum_cases_per_stratum,
            cases=plans,
        )


@pytest.mark.parametrize(
    ("scenario", "changes"),
    [
        (
            ExpansionUpdateScenario.EXACT_EXPANSION,
            {"applied_update_count": 0},
        ),
        (
            ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY,
            {"applied_update_count": 1},
        ),
        (
            ExpansionUpdateScenario.TOP1_WEAK_CORRECTION,
            {"sample_weight_ppm": EXPANSION_SAMPLE_WEIGHT_SCALE},
        ),
    ],
)
def test_expansion_receipts_enforce_update_and_no_update_semantics(
    scenario: ExpansionUpdateScenario,
    changes: dict[str, int],
) -> None:
    case = _scenario_case(
        _profile(),
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        scenario,
    )
    with pytest.raises(LearningFrontierInputError) as invalid:
        replace(_event(case), **changes)
    assert invalid.value.code == "runtime_trace_event_invalid"


def test_expansion_receipt_oracle_binds_bounded_weak_weight() -> None:
    profile = _profile()
    case = _scenario_case(
        profile,
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        ExpansionUpdateScenario.TOP1_WEAK_CORRECTION,
    )
    tampered = replace(_event(case), sample_weight_ppm=300_000)
    collector = RuntimeTraceCollector(bindings=_bindings(profile), run_profile=profile)
    with pytest.raises(LearningFrontierInputError) as mismatch:
        collector.append(tampered)
    assert mismatch.value.code == "runtime_trace_case_mismatch"


def test_stale_retry_chain_must_end_in_its_prefrozen_applied_transition() -> None:
    original_profile = _profile()
    original_events = list(_events(original_profile))
    applied = next(
        event
        for event in original_events
        if type(event) is SweepCaseEvent
        and event.scenario is SweepScenario.ROLLOVER_APPLIED
    )
    different_chain = "different-rollover-chain"
    different_subject = sweep_case_subject_id(
        round_id=applied.round_id,
        candidate_id=applied.candidate_id,
        transition_chain_id=different_chain,
        transition_index=applied.transition_index,
    )
    prototype = replace(
        applied,
        subject_id=different_subject,
        transition_chain_id=different_chain,
    )
    plans = tuple(
        replace(
            plan,
            subject_id=different_subject,
            oracle_facts=runtime_event_oracle_facts(prototype),
        )
        if plan.kind is RuntimeEventKind.SWEEP_CASE
        and plan.ordinal == original_profile.case(
            RuntimeEventKind.SWEEP_CASE,
            applied.round_index,
        ).ordinal
        else plan
        for plan in original_profile.cases
    )
    profile = RuntimeTraceRunProfile(
        challenge_id=original_profile.challenge_id,
        budget=original_profile.budget,
        minimum_cases_per_stratum=original_profile.minimum_cases_per_stratum,
        cases=plans,
    )
    changed_case = profile.case(RuntimeEventKind.SWEEP_CASE, applied.round_index)
    events = [
        replace(
            prototype,
            case_id=changed_case.case_id,
            stratum=changed_case.stratum,
        )
        if event.case_id == applied.case_id
        else event
        for event in original_events
    ]
    collector = RuntimeTraceCollector(bindings=_bindings(profile), run_profile=profile)
    for event in events:
        collector.append(event)
    with pytest.raises(LearningFrontierInputError) as invalid:
        collector.finalize()
    assert invalid.value.code == "runtime_trace_sequence_invalid"


@pytest.mark.parametrize(
    ("scenario", "field", "value"),
    [
        (
            SweepScenario.CONTROLLER_OVERSHOOT,
            "expected_threshold_after",
            400_000,
        ),
        (
            SweepScenario.CONTROLLER_UNDERSHOOT,
            "expected_threshold_after",
            500_000,
        ),
        (
            SweepScenario.CONTROLLER_DEADBAND,
            "expected_threshold_after",
            500_001,
        ),
        (
            SweepScenario.CONTROLLER_NO_OBSERVATIONS,
            "considered_count",
            1,
        ),
        (
            SweepScenario.RECOVERED_RESTART,
            "expected_threshold_after",
            499_999,
        ),
        (
            SweepScenario.ROLLOVER_STALE_RETRY,
            "observed_retry_count",
            0,
        ),
        (
            SweepScenario.ROLLOVER_STALE_RETRY,
            "observed_transition_terminal_count",
            1,
        ),
        (
            SweepScenario.CURSOR_READBACK_MISMATCH,
            "observed_blocked_count",
            0,
        ),
        (
            SweepScenario.CURSOR_READBACK_MISMATCH,
            "observed_publish_suppressed_count",
            0,
        ),
    ],
)
def test_sweep_scenarios_require_non_vacuous_controller_and_cas_facts(
    scenario: SweepScenario,
    field: str,
    value: int,
) -> None:
    case = _scenario_case(_profile(), RuntimeEventKind.SWEEP_CASE, scenario)
    event = _event(case)
    with pytest.raises(LearningFrontierInputError) as invalid:
        replace(event, **{field: value})
    assert invalid.value.code == "runtime_trace_event_invalid"


def test_sweep_oracle_binds_controller_and_cas_inputs() -> None:
    profile = _profile()
    case = _scenario_case(
        profile,
        RuntimeEventKind.SWEEP_CASE,
        SweepScenario.CONTROLLER_OVERSHOOT,
    )
    event = _event(case)
    assert type(event) is SweepCaseEvent
    tampered = replace(event, selected_count=event.selected_count + 1)
    collector = RuntimeTraceCollector(bindings=_bindings(profile), run_profile=profile)

    with pytest.raises(LearningFrontierInputError) as mismatch:
        collector.append(tampered)
    assert mismatch.value.code == "runtime_trace_case_mismatch"


def test_sweep_cursor_comparison_preserves_json_scalar_types() -> None:
    case = _scenario_case(
        _profile(), RuntimeEventKind.SWEEP_CASE, SweepScenario.CONTROLLER_OVERSHOOT,
    )
    with pytest.raises(LearningFrontierInputError, match="cursor transition"):
        replace(
            _event(case),
            expected_cursor_after={"cursor": 1},
            observed_cursor_after={"cursor": True},
        )


@pytest.mark.parametrize(
    ("kind", "build"),
    [
        (
            RuntimeEventKind.COMMIT_CASE,
                lambda case: CommitCaseEvent(
                    case.case_id,
                    case.stratum,
                    case.mode,
                    case.subject_id,
                    RootTransactionOutcome.COMMITTED,
                0,
                1,
                0,
                0,
            ),
        ),
        (
            RuntimeEventKind.FRAME_CASE,
            lambda case: FrameCaseEvent(
                    case.case_id,
                    case.stratum,
                    case.mode,
                    case.subject_id,
                    case.subject_id,
                    FrameTerminalKind.DIRECT_ONLY_COMPLETED,
                0,
                0,
                0,
                0,
                0,
            ),
        ),
        (
            RuntimeEventKind.FRAME_CASE,
            lambda case: FrameCaseEvent(
                case.case_id,
                case.stratum,
                case.mode,
                case.subject_id,
                case.subject_id,
                FrameTerminalKind.DIRECT_ONLY_COMPLETED,
                1,
                1,
                1,
                100,
                100,
            ),
        ),
        (
            RuntimeEventKind.FRAME_CASE,
                lambda case: FrameCaseEvent(
                    case.case_id,
                    case.stratum,
                    case.mode,
                    case.subject_id,
                    case.subject_id,
                    FrameTerminalKind.DIRECT_ONLY_COMPLETED,
                2,
                2,
                2,
                0,
                0,
            ),
        ),
        (
                RuntimeEventKind.RESOURCE_SNAPSHOT,
                lambda case: ResourceSnapshotEvent(
                    case.case_id,
                    case.stratum,
                    case.mode,
                    case.subject_id,
                    0,
                    0,
                    0,
                    0,
                ),
        ),
        (
                RuntimeEventKind.QUEUE_CYCLE,
                lambda case: QueueCycleEvent(
                    case.case_id,
                    case.stratum,
                    case.mode,
                    case.subject_id,
                    1,
                    0,
                    0,
                    0,
                    0,
                ),
        ),
        (
            RuntimeEventKind.SWEEP_CASE,
            lambda case: SweepCaseEvent(
                    case_id=case.case_id,
                    stratum=case.stratum,
                    mode=RuntimeLearningMode.ACTIVE,
                    subject_id=sweep_case_subject_id(
                        round_id="round",
                        candidate_id="candidate",
                        transition_chain_id="chain",
                        transition_index=0,
                    ),
                    round_id="round",
                candidate_id="candidate",
                scenario=SweepScenario.FAILURE_INVARIANCE,
                transition_chain_id="chain",
                transition_index=0,
                transition_length=1,
                expected_transition_terminal_count=1,
                observed_transition_terminal_count=1,
                round_index=1,
                threshold_before=1,
                expected_threshold_after=1,
                observed_threshold_after=1,
                expected_fixed_tail="tail",
                observed_fixed_tail="tail",
                expected_policy="policy",
                observed_policy="policy",
                expected_round_facts="facts",
                observed_round_facts="facts",
                cas_outcome=SweepCasOutcome.APPLIED,
                horizon_index=0,
                horizon_length=1,
                attempt_count_before=0,
                attempt_count_after=0,
                considered_count=1,
                controller_target_count=1,
                selected_count=1,
                network_failures=0,
                process_failures=0,
                urgency_without_failure=50,
                urgency_with_failure=50,
                cursor_before="cursor-before",
                expected_cursor_after="cursor-after",
                observed_cursor_after="cursor-after",
                expected_cursor_advance_count=1,
                observed_cursor_advance_count=1,
                expected_retry_count=0,
                observed_retry_count=0,
                expected_blocked_count=0,
                observed_blocked_count=0,
                expected_publish_suppressed_count=0,
                observed_publish_suppressed_count=0,
            ),
        ),
    ],
)
def test_assertion_cases_require_non_vacuous_preconditions(kind, build) -> None:
    with pytest.raises(LearningFrontierInputError):
        build(_profile().case(kind, 0))


def test_huge_numeric_facts_fail_with_the_typed_input_error() -> None:
    with pytest.raises(LearningFrontierInputError) as timing:
        RpcCallEvent(
            "case",
            "stratum",
            RuntimeLearningMode.SHADOW,
            "subject",
            1,
            10**400,
            1,
            0.1,
            0,
            0,
            0,
        )
    assert timing.value.code == "runtime_trace_value_invalid"

    with pytest.raises(LearningFrontierInputError) as value:
        TrainingCaseEvent(
            "case",
            "stratum",
            RuntimeLearningMode.TRAINING,
            "subject",
            10**400,
            0.0,
            0.0,
            "direct",
            "served",
        )
    assert value.value.code == "runtime_trace_value_invalid"


def test_rpc_and_learning_wrappers_derive_facts_without_retaining_payloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "benchmarks.g2.learning_frontier.runtime_trace_wrappers.time.perf_counter",
        _clock(0.0, 0.25, 1.0, 1.5, 2.0, 2.75, 3.0, 3.2, 4.0, 4.3),
    )
    profile = _profile()
    rpc_case = profile.case(RuntimeEventKind.RPC_CALL, 0)
    rpc = RpcCallProbe(
        case=rpc_case,
        mode=rpc_case.mode,
        subject_id=rpc_case.subject_id,
    )
    extracted = rpc.run_extraction(lambda: ["https://sensitive.example/path"])
    response = rpc.run_rpc(lambda: {"dom": "private content"})
    with pytest.raises(RuntimeError, match="transport secret"):
        rpc.run_rpc(lambda: _fail("transport secret"))
    telemetry = rpc.run_telemetry(
        lambda: (b"private-a", b"private-b", b"private-telemetry-payload")
    )
    rpc_event = rpc.event()

    learning_case = profile.case(RuntimeEventKind.LEARNING_CYCLE, 0)
    learning = LearningCycleProbe(
        case=learning_case,
        mode=learning_case.mode,
        subject_id=learning_case.subject_id,
    )
    assert learning.run_update(lambda: "private model") == "private model"
    assert learning.run_checkpoint(lambda: b"private checkpoint") == b"private checkpoint"
    learning_event = learning.event()

    assert extracted == ["https://sensitive.example/path"]
    assert response == {"dom": "private content"}
    assert len(telemetry) == rpc_event.telemetry_items
    assert sum(map(len, telemetry)) == rpc_event.telemetry_bytes
    assert rpc_event.rpc_calls == 2 and rpc_event.rpc_errors == 1
    assert rpc_event.rpc_seconds == 1.25
    assert learning_event.update_count == 1
    assert learning_event.checkpoint_seconds == pytest.approx(0.3)
    assert "clock" not in inspect.signature(RpcCallProbe).parameters
    assert set(inspect.signature(rpc.run_rpc).parameters) == {"operation"}
    assert not hasattr(rpc, "record_rpc")
    assert not hasattr(learning, "record_updates")
    encoded = json.dumps([rpc_event.as_dict(), learning_event.as_dict()])
    assert "sensitive.example" not in encoded
    assert "private" not in encoded
    assert "transport secret" not in encoded


def test_expansion_probe_derives_closed_receipts_from_one_operation() -> None:
    profile = _profile()
    exact_case = _scenario_case(
        profile,
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        ExpansionUpdateScenario.EXACT_EXPANSION,
    )
    lower_case = _scenario_case(
        profile,
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY,
    )
    weak_case = _scenario_case(
        profile,
        RuntimeEventKind.EXPANSION_UPDATE_CASE,
        ExpansionUpdateScenario.TOP1_WEAK_CORRECTION,
    )
    exact_value, exact = ExpansionUpdateProbe(
        case=exact_case,
        mode=exact_case.mode,
        subject_id=exact_case.subject_id,
    ).run_exact_update(lambda: "private exact update")
    lower_value, lower = ExpansionUpdateProbe(
        case=lower_case,
        mode=lower_case.mode,
        subject_id=lower_case.subject_id,
    ).run_lower_bound_telemetry(lambda: b"private lower-bound telemetry")
    weak_probe = ExpansionUpdateProbe(
        case=weak_case,
        mode=weak_case.mode,
        subject_id=weak_case.subject_id,
    )
    weak_value, weak = weak_probe.run_top1_weak_update(
        lambda: WeightedUpdateResult("private weak update", 250_000)
    )

    assert exact_value == "private exact update"
    assert lower_value == b"private lower-bound telemetry"
    assert weak_value == "private weak update"
    assert (exact.eligible_count, exact.applied_update_count) == (1, 1)
    assert (lower.applied_update_count, lower.telemetry_count) == (0, 1)
    assert weak.sample_weight_ppm == 250_000
    assert set(inspect.signature(weak_probe.run_top1_weak_update).parameters) == {
        "operation"
    }
    assert all(
        "private" not in json.dumps(event.as_dict())
        for event in (exact, lower, weak)
    )


def test_operation_frontier_and_db_probes_accept_only_expected_typed_cases() -> None:
    profile = _profile()
    cursor = "cursor"
    shadow_case = profile.case(RuntimeEventKind.SHADOW_CASE, 0)
    commit_case = _scenario_case(
        profile,
        RuntimeEventKind.COMMIT_CASE,
        RootTransactionOutcome.ROLLED_BACK,
    )
    training_case = profile.case(RuntimeEventKind.TRAINING_CASE, 0)
    admission_case = profile.case(RuntimeEventKind.ADMISSION_CASE, 0)
    resource_case = profile.case(RuntimeEventKind.RESOURCE_SNAPSHOT, 0)
    queue_case = profile.case(RuntimeEventKind.QUEUE_CYCLE, 0)
    sweep_case = _scenario_case(
        profile,
        RuntimeEventKind.SWEEP_CASE,
        SweepScenario.CONTROLLER_OVERSHOOT,
    )
    sweep_transition = _sweep_fixture(
        SweepScenario.CONTROLLER_OVERSHOOT,
        sweep_case.ordinal,
    )
    frame_case = _scenario_case(
        profile,
        RuntimeEventKind.FRAME_CASE,
        FrameTerminalKind.DIRECT_ONLY_COMPLETED,
    )
    events = (
        OperationProbe.shadow_case(
            case=shadow_case,
            mode=shadow_case.mode,
            subject_id=shadow_case.subject_id,
            baseline=OperationOutcome(
                "insertions", 1, "dispatches", 0
            ),
            learned=OperationOutcome(
                "insertions", 1, "dispatches", 0
            ),
        ),
        OperationProbe.commit_case(
            case=commit_case,
            mode=commit_case.mode,
            subject_id=commit_case.subject_id,
            root_outcome=RootTransactionOutcome.ROLLED_BACK,
            eligible_updates_before=0,
            eligible_updates_after=1,
            applied_updates_before=0,
            applied_updates_after=0,
        ),
        OperationProbe.training_case(
            case=training_case,
            mode=RuntimeLearningMode.TRAINING,
            subject_id=training_case.subject_id,
            direct_value=40.0,
            one_hop_value=80.0,
            served_value=40.0,
            direct_decision="direct-decision",
            served_decision="direct-decision",
        ),
        OperationProbe.admission_case(
            case=admission_case,
            mode=admission_case.mode,
            subject_id=admission_case.subject_id,
            fast_override_selection="selection",
            normal_persist_path="persist-path",
            observed_persist_path="persist-path",
            persist_invocation="invocation",
            insert_result="insert-result",
            disabled_decision="baseline-decision",
            baseline_decision="baseline-decision",
        ),
        FrontierProbe.resource_snapshot(
            case=resource_case,
            mode=resource_case.mode,
            subject_id=resource_case.subject_id,
            ticket_live=1,
            frame_live=2,
            normal_backlog_waiting=4,
            normal_backlog_served=1,
        ),
        FrontierProbe.queue_cycle(
            case=queue_case,
            mode=queue_case.mode,
            subject_id=queue_case.subject_id,
            queue_attempts=4,
            queue_full=1,
            queue_dropped=1,
            restart_pending=2,
            restart_lost=0,
        ),
        FrontierProbe.sweep_case(
            case=sweep_case,
            mode=sweep_case.mode,
            round_id=f"round-{sweep_case.ordinal}",
            candidate_id="candidate-controller_overshoot",
            scenario=SweepScenario.CONTROLLER_OVERSHOOT,
            transition_chain_id=sweep_transition[
                "transition_chain_id"
            ],
            transition_index=0,
            transition_length=1,
            expected_transition_terminal_count=1,
            observed_transition_terminal_count=1,
            round_index=4,
            threshold_before=400_000,
            expected_threshold_after=500_000,
            observed_threshold_after=500_000,
            expected_fixed_tail="fixed-tail",
            observed_fixed_tail="fixed-tail",
            expected_policy="policy",
            observed_policy="policy",
            expected_round_facts="round-facts",
            observed_round_facts="round-facts",
            cas_outcome=SweepCasOutcome.APPLIED,
            horizon_index=0,
            horizon_length=1,
            attempt_count_before=0,
            attempt_count_after=1,
            considered_count=4,
            controller_target_count=1,
            selected_count=2,
            network_failures=0,
            process_failures=0,
            urgency_without_failure=800_000,
            urgency_with_failure=800_000,
            cursor_before="cursor-before",
            expected_cursor_after=cursor,
            observed_cursor_after=cursor,
            expected_cursor_advance_count=1,
            observed_cursor_advance_count=1,
            expected_retry_count=0,
            observed_retry_count=0,
            expected_blocked_count=0,
            observed_blocked_count=0,
            expected_publish_suppressed_count=0,
            observed_publish_suppressed_count=0,
        ),
        FrontierProbe.frame_case(
            case=frame_case,
            mode=frame_case.mode,
            frame_token_id=frame_case.subject_id,
            terminal_kind=FrameTerminalKind.DIRECT_ONLY_COMPLETED,
            acquired_count=1,
            terminal_count=1,
            released_count=1,
            live_before=0,
            live_after=0,
        ),
    )
    assert len(events) == 8
    with pytest.raises(LearningFrontierInputError, match="requires"):
        FrontierProbe.frame_case(
            case=profile.case(RuntimeEventKind.QUEUE_CYCLE, 0),
            mode=RuntimeLearningMode.EXPANSION_ACTIVE,
            frame_token_id="frame-token",
            terminal_kind=FrameTerminalKind.DIRECT_ONLY_COMPLETED,
            acquired_count=1,
            terminal_count=1,
            released_count=1,
            live_before=0,
            live_after=0,
        )

    db_case = profile.case(RuntimeEventKind.DB_CYCLE, 0)
    db = DbCycleProbe(
        case=db_case,
        mode=db_case.mode,
        subject_id=db_case.subject_id,
    )
    rows = db.run_query(lambda: (b"a" * 32, b"b" * 32, b"c" * 64))
    assert len(rows) == 3
    with pytest.raises(RuntimeError, match="database secret"):
        db.run_query(lambda: _fail("database secret"))
    db.run_query(lambda: (b"d" * 32, b"e" * 32))
    event = db.event()
    assert (event.queries, event.rows, event.application_bytes) == (3, 5, 192)
    assert "database secret" not in json.dumps(event.as_dict())
    assert set(inspect.signature(db.run_query).parameters) == {"operation"}
    assert not hasattr(db, "record_query")
    with pytest.raises(TypeError):
        db.run_query(sql="select secret")  # type: ignore[call-arg]

    missing_case = profile.case(RuntimeEventKind.DB_CYCLE, 1)
    missing = DbCycleProbe(
        case=missing_case,
        mode=missing_case.mode,
        subject_id=missing_case.subject_id,
    )
    with pytest.raises(LearningFrontierInputError, match="tuple of bytes"):
        missing.run_query(lambda: ("private row",))  # type: ignore[return-value]
    assert missing.event().queries == 1


def test_decoder_rejects_missing_generic_and_noncanonical_runtime_facts() -> None:
    profile = _profile()
    bindings = _bindings(profile)
    collector = RuntimeTraceCollector(bindings=bindings, run_profile=profile)
    for event in _events(profile):
        collector.append(event)
    raw = json.loads(collector.finalize().payload)

    raw["events"].pop()
    missing = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("ascii")
    with pytest.raises(LearningFrontierInputError):
        decode_and_verify_runtime_trace(
            missing, bindings=bindings, run_profile=profile
        )

    raw = json.loads(collector.finalize().payload)
    raw["events"][0]["facts"]["passed"] = True
    generic = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode("ascii")
    with pytest.raises(LearningFrontierInputError):
        decode_and_verify_runtime_trace(
            generic, bindings=bindings, run_profile=profile
        )

    raw = json.loads(collector.finalize().payload)
    commit = next(
        event for event in raw["events"] if event["kind"] == "commit_case"
    )
    commit["facts"]["root_outcome"] = "forged"
    invalid_enum = json.dumps(
        raw, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    with pytest.raises(LearningFrontierInputError) as malformed:
        decode_and_verify_runtime_trace(
            invalid_enum, bindings=bindings, run_profile=profile
        )
    assert malformed.value.code == "runtime_trace_event_invalid"

    duplicate = collector.finalize().payload.replace(
        b'{"bindings":',
        b'{"bindings":{},"bindings":',
        1,
    )
    with pytest.raises(LearningFrontierInputError, match="duplicate JSON key"):
        decode_and_verify_runtime_trace(
            duplicate, bindings=bindings, run_profile=profile
        )

    too_deep = (b"[" * 70) + b"0" + (b"]" * 70)
    with pytest.raises(LearningFrontierInputError, match="nesting-depth"):
        decode_runtime_trace_run_profile(too_deep)

    recursive = (b"[" * 2_000) + b"0" + (b"]" * 2_000)
    with pytest.raises(
        LearningFrontierInputError,
        match="nesting-depth|invalid JSON",
    ):
        decode_runtime_trace_run_profile(recursive)


def test_budget_and_artifact_hard_caps_reject_invalid_values() -> None:
    with pytest.raises(LearningFrontierInputError):
        TraceBudget(MAX_RUNTIME_EVENTS + 1, 1)
    with pytest.raises(LearningFrontierInputError):
        TraceBudget(1, MAX_RUNTIME_TRACE_BYTES + 1)
    with pytest.raises(LearningFrontierInputError):
        RuntimeTraceArtifact(b"{}", MAX_RUNTIME_EVENTS + 1)
    with pytest.raises(TypeError):
        FinalizedRuntimeTrace()  # type: ignore[call-arg]
    with pytest.raises(LearningFrontierInputError):
        RpcCallEvent(
            "case",
            "stratum",
            RuntimeLearningMode.SHADOW,
            "subject",
            1,
            float("nan"),
            True,
            0.1,
            0,
            0,
            0,
        )


def _profile(*, max_bytes: int = MAX_RUNTIME_TRACE_BYTES) -> RuntimeTraceRunProfile:
    plans: list[RuntimeCasePlan] = []

    def add(
        kind: RuntimeEventKind,
        ordinal: int,
        scenario: object,
        *,
        mode: RuntimeLearningMode | None = None,
    ) -> None:
        selected_mode = _mode(kind) if mode is None else mode
        subject = _planned_subject(kind, ordinal, scenario)
        plans.append(
            RuntimeCasePlan(
                kind=kind,
                ordinal=ordinal,
                grouping=_group(_workload(kind)),
                scenario=scenario,  # type: ignore[arg-type]
                mode=selected_mode,
                subject_id=subject,
                oracle_facts=_planned_oracle(
                    kind,
                    ordinal,
                    scenario,
                    mode=selected_mode,
                    subject_id=subject,
                ),
            )
        )

    for kind in RuntimeEventKind:
        if kind is RuntimeEventKind.COMMIT_CASE:
            for ordinal, outcome in enumerate(
                (
                    RootTransactionOutcome.COMMITTED,
                    RootTransactionOutcome.COMMITTED,
                    RootTransactionOutcome.ROLLED_BACK,
                    RootTransactionOutcome.UNKNOWN,
                )
            ):
                add(kind, ordinal, outcome)
        elif kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
            for ordinal, scenario in enumerate(ExpansionUpdateScenario):
                add(kind, ordinal, scenario)
        elif kind is RuntimeEventKind.SWEEP_CASE:
            add(kind, 0, SweepScenario.NEVER_ATTEMPTED_HORIZON)
            add(kind, 1, SweepScenario.NEVER_ATTEMPTED_HORIZON)
            for ordinal, scenario in enumerate(
                (
                    scenario
                    for scenario in SweepScenario
                    if scenario is not SweepScenario.NEVER_ATTEMPTED_HORIZON
                ),
                start=2,
            ):
                add(kind, ordinal, scenario)
        elif kind is RuntimeEventKind.FRAME_CASE:
            for ordinal, terminal in enumerate(FrameTerminalKind):
                add(kind, ordinal, terminal)
        elif kind is RuntimeEventKind.RESOURCE_SNAPSHOT:
            for mode_index, mode in enumerate(
                (
                    RuntimeLearningMode.TRAINING,
                    RuntimeLearningMode.ACTIVE,
                    RuntimeLearningMode.EXPANSION_ACTIVE,
                )
            ):
                for offset in range(2):
                    add(
                        kind,
                        mode_index * 2 + offset,
                        RuntimeCaseScenario.MEASUREMENT,
                        mode=mode,
                    )
        else:
            for ordinal in range(2):
                add(kind, ordinal, RuntimeCaseScenario.MEASUREMENT)
    return RuntimeTraceRunProfile(
        challenge_id="pretrace-challenge-id",
        budget=TraceBudget(max_events=len(plans), max_bytes=max_bytes),
        minimum_cases_per_stratum=2,
        cases=tuple(plans),
    )


def _bindings(profile: RuntimeTraceRunProfile) -> RuntimeTraceBindings:
    return RuntimeTraceBindings(
        challenge_id=profile.challenge_id,
        run_profile=profile,
    )


def _events(profile: RuntimeTraceRunProfile):
    return tuple(_event(case) for case in profile.expected_cases)


def _event(case):
    sweep_scenario = (
        case.scenario
        if case.kind is RuntimeEventKind.SWEEP_CASE
        else SweepScenario.CONTROLLER_DEADBAND
    )
    sweep = _sweep_fixture(sweep_scenario, case.ordinal)
    horizon = sweep_scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
    horizon_index = case.ordinal if horizon else 0
    horizon_length = 2 if horizon else 1
    frame_terminal = (
        case.scenario
        if case.kind is RuntimeEventKind.FRAME_CASE
        else FrameTerminalKind.DIRECT_ONLY_COMPLETED
    )
    frame_owned = frame_terminal not in {
        FrameTerminalKind.NO_ELIGIBLE_CANDIDATE,
        FrameTerminalKind.QUEUE_FULL,
        FrameTerminalKind.DUPLICATE,
        FrameTerminalKind.IN_FLIGHT,
    }
    constructors = {
        RuntimeEventKind.RPC_CALL: lambda: _rpc_event(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
        ),
        RuntimeEventKind.LEARNING_CYCLE: lambda: LearningCycleEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            2,
            0.1,
            1,
            0.2,
        ),
        RuntimeEventKind.RESOURCE_SNAPSHOT: lambda: ResourceSnapshotEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            1,
            1,
            2,
            1,
        ),
        RuntimeEventKind.QUEUE_CYCLE: lambda: QueueCycleEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            4,
            1,
            1,
            2,
            0,
        ),
        RuntimeEventKind.DB_CYCLE: lambda: DbCycleEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            2,
            3,
            40,
        ),
        RuntimeEventKind.SHADOW_CASE: lambda: ShadowCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            "insertions",
            "insertions",
            1,
            1,
            "dispatches",
            "dispatches",
            1,
            1,
        ),
        RuntimeEventKind.COMMIT_CASE: lambda: CommitCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            case.scenario,
            0,
            1,
            0,
            1 if case.scenario is RootTransactionOutcome.COMMITTED else 0,
        ),
        RuntimeEventKind.TRAINING_CASE: lambda: TrainingCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            40.0,
            80.0,
            40.0,
            "direct-decision",
            "direct-decision",
        ),
        RuntimeEventKind.EXPANSION_UPDATE_CASE: lambda: ExpansionUpdateCaseEvent(
            case_id=case.case_id,
            stratum=case.stratum,
            mode=case.mode,
            subject_id=case.subject_id,
            scenario=case.scenario,
            **_expansion_fixture(case.scenario),
        ),
        RuntimeEventKind.ADMISSION_CASE: lambda: AdmissionCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            "selection",
            "persist-path",
            "persist-path",
            "invocation",
            "insert-result",
            "baseline-decision",
            "baseline-decision",
        ),
        RuntimeEventKind.SWEEP_CASE: lambda: SweepCaseEvent(
            case_id=case.case_id,
            stratum=case.stratum,
            mode=case.mode,
            subject_id=case.subject_id,
            round_id=f"round-{case.ordinal}",
            candidate_id=(
                "never-attempted-candidate"
                if horizon
                else f"candidate-{sweep_scenario.value}"
            ),
            scenario=sweep_scenario,
            transition_chain_id=sweep["transition_chain_id"],
            transition_index=sweep["transition_index"],
            transition_length=sweep["transition_length"],
            expected_transition_terminal_count=sweep[
                "transition_terminal_count"
            ],
            observed_transition_terminal_count=sweep[
                "transition_terminal_count"
            ],
            round_index=case.ordinal,
            threshold_before=sweep["threshold_before"],
            expected_threshold_after=sweep["expected_threshold_after"],
            observed_threshold_after=sweep["expected_threshold_after"],
            expected_fixed_tail="fixed-tail",
            observed_fixed_tail="fixed-tail",
            expected_policy="policy",
            observed_policy="policy",
            expected_round_facts="round-facts",
            observed_round_facts="round-facts",
            cas_outcome=sweep["cas_outcome"],
            horizon_index=horizon_index,
            horizon_length=horizon_length,
            attempt_count_before=0,
            attempt_count_after=(1 if horizon and horizon_index == 1 else 0),
            considered_count=sweep["considered_count"],
            controller_target_count=sweep["controller_target_count"],
            selected_count=sweep["selected_count"],
            network_failures=(
                1 if sweep_scenario is SweepScenario.FAILURE_INVARIANCE else 0
            ),
            process_failures=(
                1 if sweep_scenario is SweepScenario.FAILURE_INVARIANCE else 0
            ),
            urgency_without_failure=800_000,
            urgency_with_failure=800_000,
            cursor_before="cursor-before",
            expected_cursor_after="cursor-after",
            observed_cursor_after=(
                "different-cursor"
                if sweep["cursor_mismatch"]
                else "cursor-after"
            ),
            expected_cursor_advance_count=sweep["cursor_advance_count"],
            observed_cursor_advance_count=sweep["cursor_advance_count"],
            expected_retry_count=sweep["retry_count"],
            observed_retry_count=sweep["retry_count"],
            expected_blocked_count=sweep["blocked_count"],
            observed_blocked_count=sweep["blocked_count"],
            expected_publish_suppressed_count=sweep[
                "publish_suppressed_count"
            ],
            observed_publish_suppressed_count=sweep[
                "publish_suppressed_count"
            ],
        ),
        RuntimeEventKind.FRAME_CASE: lambda: FrameCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_id,
            f"frame-token-{case.ordinal}",
            frame_terminal,
            1 if frame_owned else 0,
            1 if frame_owned else 0,
            1 if frame_owned else 0,
            0,
            0,
        ),
    }
    return constructors[case.kind]()


def _rpc_event(
    case_id: str,
    stratum: str,
    mode: RuntimeLearningMode,
    subject_id: str,
) -> RpcCallEvent:
    return RpcCallEvent(
        case_id,
        stratum,
        mode,
        subject_id,
        20,
        0.2,
        2,
        0.1,
        0,
        4,
        80,
    )


def _workload(kind: RuntimeEventKind) -> RuntimeWorkload:
    return {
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
    }[kind]


def _mode(kind: RuntimeEventKind) -> RuntimeLearningMode:
    return {
        RuntimeEventKind.RPC_CALL: RuntimeLearningMode.SHADOW,
        RuntimeEventKind.LEARNING_CYCLE: RuntimeLearningMode.TRAINING,
        RuntimeEventKind.RESOURCE_SNAPSHOT: RuntimeLearningMode.TRAINING,
        RuntimeEventKind.QUEUE_CYCLE: RuntimeLearningMode.ACTIVE,
        RuntimeEventKind.DB_CYCLE: RuntimeLearningMode.ACTIVE,
        RuntimeEventKind.SHADOW_CASE: RuntimeLearningMode.SHADOW,
        RuntimeEventKind.COMMIT_CASE: RuntimeLearningMode.TRAINING,
        RuntimeEventKind.TRAINING_CASE: RuntimeLearningMode.TRAINING,
        RuntimeEventKind.EXPANSION_UPDATE_CASE: RuntimeLearningMode.TRAINING,
        RuntimeEventKind.ADMISSION_CASE: RuntimeLearningMode.ADMISSION,
        RuntimeEventKind.SWEEP_CASE: RuntimeLearningMode.ACTIVE,
        RuntimeEventKind.FRAME_CASE: RuntimeLearningMode.EXPANSION_ACTIVE,
    }[kind]


def _planned_subject(
    kind: RuntimeEventKind,
    ordinal: int,
    scenario: object,
) -> str:
    if kind is RuntimeEventKind.COMMIT_CASE and scenario is RootTransactionOutcome.COMMITTED:
        return f"direct-operation-{ordinal}"
    if kind is RuntimeEventKind.TRAINING_CASE:
        return f"direct-operation-{ordinal}"
    if kind is RuntimeEventKind.SWEEP_CASE:
        assert isinstance(scenario, SweepScenario)
        sweep = _sweep_fixture(scenario, ordinal)
        candidate = (
            "never-attempted-candidate"
            if scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
            else f"candidate-{scenario.value}"
        )
        return sweep_case_subject_id(
            round_id=f"round-{ordinal}",
            candidate_id=candidate,
            transition_chain_id=sweep["transition_chain_id"],
            transition_index=sweep["transition_index"],
        )
    if kind is RuntimeEventKind.FRAME_CASE:
        return f"frame-token-{ordinal}"
    return f"{kind.value}-subject-{ordinal}"


def _sweep_fixture(scenario: SweepScenario, ordinal: int) -> dict[str, object]:
    threshold_before, threshold_after = {
        SweepScenario.CONTROLLER_OVERSHOOT: (400_000, 500_000),
        SweepScenario.CONTROLLER_UNDERSHOOT: (500_000, 400_000),
    }.get(scenario, (500_000, 500_000))
    considered, target, selected = {
        SweepScenario.CONTROLLER_OVERSHOOT: (4, 1, 2),
        SweepScenario.CONTROLLER_UNDERSHOOT: (4, 3, 1),
        SweepScenario.CONTROLLER_DEADBAND: (4, 2, 2),
        SweepScenario.CONTROLLER_NO_OBSERVATIONS: (0, 0, 0),
    }.get(scenario, (4, 2, 2))
    cas_outcome = {
        SweepScenario.ROLLOVER_STALE_RETRY: SweepCasOutcome.STALE_RETRY,
        SweepScenario.ROLLOVER_STALE_TERMINAL: SweepCasOutcome.STALE_RETRY,
        SweepScenario.CURSOR_READBACK_MATCH: SweepCasOutcome.READBACK_MATCH,
        SweepScenario.CURSOR_READBACK_MISMATCH: SweepCasOutcome.READBACK_MISMATCH,
    }.get(scenario, SweepCasOutcome.APPLIED)
    advance, retry, blocked = {
        SweepCasOutcome.APPLIED: (1, 0, 0),
        SweepCasOutcome.STALE_RETRY: (0, 1, 0),
        SweepCasOutcome.READBACK_MATCH: (1, 0, 0),
        SweepCasOutcome.READBACK_MISMATCH: (0, 0, 1),
    }[cas_outcome]
    if scenario in {
        SweepScenario.ROLLOVER_STALE_RETRY,
        SweepScenario.ROLLOVER_APPLIED,
    }:
        transition_chain_id = "rollover-retry-chain"
        transition_index = int(scenario is SweepScenario.ROLLOVER_APPLIED)
        transition_length = 2
    else:
        transition_chain_id = f"transition-{scenario.value}-{ordinal}"
        transition_index = 0
        transition_length = 1
    return {
        "threshold_before": threshold_before,
        "expected_threshold_after": threshold_after,
        "considered_count": considered,
        "controller_target_count": target,
        "selected_count": selected,
        "cas_outcome": cas_outcome,
        "cursor_mismatch": cas_outcome
        in {SweepCasOutcome.STALE_RETRY, SweepCasOutcome.READBACK_MISMATCH},
        "cursor_advance_count": advance,
        "retry_count": retry,
        "blocked_count": blocked,
        "transition_chain_id": transition_chain_id,
        "transition_index": transition_index,
        "transition_length": transition_length,
        "transition_terminal_count": int(
            scenario is not SweepScenario.ROLLOVER_STALE_RETRY
        ),
        "publish_suppressed_count": int(
            scenario is SweepScenario.CURSOR_READBACK_MISMATCH
        ),
    }


def _expansion_fixture(
    scenario: ExpansionUpdateScenario,
) -> dict[str, int]:
    eligible, applied, telemetry, weight = {
        ExpansionUpdateScenario.EXACT_EXPANSION: (
            1,
            1,
            0,
            EXPANSION_SAMPLE_WEIGHT_SCALE,
        ),
        ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY: (0, 0, 1, 0),
        ExpansionUpdateScenario.TOP1_WEAK_CORRECTION: (1, 1, 0, 250_000),
    }[scenario]
    return {
        "eligible_count": eligible,
        "applied_update_count": applied,
        "telemetry_count": telemetry,
        "sample_weight_ppm": weight,
    }


def _planned_oracle(
    kind: RuntimeEventKind,
    ordinal: int,
    scenario: object,
    *,
    mode: RuntimeLearningMode,
    subject_id: str,
) -> Mapping[str, object]:
    expected: dict[str, object]
    if kind is RuntimeEventKind.SHADOW_CASE:
        expected = {
            "baseline_insertion": "insertions",
            "baseline_inserted_count": 1,
            "baseline_dispatch": "dispatches",
            "baseline_dispatched_count": 1,
        }
    elif kind is RuntimeEventKind.COMMIT_CASE:
        assert isinstance(scenario, RootTransactionOutcome)
        expected = {
            "root_outcome": scenario.value,
            "eligible_updates_before": 0,
            "eligible_updates_after": 1,
            "applied_updates_before": 0,
        }
    elif kind is RuntimeEventKind.TRAINING_CASE:
        expected = {
            "direct_value": 40.0,
            "direct_decision": "direct-decision",
        }
    elif kind is RuntimeEventKind.EXPANSION_UPDATE_CASE:
        assert isinstance(scenario, ExpansionUpdateScenario)
        expected = {
            "scenario": scenario.value,
            **_expansion_fixture(scenario),
        }
    elif kind is RuntimeEventKind.ADMISSION_CASE:
        expected = {
            "fast_override_selection": "selection",
            "normal_persist_path": "persist-path",
            "baseline_decision": "baseline-decision",
        }
    elif kind is RuntimeEventKind.SWEEP_CASE:
        assert isinstance(scenario, SweepScenario)
        horizon = scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON
        sweep = _sweep_fixture(scenario, ordinal)
        expected = {
            "round_id": f"round-{ordinal}",
            "candidate_id": (
                "never-attempted-candidate"
                if horizon
                else f"candidate-{scenario.value}"
            ),
            "scenario": scenario.value,
            "transition_chain_id": sweep["transition_chain_id"],
            "transition_index": sweep["transition_index"],
            "transition_length": sweep["transition_length"],
            "expected_transition_terminal_count": sweep[
                "transition_terminal_count"
            ],
            "round_index": ordinal,
            "threshold_before": sweep["threshold_before"],
            "expected_threshold_after": sweep["expected_threshold_after"],
            "expected_fixed_tail": "fixed-tail",
            "expected_policy": "policy",
            "expected_round_facts": "round-facts",
            "horizon_index": ordinal if horizon else 0,
            "horizon_length": 2 if horizon else 1,
            "considered_count": sweep["considered_count"],
            "controller_target_count": sweep["controller_target_count"],
            "selected_count": sweep["selected_count"],
            "cas_outcome": sweep["cas_outcome"].value,
            "cursor_before": "cursor-before",
            "expected_cursor_after": "cursor-after",
            "expected_cursor_advance_count": sweep["cursor_advance_count"],
            "expected_retry_count": sweep["retry_count"],
            "expected_blocked_count": sweep["blocked_count"],
            "expected_publish_suppressed_count": sweep[
                "publish_suppressed_count"
            ],
        }
    elif kind is RuntimeEventKind.FRAME_CASE:
        assert isinstance(scenario, FrameTerminalKind)
        expected = {
            "frame_token_id": subject_id,
            "terminal_kind": scenario.value,
        }
    else:
        expected = {}
    return runtime_case_oracle_facts(
        kind=kind,
        mode=mode,
        subject_id=subject_id,
        expected_facts=expected,
    )


def _scenario_case(profile, kind, scenario):
    return next(
        case
        for case in profile.expected_cases
        if case.kind is kind and case.scenario is scenario
    )


def _group(workload: RuntimeWorkload) -> RuntimeGroupingFacts:
    return RuntimeGroupingFacts(workload, "apex", "template")


def _clock(*values: float):
    iterator: Iterator[float] = iter(values)
    return lambda: next(iterator)


def _fail(message: str) -> None:
    raise RuntimeError(message)
