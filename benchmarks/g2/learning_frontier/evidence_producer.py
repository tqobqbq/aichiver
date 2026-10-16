"""Deterministic projection from sealed artifacts to internal gate evidence.

This module has no JSON evidence input. It rebuilds observations directly from
the durable prediction/gold join and a census-verified runtime trace. Missing
primitive facts stay missing so the rollout evaluator can fail closed.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .dataset import (
    STRATIFICATION_GROUPING_FIELDS,
    LearningFrontierInputError,
)
from .runtime_trace import (
    AdmissionCaseEvent,
    CommitCaseEvent,
    DbCycleEvent,
    EXPANSION_SAMPLE_WEIGHT_SCALE,
    ExpansionUpdateCaseEvent,
    ExpansionUpdateScenario,
    FinalizedRuntimeTrace,
    FrameCaseEvent,
    LearningCycleEvent,
    QueueCycleEvent,
    ResourceSnapshotEvent,
    RootTransactionOutcome,
    RpcCallEvent,
    RuntimeLearningMode,
    RuntimeTraceBindings,
    runtime_facts_equal,
    ShadowCaseEvent,
    SweepCaseEvent,
    SweepCasOutcome,
    SweepScenario,
    TrainingCaseEvent,
    decode_and_verify_runtime_trace,
    decode_runtime_trace_run_profile,
)
from .rollout_conformance import no_online_propensity_cases
from .sealed import SealedEvaluationInput, SealedRunOutput

if TYPE_CHECKING:
    from .experiment import ExperimentConfig


SEALED_GOLD_REPLAY = "sealed_gold_replay"
ANNOTATION_AUDIT = "annotation_audit"
TRAINING_MANIFEST = "training_manifest"
ATTESTED_RUNTIME = "attested_runtime"
CONFORMANCE_PROOF = "conformance_proof"


@dataclass(frozen=True, slots=True)
class EvidenceDatum:
    case_id: str
    stratum: str
    value: object


@dataclass(frozen=True, slots=True)
class MetricEvidence:
    metric: str
    slice_name: str
    provenance: str
    data: tuple[EvidenceDatum, ...]


@dataclass(frozen=True, slots=True)
class AssertionEvidence:
    assertion: str
    provenance: str
    case_ids: tuple[str, ...]
    passed: bool

    @property
    def sample_size(self) -> int:
        return len(self.case_ids)


@dataclass(frozen=True, slots=True)
class EvidenceBundle:
    metrics: tuple[MetricEvidence, ...]
    assertions: tuple[AssertionEvidence, ...]
    page_slices: frozenset[tuple[str, str]]


def produce_rollout_evidence(
    *,
    sealed_evaluation: SealedEvaluationInput,
    experiment_config: ExperimentConfig,
) -> EvidenceBundle:
    """Rebuild all currently representable observations from sealed bytes."""

    rows = _join_sealed(sealed_evaluation, experiment_config)
    trace = _decode_bound_trace(sealed_evaluation.run_output)
    offline, page_slices = _offline_metrics(rows)
    runtime = _runtime_metrics(trace)
    assertions = (
        _offline_assertions(rows)
        + _runtime_assertions(trace)
        + _conformance_assertions(sealed_evaluation.source_snapshot)
    )
    metrics = tuple(
        sorted(offline + runtime, key=lambda item: (item.metric, item.slice_name))
    )
    return EvidenceBundle(
        metrics=metrics,
        assertions=tuple(sorted(assertions, key=lambda item: item.assertion)),
        page_slices=frozenset(page_slices),
    )


def _conformance_assertions(
    source_snapshot: dict[str, object],
) -> tuple[AssertionEvidence, ...]:
    cases = no_online_propensity_cases(expected_source_snapshot=source_snapshot)
    return (
        AssertionEvidence(
            "admission.no_online_propensity_claim",
            CONFORMANCE_PROOF,
            tuple(case.case_id for case in cases),
            len(cases) >= 2 and all(case.passed for case in cases),
        ),
    )


def _join_sealed(
    evaluation: SealedEvaluationInput,
    config: ExperimentConfig,
) -> tuple[dict[str, object], ...]:
    from .experiment import join_sealed_learning_frontier_records

    try:
        return join_sealed_learning_frontier_records(
            sealed_input=evaluation.sealed_input,
            sealed_gold=evaluation.gold,
            durable_output=evaluation.run_output.payload,
            config=config,
        )
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        _error("sealed_join_invalid", f"cannot derive offline evidence: {exc}")


def _decode_bound_trace(output: SealedRunOutput) -> FinalizedRuntimeTrace:
    profile = decode_runtime_trace_run_profile(output.run_profile)
    challenge = output.challenge
    if profile.challenge_id != challenge.challenge_id or not runtime_facts_equal(
        profile.as_dict(), challenge.manifest.run_profile
    ):
        _error(
            "runtime_trace_run_profile_mismatch", "run profile differs from challenge"
        )
    bindings = RuntimeTraceBindings(
        challenge_id=challenge.challenge_id, run_profile=profile
    )
    return decode_and_verify_runtime_trace(
        output.runtime_trace,
        bindings=bindings,
        run_profile=profile,
    )


def _offline_metrics(
    rows: tuple[dict[str, object], ...],
) -> tuple[tuple[MetricEvidence, ...], set[tuple[str, str]]]:
    result: list[MetricEvidence] = []
    pages = [row for row in rows if row["kind"] == "page"]
    memberships: dict[str, list[dict[str, object]]] = {"overall": pages}
    slices: set[tuple[str, str]] = {("overall", "overall")}
    for row in pages:
        group = _group(row)
        language = f"language:{_text(group.get('language'), 'page language')}"
        page_length = _text(group.get("page_length"), "page length")
        if page_length not in {"short", "medium", "long"}:
            _error("sealed_join_invalid", "page_length is outside the canonical enum")
        slices.add(("language", language))
        memberships.setdefault(language, []).append(row)
        if page_length == "short":
            slices.add(("short", "short"))
            memberships.setdefault("short", []).append(row)
        noisy = row.get("noisy")
        if noisy is not None and type(noisy) is not bool:
            _error("sealed_join_invalid", "page noisy must be boolean")
        if noisy is True:
            slices.add(("noisy", "noisy"))
            memberships.setdefault("noisy", []).append(row)
    for slice_name, members in memberships.items():
        ordinal = tuple(_page_ordinal_datum(row) for row in members)
        value = tuple(_page_value_datum(row) for row in members)
        strong = tuple(_page_strong_datum(row) for row in members)
        _add(result, "page.ordinal_confusion", slice_name, SEALED_GOLD_REPLAY, ordinal)
        _add(result, "page.mae", slice_name, SEALED_GOLD_REPLAY, value)
        _add(result, "page.strong_auprc", slice_name, SEALED_GOLD_REPLAY, strong)
        _add(result, "page.brier", slice_name, SEALED_GOLD_REPLAY, strong)
        _add(result, "page.ece", slice_name, SEALED_GOLD_REPLAY, strong)
        agreement = tuple(
            EvidenceDatum(
                _case_id("page-agreement", row),
                _stratum(row),
                float(row["human_label"] == row["llm_label"]),
            )
            for row in members
            if row.get("human_label") is not None and row.get("llm_label") is not None
        )
        _add(
            result, "page.human_llm_agreement", slice_name, ANNOTATION_AUDIT, agreement
        )

    directs = [row for row in rows if row["kind"] == "html_link_direct"]
    rankings: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in directs:
        rankings[_text(row.get("ranking_id"), "ranking_id")].append(row)
    ranking_data: list[EvidenceDatum] = []
    budget_data: list[EvidenceDatum] = []
    calibration: list[EvidenceDatum] = []
    for ranking_id, members in sorted(rankings.items()):
        ranking_strata = {_stratum(row) for row in members}
        if len(ranking_strata) != 1:
            _error(
                "sealed_join_invalid",
                f"ranking {ranking_id!r} spans multiple bootstrap strata",
            )
        rank_values = {row.get("rank_k") for row in members}
        if len(rank_values) != 1 or type(next(iter(rank_values))) is not int:
            _error("sealed_join_invalid", "ranking group has inconsistent rank_k")
        if all(type(row.get("high_value")) is bool for row in members):
            values = tuple(
                (
                    _text(row.get("record_id"), "direct record_id"),
                    _number(row.get("prediction"), "direct prediction"),
                    bool(row["high_value"]),
                    _number(row.get("gold_direct_value"), "direct gold value"),
                )
                for row in members
            )
            ranking_data.append(
                EvidenceDatum(
                    f"direct-ranking:{ranking_id}",
                    next(iter(ranking_strata)),
                    (values, next(iter(rank_values))),
                )
            )
            # The gold-blind policy replays the predicted top-K. Gold-side
            # historical fetch flags cannot choose a favorable evaluation set.
            budget_data.append(ranking_data[-1])
            calibration.extend(
                EvidenceDatum(
                    _case_id("direct-calibration", row),
                    _stratum(row),
                    (
                        _number(row.get("prediction"), "direct prediction"),
                        float(row["high_value"]),
                        _text(row.get("record_id"), "direct record_id"),
                    ),
                )
                for row in members
            )
    _add(
        result, "direct.recall_at_k", "overall", SEALED_GOLD_REPLAY, tuple(ranking_data)
    )
    _add(result, "direct.ndcg_at_k", "overall", SEALED_GOLD_REPLAY, tuple(ranking_data))
    _add(
        result,
        "direct.high_value_pages_per_fetch_budget",
        "overall",
        SEALED_GOLD_REPLAY,
        tuple(budget_data),
    )
    _add(
        result,
        "direct.calibration_error",
        "overall",
        SEALED_GOLD_REPLAY,
        tuple(calibration),
    )

    one_hop = [row for row in rows if row["kind"] == "one_hop"]
    opportunities = [
        row for row in one_hop if row.get("sample_type") != "weak_evaluation"
    ]
    exact = [row for row in one_hop if row.get("sample_type") == "exact"]
    weak_corrections = [
        row
        for row in one_hop
        if row.get("sample_type") == "weak_correction"
        and row.get("weak_eligible") is True
    ]
    weak = [row for row in one_hop if row.get("sample_type") == "weak_evaluation"]
    exact_flags = _row_values(
        opportunities,
        lambda row: float(row.get("sample_type") == "exact"),
        prefix="expansion-exact-census",
    )
    lower_flags = _row_values(
        opportunities,
        lambda row: float(row.get("sample_type") == "lower_bound"),
        prefix="expansion-lower-census",
    )
    _add(
        result,
        "expansion.exact_sample_count",
        "overall",
        TRAINING_MANIFEST,
        exact_flags,
    )
    _add(result, "expansion.exact_coverage", "overall", TRAINING_MANIFEST, exact_flags)
    _add(
        result,
        "expansion.lower_bound_telemetry_count",
        "overall",
        TRAINING_MANIFEST,
        lower_flags,
    )
    _add(
        result,
        "expansion.lower_bound_telemetry_coverage",
        "overall",
        TRAINING_MANIFEST,
        lower_flags,
    )
    weak_count = _row_values(
        weak_corrections,
        lambda _row: 1.0,
        prefix="expansion-weak-count",
    )
    weak_weight = _row_values(
        weak_corrections,
        lambda row: _number(row.get("sample_weight"), "weak sample weight"),
        prefix="expansion-weak-weight",
    )
    _add(
        result,
        "expansion.weak_top1_correction_count",
        "overall",
        TRAINING_MANIFEST,
        weak_count,
    )
    _add(
        result,
        "expansion.weak_top1_correction_weight",
        "overall",
        TRAINING_MANIFEST,
        weak_weight,
    )
    exact_error = tuple(
        EvidenceDatum(
            _case_id("expansion-gold", row),
            _stratum(row),
            (
                _number(row.get("prediction"), "expansion prediction"),
                _number(row.get("gold_value"), "expansion gold"),
            ),
        )
        for row in exact
        if row.get("gold_value") is not None
    )
    _add(result, "expansion.gold_error", "overall", SEALED_GOLD_REPLAY, exact_error)
    weak_values = tuple(
        EvidenceDatum(
            _case_id("expansion-weak", row),
            _stratum(row),
            (
                _number(row.get("shadow_prediction"), "shadow prediction"),
                _number(row.get("weak_prediction"), "weak prediction"),
                _number(row.get("gold_value"), "expansion gold"),
            ),
        )
        for row in weak
    )
    _add(
        result,
        "expansion.weak_top1_error_delta",
        "overall",
        SEALED_GOLD_REPLAY,
        weak_values,
    )
    decision_rows = [
        row
        for row in opportunities
        if type(row.get("shadow_decision")) is bool
        and type(row.get("active_decision")) is bool
    ]
    active = tuple(
        EvidenceDatum(
            _case_id("expansion-active", row),
            _stratum(row),
            (float(bool(row["shadow_decision"])), float(bool(row["active_decision"]))),
        )
        for row in decision_rows
    )
    _add(
        result,
        "expansion.shadow_active_difference",
        "overall",
        SEALED_GOLD_REPLAY,
        active,
    )
    for intent, metric in (
        ("search", "expansion.search_recall"),
        ("navigation", "expansion.navigation_recall"),
    ):
        positives = [
            row
            for row in exact
            if row.get("intent") == intent and row.get("gold_positive") is True
        ]
        _add(
            result,
            metric,
            "overall",
            SEALED_GOLD_REPLAY,
            _row_values(
                positives,
                lambda row: float(bool(row["active_decision"])),
                prefix=f"expansion-{intent}-recall",
            ),
        )
    _add(
        result,
        "expansion.false_positive_amplification",
        "overall",
        SEALED_GOLD_REPLAY,
        _row_values(
            [row for row in exact if row.get("gold_positive") is False],
            lambda row: float(bool(row["false_positive"])),
            prefix="expansion-false-positive",
        ),
    )

    admissions = [row for row in rows if row["kind"] == "admission"]
    high = [row for row in admissions if row.get("high_value") is True]
    _add(
        result,
        "admission.sealed_high_value_recall",
        "overall",
        SEALED_GOLD_REPLAY,
        _row_values(high, lambda row: float(bool(row["final_admitted"]))),
    )
    _add(
        result,
        "admission.admitted_count",
        "overall",
        SEALED_GOLD_REPLAY,
        _row_values(admissions, lambda row: float(bool(row["final_admitted"]))),
    )
    admitted = [row for row in admissions if row.get("final_admitted") is True]
    _add(
        result,
        "admission.fast_override_contribution",
        "overall",
        SEALED_GOLD_REPLAY,
        _row_values(admitted, lambda row: float(bool(row["fast_override"]))),
    )
    if admissions and all(row.get("cost_units") is not None for row in admissions):
        _add(
            result,
            "admission.cost",
            "overall",
            SEALED_GOLD_REPLAY,
            _row_values(
                admissions,
                lambda row: _nonnegative_number(
                    row["cost_units"], "admission cost_units"
                ),
                prefix="admission-cost",
            ),
        )
    disabled = [
        row for row in admissions if row.get("disabled_baseline_admitted") is not None
    ]
    _add(
        result,
        "admission.disable_baseline_delta",
        "overall",
        SEALED_GOLD_REPLAY,
        _row_values(
            disabled,
            lambda row: float(
                bool(row["final_admitted"]) != bool(row["disabled_baseline_admitted"])
            ),
            prefix="admission-disabled-delta",
        ),
    )

    urgency = [
        row
        for row in rows
        if row["kind"] == "urgency" and row.get("sample_type") == "candidate"
    ]
    revisit = tuple(
        EvidenceDatum(
            _case_id("scheduler-revisit", row),
            _stratum(row),
            _bounded_relative_difference(
                row.get("age_seconds"),
                row.get("reference_revisit_interval_seconds"),
                label="scheduler revisit interval",
            ),
        )
        for row in urgency
        if row.get("selected") is True
        and row.get("never_attempted") is False
        and row.get("reference_revisit_interval_seconds") is not None
    )
    _add(
        result,
        "scheduler.revisit_distribution_divergence",
        "overall",
        SEALED_GOLD_REPLAY,
        revisit,
    )
    return tuple(result), slices


def _runtime_metrics(trace: FinalizedRuntimeTrace) -> tuple[MetricEvidence, ...]:
    result: list[MetricEvidence] = []
    by_type: dict[type[object], list[object]] = defaultdict(list)
    for event in trace.events:
        by_type[type(event)].append(event)

    def data(
        event_type: type[object],
        project: object,
        *,
        mode: RuntimeLearningMode | None = None,
    ) -> tuple[EvidenceDatum, ...]:
        return tuple(
            EvidenceDatum(event.case_id, event.stratum, project(event))  # type: ignore[operator,union-attr]
            for event in by_type[event_type]
            if mode is None or event.mode is mode  # type: ignore[union-attr]
        )

    _runtime_add(
        result,
        "system.extraction_throughput",
        data(
            RpcCallEvent,
            lambda event: (event.extracted_candidates, event.extraction_seconds),
        ),
    )
    _runtime_add(
        result,
        "system.rpc_latency",
        data(RpcCallEvent, lambda event: (event.rpc_seconds, event.rpc_calls)),
    )
    _runtime_add(
        result,
        "system.rpc_throughput",
        data(RpcCallEvent, lambda event: (event.rpc_calls, event.rpc_seconds)),
    )
    _runtime_add(
        result,
        "system.rpc_error_rate",
        data(RpcCallEvent, lambda event: (event.rpc_errors, event.rpc_calls)),
    )
    _runtime_add(
        result,
        "system.telemetry_count",
        data(RpcCallEvent, lambda event: float(event.telemetry_items)),
    )
    _runtime_add(
        result,
        "system.telemetry_bytes",
        data(RpcCallEvent, lambda event: float(event.telemetry_bytes)),
    )
    _runtime_add(
        result,
        "system.model_update_latency",
        data(
            LearningCycleEvent, lambda event: (event.update_seconds, event.update_count)
        ),
    )
    _runtime_add(
        result,
        "system.checkpoint_latency",
        data(
            LearningCycleEvent,
            lambda event: (event.checkpoint_seconds, event.checkpoint_count),
        ),
    )
    _runtime_add(
        result,
        "system.ticket_live_count",
        data(
            ResourceSnapshotEvent,
            lambda event: float(event.ticket_live),
            mode=RuntimeLearningMode.TRAINING,
        ),
    )
    _runtime_add(
        result,
        "system.frame_live_count",
        data(
            ResourceSnapshotEvent,
            lambda event: float(event.frame_live),
            mode=RuntimeLearningMode.EXPANSION_ACTIVE,
        ),
    )
    _runtime_add(
        result,
        "system.normal_backlog_fairness",
        data(
            ResourceSnapshotEvent,
            lambda event: (
                event.normal_backlog_served,
                event.normal_backlog_waiting,
            ),
            mode=RuntimeLearningMode.ACTIVE,
        ),
    )
    _runtime_add(
        result,
        "system.queue_full_rate",
        data(QueueCycleEvent, lambda event: (event.queue_full, event.queue_attempts)),
    )
    _runtime_add(
        result,
        "system.queue_drop_rate",
        data(
            QueueCycleEvent, lambda event: (event.queue_dropped, event.queue_attempts)
        ),
    )
    _runtime_add(
        result,
        "system.restart_loss_rate",
        data(
            QueueCycleEvent, lambda event: (event.restart_lost, event.restart_pending)
        ),
    )
    _runtime_add(
        result,
        "system.db_query_cost",
        data(DbCycleEvent, lambda event: float(event.queries)),
    )
    _runtime_add(
        result,
        "system.db_row_cost",
        data(DbCycleEvent, lambda event: float(event.rows)),
    )
    # This is the application-visible typed result projection, never wire bytes.
    _runtime_add(
        result,
        "system.db_byte_cost",
        data(DbCycleEvent, lambda event: float(event.application_bytes)),
    )

    sweeps = tuple(event for event in trace.events if type(event) is SweepCaseEvent)
    threshold = tuple(
        event
        for event in sweeps
        if event.scenario
        in {
            SweepScenario.CONTROLLER_OVERSHOOT,
            SweepScenario.CONTROLLER_UNDERSHOOT,
            SweepScenario.CONTROLLER_DEADBAND,
            SweepScenario.CONTROLLER_NO_OBSERVATIONS,
            SweepScenario.RECOVERED_RESTART,
        }
    )
    selected = tuple(event for event in threshold if event.considered_count > 0)
    failure = tuple(
        event for event in sweeps if event.scenario is SweepScenario.FAILURE_INVARIANCE
    )
    restart = tuple(
        event for event in sweeps if event.scenario is SweepScenario.RECOVERED_RESTART
    )
    rollover = tuple(
        event
        for event in sweeps
        if event.scenario
        in {
            SweepScenario.ROLLOVER_APPLIED,
            SweepScenario.ROLLOVER_STALE_RETRY,
            SweepScenario.ROLLOVER_STALE_TERMINAL,
            SweepScenario.CURSOR_READBACK_MATCH,
            SweepScenario.CURSOR_READBACK_MISMATCH,
        }
    )
    threshold_rounds = _sweep_rounds(threshold)
    selected_rounds = _sweep_rounds(selected)
    timelines = _sweep_timelines(sweeps)
    _runtime_add(
        result,
        "scheduler.selected_ratio",
        tuple(
            EvidenceDatum(
                f"sweep-round:{event.round_id}",
                event.stratum,
                (event.selected_count, event.considered_count),
            )
            for event in selected_rounds
        ),
    )
    _runtime_add(
        result,
        "scheduler.selected_count",
        tuple(
            EvidenceDatum(
                f"sweep-round-count:{event.round_id}",
                event.stratum,
                float(event.selected_count),
            )
            for event in selected_rounds
        ),
    )
    _runtime_add(
        result,
        "scheduler.threshold_trace_direction_error_rate",
        tuple(
            EvidenceDatum(
                f"sweep-threshold:{event.round_id}",
                event.stratum,
                float(event.expected_threshold_after != event.observed_threshold_after),
            )
            for event in threshold_rounds
        ),
    )
    _runtime_add(
        result,
        "scheduler.never_attempted_first_fetch_rate",
        tuple(
            EvidenceDatum(
                f"sweep-first-fetch:{candidate}",
                members[0].stratum,
                float(members[-1].attempt_count_after > 0),
            )
            for candidate, members in timelines
        ),
    )
    _runtime_add(
        result,
        "scheduler.failure_urgency_delta",
        tuple(
            EvidenceDatum(
                event.case_id,
                event.stratum,
                float(abs(event.urgency_with_failure - event.urgency_without_failure)),
            )
            for event in failure
        ),
    )
    _runtime_add(
        result,
        "scheduler.restart_inconsistency",
        tuple(
            EvidenceDatum(
                event.case_id,
                event.stratum,
                float(not _sweep_scenario_consistent(event)),
            )
            for event in restart
        ),
    )
    _runtime_add(
        result,
        "scheduler.rollover_inconsistency",
        tuple(
            EvidenceDatum(
                event.case_id,
                event.stratum,
                float(not _sweep_scenario_consistent(event)),
            )
            for event in rollover
        ),
    )
    return tuple(result)


def _sweep_rounds(events: tuple[SweepCaseEvent, ...]) -> tuple[SweepCaseEvent, ...]:
    grouped: dict[str, list[SweepCaseEvent]] = defaultdict(list)
    for event in events:
        grouped[event.round_id].append(event)
    result: list[SweepCaseEvent] = []
    for round_id, members in sorted(grouped.items()):
        shared = [
            (
                item.round_index,
                item.threshold_before,
                item.expected_threshold_after,
                item.observed_threshold_after,
                item.considered_count,
                item.selected_count,
                item.controller_target_count,
                item.scenario,
                item.transition_chain_id,
                item.transition_index,
                item.transition_length,
                item.expected_transition_terminal_count,
                item.observed_transition_terminal_count,
                item.expected_fixed_tail,
                item.observed_fixed_tail,
                item.expected_policy,
                item.observed_policy,
                item.expected_round_facts,
                item.observed_round_facts,
                item.cas_outcome,
                item.cursor_before,
                item.expected_cursor_after,
                item.observed_cursor_after,
                item.expected_cursor_advance_count,
                item.observed_cursor_advance_count,
                item.expected_retry_count,
                item.observed_retry_count,
                item.expected_blocked_count,
                item.observed_blocked_count,
                item.expected_publish_suppressed_count,
                item.observed_publish_suppressed_count,
            )
            for item in members
        ]
        if (
            any(not runtime_facts_equal(shared[0], item) for item in shared[1:])
            or len({item.stratum for item in members}) != 1
        ):
            _error(
                "runtime_trace_sequence_invalid",
                f"round {round_id} has inconsistent aggregate facts",
            )
        result.append(min(members, key=lambda item: item.case_id))
    return tuple(result)


def _sweep_timelines(
    events: tuple[SweepCaseEvent, ...],
) -> tuple[tuple[str, tuple[SweepCaseEvent, ...]], ...]:
    grouped: dict[str, list[SweepCaseEvent]] = defaultdict(list)
    for event in events:
        if event.scenario is SweepScenario.NEVER_ATTEMPTED_HORIZON:
            grouped[event.candidate_id].append(event)
    return tuple(
        (candidate, tuple(sorted(members, key=lambda item: item.horizon_index)))
        for candidate, members in sorted(grouped.items())
    )


def _sweep_scenario_consistent(event: SweepCaseEvent) -> bool:
    shared = (
        event.expected_threshold_after != event.observed_threshold_after
        or not runtime_facts_equal(event.expected_fixed_tail, event.observed_fixed_tail)
        or not runtime_facts_equal(event.expected_policy, event.observed_policy)
        or not runtime_facts_equal(
            event.expected_round_facts, event.observed_round_facts
        )
        or event.expected_cursor_advance_count != event.observed_cursor_advance_count
        or event.expected_retry_count != event.observed_retry_count
        or event.expected_blocked_count != event.observed_blocked_count
        or event.expected_transition_terminal_count
        != event.observed_transition_terminal_count
        or event.expected_publish_suppressed_count
        != event.observed_publish_suppressed_count
    )
    cursor_match_expected = event.cas_outcome in {
        SweepCasOutcome.APPLIED,
        SweepCasOutcome.READBACK_MATCH,
    }
    cursor_matches = runtime_facts_equal(
        event.expected_cursor_after, event.observed_cursor_after
    )
    return not shared and cursor_matches is cursor_match_expected


def _offline_assertions(
    rows: tuple[dict[str, object], ...],
) -> tuple[AssertionEvidence, ...]:
    weak = [
        row
        for row in rows
        if row["kind"] == "one_hop" and row.get("sample_type") == "weak_evaluation"
    ]
    result: list[AssertionEvidence] = []
    if weak:
        cases = tuple(_case_id("weak-assertion", row) for row in weak)
        independent = all(row.get("gold_source") == "independent_exact" for row in weak)
        delta = sum(
            abs(
                _number(row["weak_prediction"], "weak prediction")
                - _number(row["gold_value"], "gold")
            )
            - abs(
                _number(row["shadow_prediction"], "shadow prediction")
                - _number(row["gold_value"], "gold")
            )
            for row in weak
        ) / len(weak)
        result.extend(
            (
                AssertionEvidence(
                    "expansion.independent_gold", SEALED_GOLD_REPLAY, cases, independent
                ),
                AssertionEvidence(
                    "expansion.weak_top1_not_degraded",
                    SEALED_GOLD_REPLAY,
                    cases,
                    delta <= 0.0,
                ),
            )
        )
    return tuple(result)


def _runtime_assertions(trace: FinalizedRuntimeTrace) -> tuple[AssertionEvidence, ...]:
    shadow = [event for event in trace.events if type(event) is ShadowCaseEvent]
    commit = [event for event in trace.events if type(event) is CommitCaseEvent]
    training = [
        event
        for event in trace.events
        if type(event) is TrainingCaseEvent
        and event.mode is RuntimeLearningMode.TRAINING
    ]
    expansion_updates = [
        event for event in trace.events if type(event) is ExpansionUpdateCaseEvent
    ]
    admission = [event for event in trace.events if type(event) is AdmissionCaseEvent]
    result: list[AssertionEvidence] = []
    if shadow:
        cases = tuple(event.case_id for event in shadow)
        result.extend(
            (
                AssertionEvidence(
                    "shadow.no_insertion_difference",
                    ATTESTED_RUNTIME,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.baseline_insertion, event.learned_insertion
                        )
                        and event.baseline_inserted_count
                        == event.learned_inserted_count
                        for event in shadow
                    ),
                ),
                AssertionEvidence(
                    "shadow.no_dispatch_difference",
                    ATTESTED_RUNTIME,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.baseline_dispatch, event.learned_dispatch
                        )
                        and event.baseline_dispatched_count
                        == event.learned_dispatched_count
                        for event in shadow
                    ),
                ),
            )
        )
    if commit:
        committed = tuple(
            event
            for event in commit
            if event.root_outcome is RootTransactionOutcome.COMMITTED
        )
        has_noncommit = any(
            event.root_outcome is not RootTransactionOutcome.COMMITTED
            for event in commit
        )
        result.append(
            AssertionEvidence(
                "training.known_commit_only",
                ATTESTED_RUNTIME,
                tuple(event.case_id for event in (*commit, *training)),
                bool(committed)
                and bool(training)
                and has_noncommit
                and len(committed) == len(training)
                and {event.subject_id for event in committed}
                == {event.subject_id for event in training}
                and all(
                    (
                        event.applied_updates_after - event.applied_updates_before
                        == event.eligible_updates_after - event.eligible_updates_before
                        if event.root_outcome is RootTransactionOutcome.COMMITTED
                        else event.applied_updates_after == event.applied_updates_before
                    )
                    for event in commit
                ),
            )
        )
    expansion_assertions = (
        (
            "training.exact_expansion_semantics",
            ExpansionUpdateScenario.EXACT_EXPANSION,
        ),
        (
            "training.lower_bound_separated",
            ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY,
        ),
        (
            "training.weak_expansion_semantics",
            ExpansionUpdateScenario.TOP1_WEAK_CORRECTION,
        ),
    )
    for assertion, scenario in expansion_assertions:
        receipts = tuple(
            event for event in expansion_updates if event.scenario is scenario
        )
        if receipts:
            result.append(
                AssertionEvidence(
                    assertion,
                    ATTESTED_RUNTIME,
                    tuple(event.case_id for event in receipts),
                    all(_expansion_update_consistent(event) for event in receipts),
                )
            )
    if training:
        result.append(
            AssertionEvidence(
                "training.expansion_remains_shadow",
                ATTESTED_RUNTIME,
                tuple(event.case_id for event in training),
                all(
                    event.served_value == event.direct_value
                    and runtime_facts_equal(
                        event.served_decision, event.direct_decision
                    )
                    for event in training
                ),
            )
        )
    if admission:
        cases = tuple(event.case_id for event in admission)
        result.extend(
            (
                AssertionEvidence(
                    "admission.fast_override_shared_persistence",
                    ATTESTED_RUNTIME,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.observed_persist_path, event.normal_persist_path
                        )
                        for event in admission
                    ),
                ),
                AssertionEvidence(
                    "admission.disable_restores_baseline",
                    ATTESTED_RUNTIME,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.disabled_decision, event.baseline_decision
                        )
                        for event in admission
                    ),
                ),
            )
        )
    sweeps = tuple(event for event in trace.events if type(event) is SweepCaseEvent)
    if sweeps:
        cases = tuple(event.case_id for event in sweeps)
        timelines = _sweep_timelines(sweeps)
        overshoot = tuple(
            event
            for event in sweeps
            if event.scenario is SweepScenario.CONTROLLER_OVERSHOOT
        )
        failure = tuple(
            event
            for event in sweeps
            if event.scenario is SweepScenario.FAILURE_INVARIANCE
        )
        result.extend(
            (
                AssertionEvidence(
                    "scheduler.persistent_threshold_correct",
                    CONFORMANCE_PROOF,
                    cases,
                    all(
                        event.expected_threshold_after == event.observed_threshold_after
                        for event in sweeps
                    ),
                ),
                AssertionEvidence(
                    "scheduler.fixed_tail_correct",
                    CONFORMANCE_PROOF,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.expected_fixed_tail, event.observed_fixed_tail
                        )
                        for event in sweeps
                    ),
                ),
                AssertionEvidence(
                    "scheduler.policy_version_correct",
                    CONFORMANCE_PROOF,
                    cases,
                    all(
                        runtime_facts_equal(
                            event.expected_policy, event.observed_policy
                        )
                        for event in sweeps
                    ),
                ),
                AssertionEvidence(
                    "scheduler.no_never_attempted_starvation",
                    ATTESTED_RUNTIME,
                    tuple(
                        f"sweep-first-fetch:{candidate}"
                        for candidate, _members in timelines
                    ),
                    bool(timelines)
                    and all(
                        members[-1].attempt_count_after > 0
                        for _candidate, members in timelines
                    ),
                ),
                AssertionEvidence(
                    "scheduler.no_hard_selected_count_cap",
                    CONFORMANCE_PROOF,
                    tuple(event.case_id for event in overshoot),
                    bool(overshoot)
                    and all(
                        event.selected_count > event.controller_target_count > 0
                        for event in overshoot
                    ),
                ),
                AssertionEvidence(
                    "scheduler.failure_urgency_invariant",
                    ATTESTED_RUNTIME,
                    tuple(event.case_id for event in failure),
                    bool(failure)
                    and all(
                        event.urgency_without_failure == event.urgency_with_failure
                        for event in failure
                    ),
                ),
                AssertionEvidence(
                    "scheduler.cursor_recovery_consistent",
                    CONFORMANCE_PROOF,
                    cases,
                    all(_sweep_scenario_consistent(event) for event in sweeps),
                ),
            )
        )
    frames = tuple(event for event in trace.events if type(event) is FrameCaseEvent)
    if frames:
        result.append(
            AssertionEvidence(
                "expansion.all_one_hop_frames_released",
                ATTESTED_RUNTIME,
                tuple(event.case_id for event in frames),
                all(
                    event.acquired_count == event.terminal_count == event.released_count
                    and event.live_before == event.live_after
                    and event.live_after == 0
                    for event in frames
                ),
            )
        )
    return tuple(result)


def _expansion_update_consistent(event: ExpansionUpdateCaseEvent) -> bool:
    observed = (
        event.eligible_count,
        event.applied_update_count,
        event.telemetry_count,
        event.sample_weight_ppm,
    )
    if event.scenario is ExpansionUpdateScenario.TOP1_WEAK_CORRECTION:
        return (
            observed[:3] == (1, 1, 0)
            and 0 < event.sample_weight_ppm < EXPANSION_SAMPLE_WEIGHT_SCALE
        )
    expected = {
        ExpansionUpdateScenario.EXACT_EXPANSION: (
            1,
            1,
            0,
            EXPANSION_SAMPLE_WEIGHT_SCALE,
        ),
        ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY: (0, 0, 1, 0),
    }
    return observed == expected[event.scenario]


def _runtime_add(
    result: list[MetricEvidence],
    metric: str,
    data: tuple[EvidenceDatum, ...],
) -> None:
    _add(result, metric, "overall", ATTESTED_RUNTIME, data)


def _add(
    result: list[MetricEvidence],
    metric: str,
    slice_name: str,
    provenance: str,
    data: tuple[EvidenceDatum, ...],
) -> None:
    if data:
        result.append(
            MetricEvidence(
                metric,
                slice_name,
                provenance,
                tuple(sorted(data, key=lambda item: item.case_id)),
            )
        )


def _page_ordinal_datum(row: dict[str, object]) -> EvidenceDatum:
    labels = {"irrelevant": 0.0, "weak": 0.5, "strong": 1.0}
    label = row.get("gold_label")
    if label not in labels:
        _error("sealed_join_invalid", "page gold label is invalid")
    return EvidenceDatum(
        _case_id("page-ordinal", row),
        _stratum(row),
        (
            _number(row.get("prediction"), "page prediction"),
            labels[label],
            _text(row.get("record_id"), "page record_id"),
        ),
    )


def _page_strong_datum(row: dict[str, object]) -> EvidenceDatum:
    strong = row.get("strong_gold")
    if strong is None:
        strong = row.get("gold_label") == "strong"
    if type(strong) is not bool:
        _error("sealed_join_invalid", "page strong gold must be boolean")
    return EvidenceDatum(
        _case_id("page-strong", row),
        _stratum(row),
        (
            _number(row.get("prediction"), "page prediction"),
            float(strong),
            _text(row.get("record_id"), "page record_id"),
        ),
    )


def _page_value_datum(row: dict[str, object]) -> EvidenceDatum:
    labels = {"irrelevant": 0.0, "weak": 0.4, "strong": 1.0}
    label = row.get("gold_label")
    if label not in labels:
        _error("sealed_join_invalid", "page gold label is invalid")
    return EvidenceDatum(
        _case_id("page-value", row),
        _stratum(row),
        (
            _number(row.get("prediction"), "page prediction"),
            labels[label],
            _text(row.get("record_id"), "page record_id"),
        ),
    )


def _row_values(
    rows: list[dict[str, object]],
    project: object,
    *,
    prefix: str = "row",
) -> tuple[EvidenceDatum, ...]:
    return tuple(
        EvidenceDatum(_case_id(prefix, row), _stratum(row), project(row))  # type: ignore[operator]
        for row in rows
    )


def _valid_weak_correction(row: dict[str, object]) -> bool:
    selected = row.get("selected_was_prediction_top1")
    eligible = row.get("weak_eligible")
    if type(selected) is not bool or type(eligible) is not bool:
        return False
    weight = _number(row.get("sample_weight"), "weak sample weight")
    return (
        row.get("gold_source") == "top1_correction_not_benchmark_gold"
        and "gold_value" not in row
        and (
            (eligible and selected and weight > 0.0) or (not eligible and weight == 0.0)
        )
    )


def _case_id(prefix: str, row: dict[str, object]) -> str:
    return _json([prefix, _text(row.get("record_id"), "record_id")]).decode("ascii")


def _group(row: dict[str, object]) -> dict[str, object]:
    group = row.get("group")
    if type(group) is not dict:
        _error("sealed_join_invalid", "evidence row group is invalid")
    return group


def _stratum(row: dict[str, object]) -> str:
    group = _group(row)
    return _json(
        {
            field: _text(group.get(field), f"group {field}")
            for field in STRATIFICATION_GROUPING_FIELDS
        }
    ).decode("ascii")


def _number(value: object, label: str) -> float:
    if type(value) not in (int, float):
        _error("sealed_join_invalid", f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        _error("sealed_join_invalid", f"{label} is outside 0..1")
    return result


def _nonnegative_number(value: object, label: str) -> float:
    if type(value) not in (int, float):
        _error("sealed_join_invalid", f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        _error("sealed_join_invalid", f"{label} must be finite and nonnegative")
    return result


def _bounded_relative_difference(
    observed: object,
    reference: object,
    *,
    label: str,
) -> float:
    """Symmetric selected-revisit timing divergence in the closed range 0..1."""

    observed_value = _nonnegative_number(observed, f"{label} observed")
    reference_value = _nonnegative_number(reference, f"{label} reference")
    return abs(observed_value - reference_value) / max(
        observed_value,
        reference_value,
        1.0,
    )


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        _error("sealed_join_invalid", f"{label} must be text")
    return value


def _json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = ["EvidenceBundle", "produce_rollout_evidence"]
