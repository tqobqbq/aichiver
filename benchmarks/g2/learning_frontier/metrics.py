"""Deterministic metrics and frozen F0 gate evaluation.

Predictions come from the bound experiment artifact.  Runtime throughput is a
separate, runner-issued measurement so elapsed time can never be supplied as a
dataset or experiment outcome.
"""

from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from .dataset import (
    F0_GATE_NAMES,
    REQUIRED_GROUPING_FIELDS,
    STRATIFICATION_GROUPING_FIELDS,
    GateThresholdEvidence,
    LearningFrontierInputError,
)
from .throughput import ThroughputEvidence

_MIN_GATES = frozenset(
    {
        "page_strong_auprc_min",
        "link_direct_ndcg_at_k_lift_min",
        "one_hop_exact_sample_count_min",
        "admission_high_value_recall_min",
        "feature_candidates_per_second_min",
    }
)
_MAX_GATES = frozenset(F0_GATE_NAMES) - _MIN_GATES
_METRIC_RECORD_KINDS = frozenset(
    {"page", "html_link_direct", "one_hop", "admission", "urgency"}
)


@dataclass(frozen=True, slots=True)
class _Unit:
    unit_id: str
    group: tuple[object, ...]
    payload: tuple[object, ...]
    noisy: bool = False


@dataclass(frozen=True, slots=True)
class _Confidence:
    level: float
    resamples: int
    seed: int


Metric = Callable[[Sequence[_Unit]], float | None]


