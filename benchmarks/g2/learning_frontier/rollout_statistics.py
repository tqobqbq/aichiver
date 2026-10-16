"""Deterministic statistics and bounded bootstrap for sealed rollout evidence."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Callable
from dataclasses import dataclass

from .dataset import LearningFrontierInputError
from .evidence_producer import EvidenceDatum, MetricEvidence
from .rollout_catalog import (
    MAX_ECE_BINS,
    MAX_RANK_K,
    ConfidencePolicy,
    MetricSpec,
    MetricThreshold,
)


MAX_BOOTSTRAP_WORK = 5_000_000


@dataclass(frozen=True, slots=True)
class MetricSeries:
    data: tuple[EvidenceDatum, ...]
    statistic: Callable[[tuple[object, ...]], float]
    work_per_resample: int
    bootstrap_statistic: Callable[[tuple[object, ...]], float | None] | None = None


def build_metric_series(
    evidence: MetricEvidence,
    spec: MetricSpec,
    threshold: MetricThreshold,
) -> MetricSeries:
    """Bind typed evidence to its catalog statistic and exact work bound."""

    name = spec.statistic
    work = len(evidence.data)
    bootstrap_statistic: Callable[[tuple[object, ...]], float | None] | None = None
    if name == "ordinal_confusion":
        statistic = _ordinal_confusion
    elif name == "auprc":
        statistic = _auprc
        bootstrap_statistic = _auprc_resample
        work = _sorting_work(len(evidence.data))
    elif name == "mae":
        statistic = _mae
    elif name == "brier":
        statistic = _brier
    elif name == "ece":
        bins = _parameter(threshold, "bins")
        statistic = lambda values: _ece(values, bins)
        work += bins
    elif name in {"recall_at_k", "ndcg_at_k"}:
        k = _parameter(threshold, "k")
        ndcg = name == "ndcg_at_k"
        statistic = lambda values: _direct_rank(values, k, ndcg=ndcg)
        work = _ranking_work(evidence.data)
    elif name == "fetch_budget":
        k = _parameter(threshold, "k")
        statistic = lambda values: _direct_budget(values, k)
        work = _ranking_work(evidence.data)
    elif name == "weak_error_delta":
        statistic = _weak_delta
    elif name == "shadow_active_delta":
        statistic = _shadow_active_delta
    elif name == "sum":
        statistic = _sum
    elif name == "maximum":
        statistic = _maximum
    elif name == "ratio":
        statistic = _ratio
    elif name == "rate":
        statistic = _rate
    elif name == "mean":
        statistic = _mean
    else:
        _error("rollout_catalog_invalid", f"unknown statistic: {name}")
    return MetricSeries(
        evidence.data,
        statistic,
        max(1, work),
        bootstrap_statistic,
    )


def stratified_interval(
    series: MetricSeries,
    policy: ConfidencePolicy,
    *,
    salt: str,
) -> tuple[float, float, float]:
    """Return point estimate and deterministic percentile-bootstrap interval."""

    data = tuple(sorted(series.data, key=lambda item: item.case_id))
    if not data:
        _error("missing_derived_metric_evidence", "metric series is empty")
    if len({item.case_id for item in data}) != len(data):
        _error("derived_metric_invalid", "metric cases must have unique identities")
    if series.work_per_resample * policy.resamples > MAX_BOOTSTRAP_WORK:
        _error(
            "bootstrap_work_exceeded",
            "metric exceeds the frozen bootstrap work bound",
        )

    estimate = series.statistic(tuple(item.value for item in data))
    if not _finite(estimate):
        _error("derived_metric_invalid", "metric estimate is non-finite")
    strata = {
        name: tuple(item for item in data if item.stratum == name)
        for name in sorted({item.stratum for item in data})
    }
    evidence = _canonical_json(
        [
            {
                "case_id": item.case_id,
                "stratum": item.stratum,
                "value": item.value,
            }
            for item in data
        ]
    )
    # Length framing preserves every seed input without an extra content identity.
    # Pass an integer: Random(str/bytes) would add its own cryptographic digest.
    parts = (str(policy.seed).encode("ascii"), salt.encode("utf-8"), evidence)
    seed = int.from_bytes(
        b"\x01" + b"".join(len(part).to_bytes(8, "big") + part for part in parts),
        "big",
    )
    rng = random.Random(seed)
    samples: list[float] = []
    bootstrap_statistic = series.bootstrap_statistic or series.statistic
    for _ in range(policy.resamples):
        values: list[object] = []
        for members in strata.values():
            values.extend(
                members[rng.randrange(len(members))].value for _ in members
            )
        sample = bootstrap_statistic(tuple(values))
        if sample is None:
            continue
        if not _finite(sample):
            _error("derived_metric_invalid", "bootstrap sample is non-finite")
        samples.append(sample)
    minimum_defined = max(100, policy.resamples // 10)
    if len(samples) < minimum_defined:
        _error(
            "derived_metric_invalid",
            "too few statistically defined bootstrap samples",
        )
    samples.sort()
    alpha = (1.0 - policy.confidence_level) / 2.0
    return estimate, _quantile(samples, alpha), _quantile(samples, 1.0 - alpha)
def inside_metric_domain(value: object, spec: MetricSpec) -> bool:
    if not _finite(value):
        return False
    number = float(value)
    return (
        (spec.domain_minimum is None or number >= spec.domain_minimum)
        and (spec.domain_maximum is None or number <= spec.domain_maximum)
    )


def _ordinal_confusion(values: tuple[object, ...]) -> float:
    pairs = tuple(_probability_pair(value) for value in values)
    return _mean(
        tuple(
            abs(math.floor(prediction * 2 + 0.5) - round(target * 2)) / 2
            for prediction, target in pairs
        )
    )


def _auprc(values: tuple[object, ...]) -> float:
    ranked = _auprc_rows(values)
    if {pair[1] for pair in ranked} != {0.0, 1.0}:
        _error("derived_metric_invalid", "AUPRC requires both binary classes")
    return _average_precision(ranked)


def _auprc_resample(values: tuple[object, ...]) -> float | None:
    """Condition the percentile bootstrap on samples where AUPRC is defined."""

    ranked = _auprc_rows(values)
    if {pair[1] for pair in ranked} != {0.0, 1.0}:
        return None
    return _average_precision(ranked)


def _auprc_rows(
    values: tuple[object, ...],
) -> list[tuple[float, float, str]]:
    ranked: list[tuple[float, float, str]] = []
    for value in values:
        prediction, target = _probability_pair(value)
        if target not in {0.0, 1.0}:
            _error("derived_metric_invalid", "AUPRC target must be binary")
        try:
            identity = value[2]  # type: ignore[index]
        except (IndexError, TypeError):
            _error("derived_metric_invalid", "AUPRC datum lacks a stable identity")
        if not isinstance(identity, str) or not identity:
            _error("derived_metric_invalid", "AUPRC identity must be text")
        ranked.append((prediction, target, identity))
    return ranked


def _average_precision(ranked: list[tuple[float, float, str]]) -> float:
    ranked.sort(key=lambda pair: (-pair[0], pair[2]))
    positives = sum(pair[1] == 1.0 for pair in ranked)
    hits = 0
    total = 0.0
    for rank, pair in enumerate(ranked, 1):
        if pair[1] == 1.0:
            hits += 1
            total += hits / rank
    return total / positives


def _mae(values: tuple[object, ...]) -> float:
    return _mean(
        tuple(abs(left - right) for left, right in map(_probability_pair, values))
    )


def _brier(values: tuple[object, ...]) -> float:
    return _mean(
        tuple((left - right) ** 2 for left, right in map(_probability_pair, values))
    )


def _ece(values: tuple[object, ...], bins: int) -> float:
    if not 2 <= bins <= MAX_ECE_BINS:
        _error("derived_metric_invalid", "ECE bins are outside the frozen bound")
    counts = [0] * bins
    predictions = [0.0] * bins
    targets = [0.0] * bins
    for value in values:
        prediction, target = _probability_pair(value)
        index = min(bins - 1, int(prediction * bins))
        counts[index] += 1
        predictions[index] += prediction
        targets[index] += target
    return sum(
        count
        / len(values)
        * abs(predictions[index] / count - targets[index] / count)
        for index, count in enumerate(counts)
        if count
    )


def _direct_rank(
    values: tuple[object, ...],
    requested_k: int,
    *,
    ndcg: bool,
) -> float:
    _rank_k(requested_k)
    observations: list[float] = []
    for group, frozen_k in values:  # type: ignore[misc]
        if frozen_k != requested_k:
            _error("derived_metric_invalid", "policy k differs from sealed ranking k")
        ranked = sorted(
            (_direct_item(item) for item in group),
            key=lambda item: (-item[1], item[0]),
        )
        binary_relevance = [float(item[2]) for item in ranked]
        positives = sum(binary_relevance)
        if positives == 0:
            _error("derived_metric_invalid", "ranking group has no high-value item")
        if not ndcg:
            observations.append(sum(binary_relevance[:requested_k]) / positives)
            continue
        relevance = [item[3] for item in ranked]
        dcg = sum(
            (2.0**value - 1.0) / math.log2(index + 2)
            for index, value in enumerate(relevance[:requested_k])
        )
        ideal = sorted(relevance, reverse=True)[:requested_k]
        idcg = sum(
            (2.0**value - 1.0) / math.log2(index + 2)
            for index, value in enumerate(ideal)
        )
        if idcg <= 0.0:
            _error("derived_metric_invalid", "NDCG group has zero ideal gain")
        observations.append(dcg / idcg)
    return _mean(tuple(observations))


def _direct_budget(values: tuple[object, ...], requested_k: int) -> float:
    _rank_k(requested_k)
    observations: list[float] = []
    for group, frozen_k in values:  # type: ignore[misc]
        if frozen_k != requested_k:
            _error("derived_metric_invalid", "policy k differs from sealed ranking k")
        ranked = sorted(
            (_direct_item(item) for item in group),
            key=lambda item: (-item[1], item[0]),
        )
        expected = min(requested_k, len(ranked))
        if expected == 0:
            _error("derived_metric_invalid", "fetch-budget group is empty")
        observations.append(
            sum(float(item[2]) for item in ranked[:expected]) / expected
        )
    return _mean(tuple(observations))


def _direct_item(value: object) -> tuple[str, float, bool, float]:
    try:
        identity, prediction, high_value, gold_value = value  # type: ignore[misc]
    except (TypeError, ValueError):
        _error("derived_metric_invalid", "direct ranking item has the wrong shape")
    if not isinstance(identity, str) or not identity or type(high_value) is not bool:
        _error("derived_metric_invalid", "direct ranking identity/relevance is invalid")
    prediction_number, gold_number = _probability_pair((prediction, gold_value))
    return identity, prediction_number, high_value, gold_number


def _weak_delta(values: tuple[object, ...]) -> float:
    observations: list[float] = []
    for value in values:
        try:
            shadow, weak, gold = value  # type: ignore[misc]
        except (TypeError, ValueError):
            _error("derived_metric_invalid", "weak-delta datum has the wrong shape")
        shadow_value, gold_value = _probability_pair((shadow, gold))
        weak_value, _ = _probability_pair((weak, gold))
        observations.append(
            abs(weak_value - gold_value) - abs(shadow_value - gold_value)
        )
    return _mean(tuple(observations))


def _shadow_active_delta(values: tuple[object, ...]) -> float:
    return _mean(
        tuple(right - left for left, right in map(_probability_pair, values))
    )


def _mean(values: tuple[object, ...]) -> float:
    numbers = tuple(_finite_number(value) for value in values)
    if not numbers:
        _error("missing_derived_metric_evidence", "metric series is empty")
    return sum(numbers) / len(numbers)


def _sum(values: tuple[object, ...]) -> float:
    numbers = tuple(_nonnegative_number(value) for value in values)
    return float(sum(numbers))


def _maximum(values: tuple[object, ...]) -> float:
    if not values:
        _error("missing_derived_metric_evidence", "metric series is empty")
    return max(_nonnegative_number(value) for value in values)


def _ratio(values: tuple[object, ...]) -> float:
    pairs = tuple(_nonnegative_pair(value) for value in values)
    numerator = sum(value[0] for value in pairs)
    denominator = sum(value[1] for value in pairs)
    if denominator <= 0:
        _error("derived_metric_invalid", "derived ratio denominator must be positive")
    return float(numerator / denominator)


def _rate(values: tuple[object, ...]) -> float:
    pairs = tuple(_nonnegative_pair(value) for value in values)
    if any(numerator > denominator for numerator, denominator in pairs):
        _error("derived_metric_invalid", "rate numerator exceeds denominator")
    return _ratio(values)


def _probability_pair(value: object) -> tuple[float, float]:
    try:
        left, right = value[0], value[1]  # type: ignore[index]
    except (IndexError, TypeError):
        _error("derived_metric_invalid", "probability datum has the wrong shape")
    numbers = _finite_number(left), _finite_number(right)
    if any(number < 0.0 or number > 1.0 for number in numbers):
        _error("derived_metric_invalid", "probability datum is outside 0..1")
    return numbers


def _nonnegative_pair(value: object) -> tuple[float, float]:
    try:
        left, right = value[0], value[1]  # type: ignore[index]
    except (IndexError, TypeError):
        _error("derived_metric_invalid", "ratio datum has the wrong shape")
    return _nonnegative_number(left), _nonnegative_number(right)


def _finite_number(value: object) -> float:
    if not _finite(value):
        _error("derived_metric_invalid", "metric datum must be finite")
    return float(value)


def _nonnegative_number(value: object) -> float:
    number = _finite_number(value)
    if number < 0.0:
        _error("derived_metric_invalid", "metric datum must be nonnegative")
    return number


def _ranking_work(data: tuple[EvidenceDatum, ...]) -> int:
    work = 0
    for datum in data:
        try:
            group, _frozen_k = datum.value  # type: ignore[misc]
            size = len(group)
        except (TypeError, ValueError):
            _error("derived_metric_invalid", "ranking datum has the wrong shape")
        work += _sorting_work(size)
    return work


def _sorting_work(size: int) -> int:
    return max(1, size * max(1, math.ceil(math.log2(size + 1))))


def _parameter(threshold: MetricThreshold, name: str) -> int:
    value = threshold.metric_parameter
    if type(value) is not int:
        _error("rollout_policy_invalid", f"{name} metric parameter is required")
    return value


def _rank_k(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_RANK_K:
        _error("derived_metric_invalid", "ranking k is outside the frozen bound")


def _quantile(values: list[float], probability: float) -> float:
    index = max(0, math.ceil(probability * len(values)) - 1)
    return values[min(len(values) - 1, index)]


def _finite(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "MetricSeries",
    "build_metric_series",
    "inside_metric_domain",
    "stratified_interval",
]
