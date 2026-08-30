"""Frozen Gate A-E policy vocabulary, catalogs, and strict policy codec."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TypeVar

from aichiver.learning.scheduling import URGENCY_MAX

from .dataset import LearningFrontierInputError


ROLLOUT_POLICY_PROFILE = "aichiver-learning-frontier-rollout-policy-v1"
MIN_BOOTSTRAP_RESAMPLES = 1_000
MAX_BOOTSTRAP_RESAMPLES = 20_000
MAX_ECE_BINS = 100
MAX_RANK_K = 1_000
MAX_ROLLOUT_POLICY_BYTES = 8 * 1024 * 1024
_MAX_JSON_DEPTH = 64


class GateName(str, Enum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"
    E = "E"


class MetricCategory(str, Enum):
    PAGE = "page"
    DIRECT_LINK = "direct_link"
    ONE_HOP_EXPANSION = "one_hop_expansion"
    ADMISSION = "admission"
    SCHEDULER = "scheduler"
    SYSTEM = "system"


class EvidenceSource(str, Enum):
    SEALED_GOLD_REPLAY = "sealed_gold_replay"
    ANNOTATION_AUDIT = "annotation_audit"
    TRAINING_MANIFEST = "training_manifest"
    ATTESTED_RUNTIME = "attested_runtime"
    CONFORMANCE_PROOF = "conformance_proof"


class SliceCategory(str, Enum):
    OVERALL = "overall"
    LANGUAGE = "language"
    SHORT = "short"
    NOISY = "noisy"


class ThresholdDirection(str, Enum):
    MINIMUM = "minimum"
    MAXIMUM = "maximum"
    RANGE = "range"


class MetricName(str, Enum):
    PAGE_ORDINAL_CONFUSION = "page.ordinal_confusion"
    PAGE_STRONG_AUPRC = "page.strong_auprc"
    PAGE_MAE = "page.mae"
    PAGE_BRIER = "page.brier"
    PAGE_ECE = "page.ece"
    PAGE_HUMAN_LLM_AGREEMENT = "page.human_llm_agreement"
    DIRECT_RECALL_AT_K = "direct.recall_at_k"
    DIRECT_NDCG_AT_K = "direct.ndcg_at_k"
    DIRECT_CALIBRATION_ERROR = "direct.calibration_error"
    DIRECT_HIGH_VALUE_PER_FETCH_BUDGET = "direct.high_value_pages_per_fetch_budget"
    EXPANSION_EXACT_SAMPLE_COUNT = "expansion.exact_sample_count"
    EXPANSION_EXACT_COVERAGE = "expansion.exact_coverage"
    EXPANSION_LOWER_BOUND_COUNT = "expansion.lower_bound_telemetry_count"
    EXPANSION_LOWER_BOUND_COVERAGE = "expansion.lower_bound_telemetry_coverage"
    EXPANSION_WEAK_TOP1_COUNT = "expansion.weak_top1_correction_count"
    EXPANSION_WEAK_TOP1_WEIGHT = "expansion.weak_top1_correction_weight"
    EXPANSION_WEAK_TOP1_ERROR_DELTA = "expansion.weak_top1_error_delta"
    EXPANSION_GOLD_ERROR = "expansion.gold_error"
    EXPANSION_SEARCH_RECALL = "expansion.search_recall"
    EXPANSION_NAVIGATION_RECALL = "expansion.navigation_recall"
    EXPANSION_FALSE_POSITIVE_AMPLIFICATION = "expansion.false_positive_amplification"
    EXPANSION_SHADOW_ACTIVE_DIFFERENCE = "expansion.shadow_active_difference"
    ADMISSION_HIGH_VALUE_RECALL = "admission.sealed_high_value_recall"
    ADMISSION_ADMITTED_COUNT = "admission.admitted_count"
    ADMISSION_COST = "admission.cost"
    ADMISSION_FAST_OVERRIDE_CONTRIBUTION = "admission.fast_override_contribution"
    ADMISSION_DISABLE_BASELINE_DELTA = "admission.disable_baseline_delta"
    SCHEDULER_SELECTED_RATIO = "scheduler.selected_ratio"
    SCHEDULER_SELECTED_COUNT = "scheduler.selected_count"
    SCHEDULER_THRESHOLD_DIRECTION_ERROR_RATE = (
        "scheduler.threshold_trace_direction_error_rate"
    )
    SCHEDULER_NEVER_ATTEMPTED_FIRST_FETCH_RATE = (
        "scheduler.never_attempted_first_fetch_rate"
    )
    SCHEDULER_REVISIT_DISTRIBUTION_DIVERGENCE = (
        "scheduler.revisit_distribution_divergence"
    )
    SCHEDULER_FAILURE_URGENCY_DELTA = "scheduler.failure_urgency_delta"
    SCHEDULER_RESTART_INCONSISTENCY = "scheduler.restart_inconsistency"
    SCHEDULER_ROLLOVER_INCONSISTENCY = "scheduler.rollover_inconsistency"
    SYSTEM_EXTRACTION_THROUGHPUT = "system.extraction_throughput"
    SYSTEM_RPC_LATENCY = "system.rpc_latency"
    SYSTEM_RPC_THROUGHPUT = "system.rpc_throughput"
    SYSTEM_RPC_ERROR_RATE = "system.rpc_error_rate"
    SYSTEM_TELEMETRY_COUNT = "system.telemetry_count"
    SYSTEM_TELEMETRY_BYTES = "system.telemetry_bytes"
    SYSTEM_MODEL_UPDATE_LATENCY = "system.model_update_latency"
    SYSTEM_CHECKPOINT_LATENCY = "system.checkpoint_latency"
    SYSTEM_TICKET_LIVE_COUNT = "system.ticket_live_count"
    SYSTEM_FRAME_LIVE_COUNT = "system.frame_live_count"
    SYSTEM_QUEUE_FULL_RATE = "system.queue_full_rate"
    SYSTEM_QUEUE_DROP_RATE = "system.queue_drop_rate"
    SYSTEM_RESTART_LOSS_RATE = "system.restart_loss_rate"
    SYSTEM_NORMAL_BACKLOG_FAIRNESS = "system.normal_backlog_fairness"
    SYSTEM_DB_QUERY_COST = "system.db_query_cost"
    SYSTEM_DB_ROW_COST = "system.db_row_cost"
    SYSTEM_DB_BYTE_COST = "system.db_byte_cost"


class AssertionName(str, Enum):
    NO_INSERTION_DIFFERENCE = "shadow.no_insertion_difference"
    NO_DISPATCH_DIFFERENCE = "shadow.no_dispatch_difference"
    KNOWN_COMMIT_ONLY = "training.known_commit_only"
    EXACT_EXPANSION_SEMANTICS = "training.exact_expansion_semantics"
    LOWER_BOUND_SEPARATED = "training.lower_bound_separated"
    WEAK_EXPANSION_SEMANTICS = "training.weak_expansion_semantics"
    EXPANSION_REMAINS_SHADOW = "training.expansion_remains_shadow"
    FAST_OVERRIDE_SHARED_PERSISTENCE = "admission.fast_override_shared_persistence"
    DISABLE_RESTORES_BASELINE = "admission.disable_restores_baseline"
    NO_ONLINE_PROPENSITY_CLAIM = "admission.no_online_propensity_claim"
    PERSISTENT_THRESHOLD_CORRECT = "scheduler.persistent_threshold_correct"
    FIXED_TAIL_CORRECT = "scheduler.fixed_tail_correct"
    POLICY_VERSION_CORRECT = "scheduler.policy_version_correct"
    NO_NEVER_ATTEMPTED_STARVATION = "scheduler.no_never_attempted_starvation"
    NO_HARD_SELECTED_COUNT_CAP = "scheduler.no_hard_selected_count_cap"
    FAILURE_URGENCY_INVARIANT = "scheduler.failure_urgency_invariant"
    CURSOR_RECOVERY_CONSISTENT = "scheduler.cursor_recovery_consistent"
    INDEPENDENT_EXPANSION_GOLD = "expansion.independent_gold"
    WEAK_TOP1_NOT_DEGRADED = "expansion.weak_top1_not_degraded"
    ALL_ONE_HOP_FRAMES_RELEASED = "expansion.all_one_hop_frames_released"


@dataclass(frozen=True, slots=True)
class MetricSpec:
    name: MetricName
    category: MetricCategory
    gate: GateName
    source: EvidenceSource
    statistic: str
    direction: ThresholdDirection
    parameter: str | None = None
    page_slices: bool = False
    domain_minimum: float | None = None
    domain_maximum: float | None = None
    parameter_minimum: int | None = None
    parameter_maximum: int | None = None


@dataclass(frozen=True, slots=True)
class AssertionSpec:
    name: AssertionName
    gate: GateName
    source: EvidenceSource


_TRAINING_METRICS = frozenset(
    {
        MetricName.EXPANSION_EXACT_SAMPLE_COUNT,
        MetricName.EXPANSION_EXACT_COVERAGE,
        MetricName.EXPANSION_LOWER_BOUND_COUNT,
        MetricName.EXPANSION_LOWER_BOUND_COVERAGE,
        MetricName.EXPANSION_WEAK_TOP1_COUNT,
        MetricName.EXPANSION_WEAK_TOP1_WEIGHT,
    }
)
_UNIT_METRICS = frozenset(
    {
        MetricName.PAGE_ORDINAL_CONFUSION,
        MetricName.PAGE_STRONG_AUPRC,
        MetricName.PAGE_MAE,
        MetricName.PAGE_BRIER,
        MetricName.PAGE_ECE,
        MetricName.PAGE_HUMAN_LLM_AGREEMENT,
        MetricName.DIRECT_RECALL_AT_K,
        MetricName.DIRECT_NDCG_AT_K,
        MetricName.DIRECT_CALIBRATION_ERROR,
        MetricName.DIRECT_HIGH_VALUE_PER_FETCH_BUDGET,
        MetricName.EXPANSION_EXACT_COVERAGE,
        MetricName.EXPANSION_LOWER_BOUND_COVERAGE,
        MetricName.EXPANSION_WEAK_TOP1_WEIGHT,
        MetricName.EXPANSION_GOLD_ERROR,
        MetricName.EXPANSION_SEARCH_RECALL,
        MetricName.EXPANSION_NAVIGATION_RECALL,
        MetricName.EXPANSION_FALSE_POSITIVE_AMPLIFICATION,
        MetricName.ADMISSION_HIGH_VALUE_RECALL,
        MetricName.ADMISSION_FAST_OVERRIDE_CONTRIBUTION,
        MetricName.ADMISSION_DISABLE_BASELINE_DELTA,
        MetricName.SCHEDULER_SELECTED_RATIO,
        MetricName.SCHEDULER_THRESHOLD_DIRECTION_ERROR_RATE,
        MetricName.SCHEDULER_NEVER_ATTEMPTED_FIRST_FETCH_RATE,
        MetricName.SCHEDULER_REVISIT_DISTRIBUTION_DIVERGENCE,
        MetricName.SCHEDULER_RESTART_INCONSISTENCY,
        MetricName.SCHEDULER_ROLLOVER_INCONSISTENCY,
        MetricName.SYSTEM_RPC_ERROR_RATE,
        MetricName.SYSTEM_QUEUE_FULL_RATE,
        MetricName.SYSTEM_QUEUE_DROP_RATE,
        MetricName.SYSTEM_RESTART_LOSS_RATE,
        MetricName.SYSTEM_NORMAL_BACKLOG_FAIRNESS,
    }
)
_SIGNED_UNIT_METRICS = frozenset(
    {
        MetricName.EXPANSION_WEAK_TOP1_ERROR_DELTA,
        MetricName.EXPANSION_SHADOW_ACTIVE_DIFFERENCE,
    }
)
_PARAMETER_BOUNDS = {"bins": (2, MAX_ECE_BINS), "k": (1, MAX_RANK_K)}


def _metric(
    value: str,
    gate: GateName,
    direction: ThresholdDirection,
    statistic: str,
    *,
    parameter: str | None = None,
    page_slices: bool = False,
) -> MetricSpec:
    name = MetricName(value)
    prefix = value.partition(".")[0]
    category = {
        "page": MetricCategory.PAGE,
        "direct": MetricCategory.DIRECT_LINK,
        "expansion": MetricCategory.ONE_HOP_EXPANSION,
        "admission": MetricCategory.ADMISSION,
        "scheduler": MetricCategory.SCHEDULER,
        "system": MetricCategory.SYSTEM,
    }[prefix]
    if name is MetricName.PAGE_HUMAN_LLM_AGREEMENT:
        source = EvidenceSource.ANNOTATION_AUDIT
    elif name in _TRAINING_METRICS:
        source = EvidenceSource.TRAINING_MANIFEST
    elif prefix == "system" or (
        prefix == "scheduler"
        and name is not MetricName.SCHEDULER_REVISIT_DISTRIBUTION_DIVERGENCE
    ):
        source = EvidenceSource.ATTESTED_RUNTIME
    else:
        source = EvidenceSource.SEALED_GOLD_REPLAY
    domain = (
        (-1.0, 1.0)
        if name in _SIGNED_UNIT_METRICS
        else (0.0, 1.0)
        if name in _UNIT_METRICS
        else (0.0, float(URGENCY_MAX))
        if name is MetricName.SCHEDULER_FAILURE_URGENCY_DELTA
        else (0.0, None)
    )
    parameter_bounds = None if parameter is None else _PARAMETER_BOUNDS[parameter]
    return MetricSpec(
        name=name,
        category=category,
        gate=gate,
        source=source,
        statistic=statistic,
        direction=direction,
        parameter=parameter,
        page_slices=page_slices,
        domain_minimum=domain[0],
        domain_maximum=domain[1],
        parameter_minimum=None if parameter_bounds is None else parameter_bounds[0],
        parameter_maximum=None if parameter_bounds is None else parameter_bounds[1],
    )


METRIC_CATALOG = (
    _metric("page.ordinal_confusion", GateName.B, ThresholdDirection.MAXIMUM, "ordinal_confusion", page_slices=True),
    _metric("page.strong_auprc", GateName.B, ThresholdDirection.MINIMUM, "auprc", page_slices=True),
    _metric("page.mae", GateName.B, ThresholdDirection.MAXIMUM, "mae", page_slices=True),
    _metric("page.brier", GateName.B, ThresholdDirection.MAXIMUM, "brier", page_slices=True),
    _metric("page.ece", GateName.B, ThresholdDirection.MAXIMUM, "ece", parameter="bins", page_slices=True),
    _metric("page.human_llm_agreement", GateName.B, ThresholdDirection.MINIMUM, "mean", page_slices=True),
    _metric("direct.recall_at_k", GateName.B, ThresholdDirection.MINIMUM, "recall_at_k", parameter="k"),
    _metric("direct.ndcg_at_k", GateName.B, ThresholdDirection.MINIMUM, "ndcg_at_k", parameter="k"),
    _metric("direct.calibration_error", GateName.B, ThresholdDirection.MAXIMUM, "ece", parameter="bins"),
    _metric("direct.high_value_pages_per_fetch_budget", GateName.B, ThresholdDirection.MINIMUM, "fetch_budget", parameter="k"),
    _metric("expansion.exact_sample_count", GateName.B, ThresholdDirection.MINIMUM, "sum"),
    _metric("expansion.exact_coverage", GateName.B, ThresholdDirection.MINIMUM, "mean"),
    _metric("expansion.lower_bound_telemetry_count", GateName.B, ThresholdDirection.MINIMUM, "sum"),
    _metric("expansion.lower_bound_telemetry_coverage", GateName.B, ThresholdDirection.MINIMUM, "mean"),
    _metric("expansion.weak_top1_correction_count", GateName.B, ThresholdDirection.MINIMUM, "sum"),
    _metric("expansion.weak_top1_correction_weight", GateName.B, ThresholdDirection.RANGE, "mean"),
    _metric("expansion.weak_top1_error_delta", GateName.E, ThresholdDirection.MAXIMUM, "weak_error_delta"),
    _metric("expansion.gold_error", GateName.E, ThresholdDirection.MAXIMUM, "mae"),
    _metric("expansion.search_recall", GateName.E, ThresholdDirection.MINIMUM, "mean"),
    _metric("expansion.navigation_recall", GateName.E, ThresholdDirection.MINIMUM, "mean"),
    _metric("expansion.false_positive_amplification", GateName.E, ThresholdDirection.MAXIMUM, "mean"),
    _metric("expansion.shadow_active_difference", GateName.E, ThresholdDirection.RANGE, "shadow_active_delta"),
    _metric("admission.sealed_high_value_recall", GateName.C, ThresholdDirection.MINIMUM, "mean"),
    _metric("admission.admitted_count", GateName.C, ThresholdDirection.RANGE, "sum"),
    _metric("admission.cost", GateName.C, ThresholdDirection.MAXIMUM, "mean"),
    _metric("admission.fast_override_contribution", GateName.C, ThresholdDirection.RANGE, "mean"),
    _metric("admission.disable_baseline_delta", GateName.C, ThresholdDirection.MAXIMUM, "mean"),
    _metric("scheduler.selected_ratio", GateName.D, ThresholdDirection.RANGE, "rate"),
    _metric("scheduler.selected_count", GateName.D, ThresholdDirection.MINIMUM, "sum"),
    _metric("scheduler.threshold_trace_direction_error_rate", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("scheduler.never_attempted_first_fetch_rate", GateName.D, ThresholdDirection.MINIMUM, "mean"),
    _metric("scheduler.revisit_distribution_divergence", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("scheduler.failure_urgency_delta", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("scheduler.restart_inconsistency", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("scheduler.rollover_inconsistency", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("system.extraction_throughput", GateName.A, ThresholdDirection.MINIMUM, "ratio"),
    _metric("system.rpc_latency", GateName.A, ThresholdDirection.MAXIMUM, "ratio"),
    _metric("system.rpc_throughput", GateName.A, ThresholdDirection.MINIMUM, "ratio"),
    _metric("system.rpc_error_rate", GateName.A, ThresholdDirection.MAXIMUM, "rate"),
    _metric("system.telemetry_count", GateName.A, ThresholdDirection.MAXIMUM, "sum"),
    _metric("system.telemetry_bytes", GateName.A, ThresholdDirection.MAXIMUM, "sum"),
    _metric("system.model_update_latency", GateName.B, ThresholdDirection.MAXIMUM, "ratio"),
    _metric("system.checkpoint_latency", GateName.B, ThresholdDirection.MAXIMUM, "ratio"),
    _metric("system.ticket_live_count", GateName.B, ThresholdDirection.MAXIMUM, "maximum"),
    _metric("system.frame_live_count", GateName.E, ThresholdDirection.MAXIMUM, "maximum"),
    _metric("system.queue_full_rate", GateName.D, ThresholdDirection.MAXIMUM, "rate"),
    _metric("system.queue_drop_rate", GateName.D, ThresholdDirection.MAXIMUM, "rate"),
    _metric("system.restart_loss_rate", GateName.D, ThresholdDirection.MAXIMUM, "rate"),
    _metric("system.normal_backlog_fairness", GateName.D, ThresholdDirection.MINIMUM, "rate"),
    _metric("system.db_query_cost", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("system.db_row_cost", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
    _metric("system.db_byte_cost", GateName.D, ThresholdDirection.MAXIMUM, "mean"),
)


_CONFORMANCE_ASSERTIONS = frozenset(
    {
        AssertionName.NO_ONLINE_PROPENSITY_CLAIM,
        AssertionName.PERSISTENT_THRESHOLD_CORRECT,
        AssertionName.FIXED_TAIL_CORRECT,
        AssertionName.POLICY_VERSION_CORRECT,
        AssertionName.NO_HARD_SELECTED_COUNT_CAP,
        AssertionName.CURSOR_RECOVERY_CONSISTENT,
    }
)
_SEALED_ASSERTIONS = frozenset(
    {
        AssertionName.INDEPENDENT_EXPANSION_GOLD,
        AssertionName.WEAK_TOP1_NOT_DEGRADED,
    }
)


def _assertion(value: str, gate: GateName) -> AssertionSpec:
    name = AssertionName(value)
    source = (
        EvidenceSource.CONFORMANCE_PROOF
        if name in _CONFORMANCE_ASSERTIONS
        else EvidenceSource.SEALED_GOLD_REPLAY
        if name in _SEALED_ASSERTIONS
        else EvidenceSource.ATTESTED_RUNTIME
    )
    return AssertionSpec(name, gate, source)


ASSERTION_CATALOG = (
    _assertion("shadow.no_insertion_difference", GateName.A),
    _assertion("shadow.no_dispatch_difference", GateName.A),
    _assertion("training.known_commit_only", GateName.B),
    _assertion("training.exact_expansion_semantics", GateName.B),
    _assertion("training.lower_bound_separated", GateName.B),
    _assertion("training.weak_expansion_semantics", GateName.B),
    _assertion("training.expansion_remains_shadow", GateName.B),
    _assertion("admission.fast_override_shared_persistence", GateName.C),
    _assertion("admission.disable_restores_baseline", GateName.C),
    _assertion("admission.no_online_propensity_claim", GateName.C),
    _assertion("scheduler.persistent_threshold_correct", GateName.D),
    _assertion("scheduler.fixed_tail_correct", GateName.D),
    _assertion("scheduler.policy_version_correct", GateName.D),
    _assertion("scheduler.no_never_attempted_starvation", GateName.D),
    _assertion("scheduler.no_hard_selected_count_cap", GateName.D),
    _assertion("scheduler.failure_urgency_invariant", GateName.D),
    _assertion("scheduler.cursor_recovery_consistent", GateName.D),
    _assertion("expansion.independent_gold", GateName.E),
    _assertion("expansion.weak_top1_not_degraded", GateName.E),
    _assertion("expansion.all_one_hop_frames_released", GateName.E),
)


def _validate_catalog() -> None:
    metric_names = tuple(item.name for item in METRIC_CATALOG)
    assertion_names = tuple(item.name for item in ASSERTION_CATALOG)
    if len(metric_names) != len(set(metric_names)) or set(metric_names) != set(MetricName):
        raise RuntimeError("rollout metric catalog must contain each metric exactly once")
    if (
        len(assertion_names) != len(set(assertion_names))
        or set(assertion_names) != set(AssertionName)
    ):
        raise RuntimeError("rollout assertion catalog must contain each assertion exactly once")


_validate_catalog()


@dataclass(frozen=True, slots=True)
class ConfidencePolicy:
    method: str
    confidence_level: float
    resamples: int
    seed: int

    def as_dict(self) -> dict[str, object]:
        return {
            "method": self.method,
            "confidence_level": self.confidence_level,
            "resamples": self.resamples,
            "seed": self.seed,
        }


@dataclass(frozen=True, slots=True)
class MetricThreshold:
    metric: MetricName
    slice_name: str
    slice_category: SliceCategory
    minimum_sample_size: int
    pass_minimum: float | None = None
    pass_maximum: float | None = None
    metric_parameter: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "metric": self.metric.value,
            "slice_name": self.slice_name,
            "slice_category": self.slice_category.value,
            "minimum_sample_size": self.minimum_sample_size,
            "pass_minimum": self.pass_minimum,
            "pass_maximum": self.pass_maximum,
            "metric_parameter": self.metric_parameter,
        }


@dataclass(frozen=True, slots=True)
class AssertionThreshold:
    assertion: AssertionName
    minimum_sample_size: int

    def as_dict(self) -> dict[str, object]:
        return {
            "assertion": self.assertion.value,
            "minimum_sample_size": self.minimum_sample_size,
        }


@dataclass(frozen=True, slots=True)
class FrozenRolloutPolicy:
    confidence: ConfidencePolicy
    metrics: tuple[MetricThreshold, ...]
    assertions: tuple[AssertionThreshold, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": ROLLOUT_POLICY_PROFILE,
            "confidence_interval": self.confidence.as_dict(),
            "metrics": [
                item.as_dict()
                for item in sorted(
                    self.metrics,
                    key=lambda item: (item.metric.value, item.slice_name),
                )
            ],
            "assertions": [
                item.as_dict()
                for item in sorted(
                    self.assertions,
                    key=lambda item: item.assertion.value,
                )
            ],
        }

    @property
    def sha256(self) -> str:
        return hashlib.sha256(_canonical_json(self.as_dict())).hexdigest()


def validate_rollout_policy(policy: FrozenRolloutPolicy) -> None:
    """Reject an incomplete, nonsensical, or statistically unsafe policy."""

    _validate_policy(policy, code="rollout_policy_invalid")


def encode_rollout_policy_json(policy: FrozenRolloutPolicy) -> bytes:
    validate_rollout_policy(policy)
    return _canonical_json(policy.as_dict())


def decode_rollout_policy_json(raw: bytes | str) -> FrozenRolloutPolicy:
    payload = _decode_object(raw, code="rollout_policy_invalid")
    _fields(
        payload,
        {"profile", "confidence_interval", "metrics", "assertions"},
        "policy",
        "rollout_policy_invalid",
    )
    if payload["profile"] != ROLLOUT_POLICY_PROFILE:
        _error("rollout_policy_invalid", "unsupported rollout policy profile")
    confidence_raw = _dict(
        payload["confidence_interval"],
        "confidence_interval",
        "rollout_policy_invalid",
    )
    _fields(
        confidence_raw,
        {"method", "confidence_level", "resamples", "seed"},
        "confidence_interval",
        "rollout_policy_invalid",
    )
    policy = FrozenRolloutPolicy(
        confidence=ConfidencePolicy(
            method=_text(confidence_raw["method"], "method", "rollout_policy_invalid"),
            confidence_level=_number(
                confidence_raw["confidence_level"],
                "confidence_level",
                "rollout_policy_invalid",
            ),
            resamples=_positive_int(
                confidence_raw["resamples"],
                "resamples",
                "rollout_policy_invalid",
            ),
            seed=_nonnegative_int(
                confidence_raw["seed"],
                "seed",
                "rollout_policy_invalid",
            ),
        ),
        metrics=tuple(
            _decode_metric_threshold(item, index)
            for index, item in enumerate(
                _list(payload["metrics"], "metrics", "rollout_policy_invalid")
            )
        ),
        assertions=tuple(
            _decode_assertion_threshold(item, index)
            for index, item in enumerate(
                _list(payload["assertions"], "assertions", "rollout_policy_invalid")
            )
        ),
    )
    validate_rollout_policy(policy)
    return policy


def load_rollout_policy_json(path: str | Path) -> FrozenRolloutPolicy:
    return decode_rollout_policy_json(_read_policy(path))


def _validate_policy(policy: FrozenRolloutPolicy, *, code: str) -> None:
    if (
        type(policy) is not FrozenRolloutPolicy
        or type(policy.confidence) is not ConfidencePolicy
        or type(policy.metrics) is not tuple
        or type(policy.assertions) is not tuple
    ):
        _error(code, "rollout policy has the wrong type")
    confidence = policy.confidence
    if not (
        confidence.method == "stratified-bootstrap-v1"
        and _finite(confidence.confidence_level)
        and 0.8 <= confidence.confidence_level <= 0.999
        and _positive(confidence.resamples)
        and MIN_BOOTSTRAP_RESAMPLES
        <= confidence.resamples
        <= MAX_BOOTSTRAP_RESAMPLES
        and _nonnegative(confidence.seed)
    ):
        _error(code, "invalid frozen confidence policy")
    specs = {item.name: item for item in METRIC_CATALOG}
    seen: set[tuple[MetricName, str]] = set()
    categories: dict[MetricName, set[SliceCategory]] = defaultdict(set)
    for threshold in policy.metrics:
        if type(threshold) is not MetricThreshold:
            _error(code, "metric threshold has the wrong type")
        if (
            type(threshold.metric) is not MetricName
            or type(threshold.slice_category) is not SliceCategory
            or not isinstance(threshold.slice_name, str)
            or not threshold.slice_name.strip()
        ):
            _error(code, "invalid or duplicate frozen metric threshold")
        spec = specs[threshold.metric]
        key = (threshold.metric, threshold.slice_name)
        if (
            key in seen
            or not _positive(threshold.minimum_sample_size)
            or threshold.minimum_sample_size < 2
            or not _valid_bounds(spec, threshold)
            or ((spec.parameter is None) != (threshold.metric_parameter is None))
            or (
                threshold.metric_parameter is not None
                and (
                    not _positive(threshold.metric_parameter)
                    or threshold.metric_parameter < int(spec.parameter_minimum)
                    or threshold.metric_parameter > int(spec.parameter_maximum)
                )
            )
            or (
                threshold.slice_category is SliceCategory.OVERALL
                and threshold.slice_name != "overall"
            )
        ):
            _error(code, "invalid or duplicate frozen metric threshold")
        seen.add(key)
        categories[threshold.metric].add(threshold.slice_category)
    for spec in METRIC_CATALOG:
        expected = set(SliceCategory) if spec.page_slices else {SliceCategory.OVERALL}
        if categories[spec.name] != expected:
            _error(code, "frozen metric/slice policy is incomplete")
    expected_assertions = {item.name for item in ASSERTION_CATALOG}
    seen_assertions: set[AssertionName] = set()
    for threshold in policy.assertions:
        if (
            type(threshold) is not AssertionThreshold
            or type(threshold.assertion) is not AssertionName
            or threshold.assertion in seen_assertions
            or not _positive(threshold.minimum_sample_size)
            or threshold.minimum_sample_size < 2
        ):
            _error(code, "invalid or duplicate frozen assertion threshold")
        seen_assertions.add(threshold.assertion)
    if seen_assertions != expected_assertions:
        _error(code, "frozen assertion policy is incomplete")


def _valid_bounds(spec: MetricSpec, threshold: MetricThreshold) -> bool:
    minimum, maximum = threshold.pass_minimum, threshold.pass_maximum
    if spec.direction is ThresholdDirection.MINIMUM:
        shaped = _finite(minimum) and maximum is None
    elif spec.direction is ThresholdDirection.MAXIMUM:
        shaped = minimum is None and _finite(maximum)
    else:
        shaped = (
            _finite(minimum)
            and _finite(maximum)
            and float(minimum) <= float(maximum)
        )
    return shaped and all(
        _inside_domain(value, spec)
        for value in (minimum, maximum)
        if value is not None
    )


def _inside_domain(value: object, spec: MetricSpec) -> bool:
    if not _finite(value):
        return False
    number = float(value)
    return (
        (spec.domain_minimum is None or number >= spec.domain_minimum)
        and (spec.domain_maximum is None or number <= spec.domain_maximum)
    )


def _decode_metric_threshold(raw: object, index: int) -> MetricThreshold:
    label = f"metrics[{index}]"
    item = _dict(raw, label, "rollout_policy_invalid")
    _fields(
        item,
        {
            "metric",
            "slice_name",
            "slice_category",
            "minimum_sample_size",
            "pass_minimum",
            "pass_maximum",
            "metric_parameter",
        },
        label,
        "rollout_policy_invalid",
    )
    parameter = item["metric_parameter"]
    return MetricThreshold(
        metric=_enum(MetricName, item["metric"], "metric", "rollout_policy_invalid"),
        slice_name=_text(
            item["slice_name"],
            "slice_name",
            "rollout_policy_invalid",
        ),
        slice_category=_enum(
            SliceCategory,
            item["slice_category"],
            "slice_category",
            "rollout_policy_invalid",
        ),
        minimum_sample_size=_positive_int(
            item["minimum_sample_size"],
            "minimum_sample_size",
            "rollout_policy_invalid",
        ),
        pass_minimum=_optional_number(
            item["pass_minimum"],
            "pass_minimum",
            "rollout_policy_invalid",
        ),
        pass_maximum=_optional_number(
            item["pass_maximum"],
            "pass_maximum",
            "rollout_policy_invalid",
        ),
        metric_parameter=(
            None
            if parameter is None
            else _positive_int(
                parameter,
                "metric_parameter",
                "rollout_policy_invalid",
            )
        ),
    )


def _decode_assertion_threshold(raw: object, index: int) -> AssertionThreshold:
    label = f"assertions[{index}]"
    item = _dict(raw, label, "rollout_policy_invalid")
    _fields(
        item,
        {"assertion", "minimum_sample_size"},
        label,
        "rollout_policy_invalid",
    )
    return AssertionThreshold(
        assertion=_enum(
            AssertionName,
            item["assertion"],
            "assertion",
            "rollout_policy_invalid",
        ),
        minimum_sample_size=_positive_int(
            item["minimum_sample_size"],
            "minimum_sample_size",
            "rollout_policy_invalid",
        ),
    )


class _StrictJSONError(ValueError):
    pass


def _decode_object(raw: bytes | str, *, code: str) -> dict[str, object]:
    if type(raw) is bytes:
        encoded = raw
    elif type(raw) is str:
        try:
            encoded = raw.encode("utf-8")
        except UnicodeEncodeError as exc:
            _error(code, f"invalid strict JSON: {exc}")
    else:
        _error(code, "JSON artifact must be bytes or text")
    if len(encoded) > MAX_ROLLOUT_POLICY_BYTES:
        _error("rollout_policy_too_large", "rollout_policy exceeds its byte bound")
    try:
        payload = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                _StrictJSONError(value)
            ),
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        ValueError,
    ) as exc:
        _error(code, f"invalid strict JSON: {exc}")
    _check_json_depth(payload, code=code)
    return _dict(payload, "document", code)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _StrictJSONError(f"duplicate key: {key}")
        result[key] = value
    return result


def _check_json_depth(value: object, *, code: str) -> None:
    pending = [(value, 1)]
    while pending:
        current, depth = pending.pop()
        if depth > _MAX_JSON_DEPTH:
            _error(code, "rollout policy JSON exceeds its nesting bound")
        if isinstance(current, dict):
            pending.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            pending.extend((item, depth + 1) for item in current)


def _read_policy(path: str | Path) -> bytes:
    target = Path(path)
    if target.is_symlink():
        _error("rollout_policy_missing", "rollout_policy must be a regular non-symlink file")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except FileNotFoundError:
        _error("rollout_policy_missing", "rollout_policy must be a regular non-symlink file")
    except OSError as exc:
        _error("rollout_policy_unreadable", f"cannot read rollout_policy: {exc}")
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            _error("rollout_policy_missing", "rollout_policy must be a regular file")
        if before.st_size > MAX_ROLLOUT_POLICY_BYTES:
            _error("rollout_policy_too_large", "rollout_policy exceeds its byte bound")
        chunks: list[bytes] = []
        remaining = MAX_ROLLOUT_POLICY_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        if len(payload) > MAX_ROLLOUT_POLICY_BYTES:
            _error("rollout_policy_too_large", "rollout_policy exceeds its byte bound")
        if before.st_size != after.st_size or len(payload) != after.st_size:
            _error("rollout_policy_unreadable", "rollout_policy changed while being read")
        return payload
    except OSError as exc:
        _error("rollout_policy_unreadable", f"cannot read rollout_policy: {exc}")
    finally:
        os.close(descriptor)


_EnumT = TypeVar("_EnumT", bound=Enum)


def _enum(
    enum_type: type[_EnumT],
    value: object,
    label: str,
    code: str,
) -> _EnumT:
    text = _text(value, label, code)
    try:
        return enum_type(text)
    except ValueError:
        _error(code, f"unknown {label}: {text}")


def _fields(
    payload: dict[str, object],
    expected: set[str],
    label: str,
    code: str,
) -> None:
    if set(payload) != expected:
        _error(code, f"{label} fields must be exactly {sorted(expected)}")


def _dict(value: object, label: str, code: str) -> dict[str, object]:
    if type(value) is not dict or any(type(key) is not str for key in value):
        _error(code, f"{label} must be an object")
    return value


def _list(value: object, label: str, code: str) -> list[object]:
    if type(value) is not list:
        _error(code, f"{label} must be an array")
    return value


def _text(value: object, label: str, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        _error(code, f"{label} must be non-empty text")
    return value


def _number(value: object, label: str, code: str) -> float:
    if not _finite(value):
        _error(code, f"{label} must be finite")
    return float(value)


def _optional_number(value: object, label: str, code: str) -> float | None:
    return None if value is None else _number(value, label, code)


def _positive_int(value: object, label: str, code: str) -> int:
    if not _positive(value):
        _error(code, f"{label} must be a positive integer")
    return value


def _nonnegative_int(value: object, label: str, code: str) -> int:
    if not _nonnegative(value):
        _error(code, f"{label} must be a nonnegative integer")
    return value


def _finite(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _nonnegative(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _canonical_json(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "ASSERTION_CATALOG",
    "METRIC_CATALOG",
    "AssertionName",
    "AssertionSpec",
    "AssertionThreshold",
    "ConfidencePolicy",
    "EvidenceSource",
    "FrozenRolloutPolicy",
    "GateName",
    "MAX_ECE_BINS",
    "MAX_RANK_K",
    "MetricCategory",
    "MetricName",
    "MetricSpec",
    "MetricThreshold",
    "ROLLOUT_POLICY_PROFILE",
    "SliceCategory",
    "ThresholdDirection",
    "decode_rollout_policy_json",
    "encode_rollout_policy_json",
    "load_rollout_policy_json",
    "validate_rollout_policy",
]