def evaluate_metrics_and_gates(
    records: Sequence[Mapping[str, object]],
    gates: GateThresholdEvidence,
    *,
    throughput_evidence: ThroughputEvidence,
) -> tuple[dict[str, object], dict[str, object]]:
    """Compute every WP-01 metric and evaluate every frozen numerical gate."""

    if type(gates) is not GateThresholdEvidence:
        raise TypeError("gates must be GateThresholdEvidence")
    if type(throughput_evidence) is not ThroughputEvidence:
        raise TypeError("throughput_evidence must be runner-issued")

    by_kind: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for record in records:
        kind = record["kind"]
        if not isinstance(kind, str) or kind not in _METRIC_RECORD_KINDS:
            raise LearningFrontierInputError(
                "experiment_metric_records_invalid",
                "metric records contain an unsupported or runtime-derived kind",
            )
        by_kind[kind].append(record)

    page_units = _ordered(
        _unit(
            row,
            row["gold_label"],
            row["prediction"],
            noisy=_strict_bool(row["noisy"], label="page.noisy"),
        )
        for row in by_kind["page"]
    )
    link_units = _link_ranking_units(by_kind["html_link_direct"])
    one_hop = by_kind["one_hop"]
    exact_units = _ordered(
        _unit(row, row["gold_value"], row["prediction"])
        for row in one_hop
        if row["sample_type"] == "exact"
    )
    lower_units = _ordered(
        _unit(row, row["lower_bound"], row["prediction"])
        for row in one_hop
        if row["sample_type"] == "lower_bound"
    )
    weak_units = _ordered(
        _unit(
            row,
            row["gold_value"],
            row["shadow_prediction"],
            row["weak_prediction"],
        )
        for row in one_hop
        if row["sample_type"] == "weak_evaluation"
    )
    admission_units = _ordered(
        _unit(
            row,
            row["high_value"],
            row["normal_admitted"],
            row["fast_override"],
            row["final_admitted"],
        )
        for row in by_kind["admission"]
    )
    high_value_units = [unit for unit in admission_units if bool(unit.payload[0])]
    urgency_candidates = _ordered(
        _unit(row, row["starved"])
        for row in by_kind["urgency"]
        if row["sample_type"] == "never_attempted_candidate"
    )
    urgency_rounds = _ordered(
        _unit(row, row["threshold_reachable"])
        for row in by_kind["urgency"]
        if row["sample_type"] == "threshold_round"
    )
    throughput_units = _throughput_units(throughput_evidence)

    thresholds = dict(gates.thresholds)
    minimums = dict(gates.minimum_slice_sizes)
    confidence_payload = dict(gates.confidence_interval)
    confidence = _Confidence(
        level=float(confidence_payload["confidence_level"]),
        resamples=int(confidence_payload["resamples"]),
        seed=int(confidence_payload["seed"]),
    )
    specifications: dict[str, tuple[str, list[_Unit], Metric]] = {
        "page_strong_auprc_min": ("strong_auprc", page_units, _strong_auprc),
        "link_direct_ndcg_at_k_lift_min": (
            "mean_ndcg_at_k_lift",
            link_units,
            _mean_first,
        ),
        "one_hop_exact_sample_count_min": ("exact_sample_count", exact_units, _count),
        "weak_expansion_error_delta_max": (
            "mean_absolute_error_delta",
            weak_units,
            _weak_error_delta,
        ),
        "admission_high_value_recall_min": (
            "high_value_recall",
            high_value_units,
            _final_recall,
        ),
        "urgency_never_attempted_starvation_rate_max": (
            "never_attempted_starvation_rate",
            urgency_candidates,
            _boolean_rate,
        ),
        "urgency_unreachable_threshold_round_rate_max": (
            "unreachable_threshold_round_rate",
            urgency_rounds,
            _false_rate,
        ),
        "feature_candidates_per_second_min": (
            "feature_candidates_per_second",
            throughput_units,
            _throughput,
        ),
    }
    gate_results = {
        name: _evaluate_gate(
            name=name,
            metric_name=metric_name,
            units=units,
            metric=metric,
            threshold=thresholds[name],
            minimum_slice_size=int(minimums[name]),
            confidence=confidence,
        )
        for name, (metric_name, units, metric) in specifications.items()
    }

    metrics: dict[str, object] = {
        "page": {
            "record_count": len(page_units),
            "strong_count": sum(unit.payload[0] == "strong" for unit in page_units),
            "strong_auprc": _strong_auprc(page_units),
        },
        "link_direct": {
            "ranking_count": len(link_units),
            "mean_ndcg_at_k_lift": _mean_first(link_units),
            "mean_model_ndcg_at_k": _mean_payload(link_units, 1),
            "mean_baseline_ndcg_at_k": _mean_payload(link_units, 2),
        },
        "one_hop": {
            "exact_sample_count": len(exact_units),
            "exact_mean_absolute_error": _absolute_error(exact_units),
            "lower_bound_sample_count": len(lower_units),
            "lower_bound_violation_rate": _lower_bound_violation_rate(lower_units),
            "lower_bound_mean_shortfall": _lower_bound_shortfall(lower_units),
            "weak_evaluation_sample_count": len(weak_units),
            "weak_mean_absolute_error_delta": _weak_error_delta(weak_units),
        },
        "admission": {
            "candidate_count": len(admission_units),
            "admitted_count": sum(bool(unit.payload[3]) for unit in admission_units),
            "high_value_count": len(high_value_units),
            "high_value_recall": _final_recall(high_value_units),
            "normal_high_value_recall": _normal_recall(high_value_units),
            "fast_override_count": sum(
                bool(unit.payload[2]) for unit in admission_units
            ),
        },
        "urgency": {
            "never_attempted_candidate_count": len(urgency_candidates),
            "never_attempted_starvation_rate": _boolean_rate(urgency_candidates),
            "threshold_round_count": len(urgency_rounds),
            "unreachable_threshold_round_rate": _false_rate(urgency_rounds),
        },
        "throughput": {
            "measurement_count": len(throughput_units),
            "candidate_count": throughput_evidence.candidate_count,
            "operation_count_per_sample": throughput_evidence.operation_count_per_sample,
            "elapsed_ns_samples": list(throughput_evidence.elapsed_ns_samples),
            "elapsed_ns": sum(throughput_evidence.elapsed_ns_samples),
            "feature_candidates_per_second": _throughput(throughput_units),
        },
    }
    return metrics, gate_results


def _evaluate_gate(
    *,
    name: str,
    metric_name: str,
    units: list[_Unit],
    metric: Metric,
    threshold: int | float,
    minimum_slice_size: int,
    confidence: _Confidence,
) -> dict[str, object]:
    count_gate = name == "one_hop_exact_sample_count_min"
    slices: dict[str, object] = {}
    blockers: list[dict[str, object]] = []
    evaluated: list[tuple[float, float, float]] = []
    for slice_name, slice_units in _gate_slices(name, units):
        value = metric(slice_units)
        detail: dict[str, object] = {
            "sample_count": len(slice_units),
            "value": value,
            "confidence_interval": None,
        }
        if len(slice_units) < minimum_slice_size:
            detail["status"] = "insufficient_sample"
            blockers.append(
                {
                    "code": "minimum_slice_size_not_met",
                    "slice": slice_name,
                    "sample_count": len(slice_units),
                }
            )
        elif value is None:
            detail["status"] = "metric_undefined"
            blockers.append({"code": "metric_undefined", "slice": slice_name})
        elif count_gate:
            lower = upper = value
            detail["status"] = _bound_status(name, lower, upper, threshold)
            evaluated.append((value, lower, upper))
        else:
            interval = _bootstrap_interval(
                slice_units,
                metric=metric,
                confidence=confidence,
                salt=f"{name}\0{slice_name}",
            )
            if interval is None:
                detail["status"] = "confidence_interval_unavailable"
                blockers.append(
                    {"code": "confidence_interval_unavailable", "slice": slice_name}
                )
            else:
                lower, upper = interval
                detail["confidence_interval"] = {
                    "method": "stratified-bootstrap-v1",
                    "confidence_level": confidence.level,
                    "resamples": confidence.resamples,
                    "lower": lower,
                    "upper": upper,
                }
                detail["status"] = _bound_status(name, lower, upper, threshold)
                evaluated.append((value, lower, upper))
        slices[slice_name] = detail

    overall = slices.get("overall")
    failed_slices = [
        slice_name
        for slice_name, detail in slices.items()
        if isinstance(detail, dict) and detail.get("status") == "failed"
    ]
    if blockers:
        status = "not_evaluated"
    elif failed_slices:
        status = "failed"
    elif evaluated:
        status = "passed"
    else:
        status = "not_evaluated"
        blockers.append({"code": "metric_records_missing", "slice": "overall"})
    comparison = (
        "lower_confidence_bound >= threshold"
        if name in _MIN_GATES
        else "upper_confidence_bound <= threshold"
    )
    return {
        "status": status,
        "metric": metric_name,
        "value": None if not isinstance(overall, dict) else overall.get("value"),
        "threshold": threshold,
        "comparison": comparison,
        "minimum_slice_size": minimum_slice_size,
        "sample_count": len(units),
        "confidence_interval": (
            None
            if not isinstance(overall, dict)
            else overall.get("confidence_interval")
        ),
        "failed_slices": failed_slices,
        "blockers": blockers,
        "slices": slices,
    }


def _gate_slices(
    gate_name: str,
    units: list[_Unit],
) -> list[tuple[str, list[_Unit]]]:
    """Return only the slices frozen for F0.

    Page quality owns language, short-page, and explicit noisy-page slices.
    Every other feasibility gate is an overall decision; apex/template remain
    leakage identities and medium/long are bootstrap strata, never report
    slices.
    """

    result: list[tuple[str, list[_Unit]]] = [("overall", list(units))]
    if gate_name != "page_strong_auprc_min":
        return result
    language_index = REQUIRED_GROUPING_FIELDS.index("language")
    length_index = REQUIRED_GROUPING_FIELDS.index("page_length")
    languages = sorted(
        {unit.group[language_index] for unit in units},
        key=_canonical_scalar,
    )
    result.extend(
        (
            f"language={_canonical_scalar(language)}",
            [unit for unit in units if unit.group[language_index] == language],
        )
        for language in languages
    )
    result.extend(
        (
            (
                "short",
                [unit for unit in units if unit.group[length_index] == "short"],
            ),
            ("noisy", [unit for unit in units if unit.noisy]),
        )
    )
    return result


def _bootstrap_interval(
    units: Sequence[_Unit],
    *,
    metric: Metric,
    confidence: _Confidence,
    salt: str,
) -> tuple[float, float] | None:
    if not units:
        return None
    seed_material = json.dumps([confidence.seed, salt], ensure_ascii=True).encode(
        "ascii"
    )
    rng = random.Random(int.from_bytes(seed_material, "big"))
    strata: dict[tuple[object, ...], list[_Unit]] = defaultdict(list)
    stratum_indexes = tuple(
        REQUIRED_GROUPING_FIELDS.index(field)
        for field in STRATIFICATION_GROUPING_FIELDS
    )
    for unit in units:
        stratum = tuple(unit.group[index] for index in stratum_indexes)
        strata[stratum].append(unit)
    ordered = [
        sorted(strata[key], key=lambda unit: unit.unit_id)
        for key in sorted(strata, key=_canonical_group)
    ]
    estimates: list[float] = []
    for _ in range(confidence.resamples):
        sample = [
            bucket[rng.randrange(len(bucket))] for bucket in ordered for _item in bucket
        ]
        value = metric(sample)
        if value is not None and math.isfinite(value):
            estimates.append(value)
    # AUPRC is undefined for bootstrap draws containing only one class.
    # Condition its percentile interval on defined draws while requiring a
    # substantial fixed minimum so sparse evidence still fails closed.
    if len(estimates) < max(100, confidence.resamples // 10):
        return None
    estimates.sort()
    tail = (1.0 - confidence.level) / 2.0
    return _quantile(estimates, tail), _quantile(estimates, 1.0 - tail)


def _quantile(values: Sequence[float], probability: float) -> float:
    position = probability * (len(values) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    fraction = position - lower
    return values[lower] * (1.0 - fraction) + values[upper] * fraction


def _link_ranking_units(records: Sequence[Mapping[str, object]]) -> list[_Unit]:
    rankings: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for record in records:
        rankings[str(record["ranking_id"])].append(record)
    units: list[_Unit] = []
    for ranking_id in sorted(rankings):
        rows = rankings[ranking_id]
        groups = {_group(row) for row in rows}
        ks = {int(row["rank_k"]) for row in rows}
        if len(groups) != 1 or len(ks) != 1:
            raise LearningFrontierInputError(
                "dataset_split_invalid",
                f"html_link_direct ranking {ranking_id!r} must have one group and rank_k",
            )
        k = next(iter(ks))
        model = _ndcg(rows, score_field="prediction", k=k)
        baseline = _ndcg(rows, score_field="baseline_prediction", k=k)
        if model is None or baseline is None:
            continue
        units.append(
            _Unit(
                unit_id=ranking_id,
                group=next(iter(groups)),
                payload=(model - baseline, model, baseline),
            )
        )
    return units


def _ndcg(
    rows: Sequence[Mapping[str, object]],
    *,
    score_field: str,
    k: int,
) -> float | None:
    def dcg(ordered: Sequence[Mapping[str, object]]) -> float:
        return sum(
            float(row["gold_direct_value"]) / math.log2(rank + 2.0)
            for rank, row in enumerate(ordered[:k])
        )

    ideal = sorted(
        rows,
        key=lambda row: (-float(row["gold_direct_value"]), str(row["record_id"])),
    )
    ideal_dcg = dcg(ideal)
    if ideal_dcg <= 0.0:
        return None
    ranked = sorted(
        rows,
        key=lambda row: (-float(row[score_field]), str(row["record_id"])),
    )
    return dcg(ranked) / ideal_dcg


def _strong_auprc(units: Sequence[_Unit]) -> float | None:
    positives = sum(unit.payload[0] == "strong" for unit in units)
    if positives == 0 or positives == len(units):
        return None
    ordered = sorted(units, key=lambda unit: (-float(unit.payload[1]), unit.unit_id))
    found = 0
    precision_sum = 0.0
    for rank, unit in enumerate(ordered, 1):
        if unit.payload[0] == "strong":
            found += 1
            precision_sum += found / rank
    return precision_sum / positives


def _weak_error_delta(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(
        abs(float(unit.payload[2]) - float(unit.payload[0]))
        - abs(float(unit.payload[1]) - float(unit.payload[0]))
        for unit in units
    ) / len(units)


def _final_recall(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(bool(unit.payload[3]) for unit in units) / len(units)


def _normal_recall(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(bool(unit.payload[1]) for unit in units) / len(units)


def _boolean_rate(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(bool(unit.payload[0]) for unit in units) / len(units)


def _false_rate(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(not bool(unit.payload[0]) for unit in units) / len(units)


def _throughput(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    elapsed_ns = sum(int(unit.payload[1]) for unit in units)
    if elapsed_ns <= 0:
        return None
    return sum(int(unit.payload[0]) for unit in units) * 1_000_000_000 / elapsed_ns


def _absolute_error(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(
        abs(float(unit.payload[1]) - float(unit.payload[0])) for unit in units
    ) / len(units)


def _lower_bound_violation_rate(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(float(unit.payload[1]) < float(unit.payload[0]) for unit in units) / len(
        units
    )


def _lower_bound_shortfall(units: Sequence[_Unit]) -> float | None:
    if not units:
        return None
    return sum(
        max(0.0, float(unit.payload[0]) - float(unit.payload[1])) for unit in units
    ) / len(units)


def _mean_first(units: Sequence[_Unit]) -> float | None:
    return _mean_payload(units, 0)


def _mean_payload(units: Sequence[_Unit], index: int) -> float | None:
    if not units:
        return None
    return sum(float(unit.payload[index]) for unit in units) / len(units)


def _count(units: Sequence[_Unit]) -> float:
    return float(len(units))


def _bound_status(
    name: str,
    lower: float,
    upper: float,
    threshold: int | float,
) -> str:
    if name in _MIN_GATES:
        return "passed" if lower >= threshold else "failed"
    if name in _MAX_GATES:
        return "passed" if upper <= threshold else "failed"
    raise AssertionError(f"unknown gate: {name}")


def _unit(
    record: Mapping[str, object],
    *payload: object,
    noisy: bool = False,
) -> _Unit:
    return _Unit(str(record["record_id"]), _group(record), tuple(payload), noisy)


def _throughput_units(evidence: ThroughputEvidence) -> list[_Unit]:
    samples = evidence.elapsed_ns_samples
    if (
        not samples
        or len(samples) != evidence.run_spec.sample_count
        or isinstance(evidence.operation_count_per_sample, bool)
        or not isinstance(evidence.operation_count_per_sample, int)
        or evidence.operation_count_per_sample <= 0
        or any(
            isinstance(sample, bool) or not isinstance(sample, int) or sample <= 0
            for sample in samples
        )
    ):
        raise LearningFrontierInputError(
            "throughput_evidence_invalid",
            "throughput evidence must contain the fixed positive raw sample census",
        )
    group = ("runtime", "runtime", "runtime", "runtime")
    return [
        _Unit(
            unit_id=f"throughput-sample-{index:04d}",
            group=group,
            payload=(evidence.operation_count_per_sample, elapsed_ns),
        )
        for index, elapsed_ns in enumerate(samples)
    ]


def _ordered(units: Iterable[_Unit]) -> list[_Unit]:
    return sorted(units, key=lambda unit: unit.unit_id)


def _group(record: Mapping[str, object]) -> tuple[object, ...]:
    group = record["group"]
    if not isinstance(group, Mapping) or set(group) != set(REQUIRED_GROUPING_FIELDS):
        raise LearningFrontierInputError(
            "experiment_metric_records_invalid",
            "metric group must be exactly apex/template/language/page_length",
        )
    return tuple(group[field] for field in REQUIRED_GROUPING_FIELDS)


def _strict_bool(value: object, *, label: str) -> bool:
    if type(value) is not bool:
        raise LearningFrontierInputError(
            "experiment_metric_records_invalid",
            f"{label} must be boolean",
        )
    return value


def _canonical_scalar(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _canonical_group(group: tuple[object, ...]) -> str:
    return json.dumps(group, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


__all__ = ["evaluate_metrics_and_gates"]
