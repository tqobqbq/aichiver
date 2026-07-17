"""Dependency-free metrics used by the G2 WebKB replay benchmark."""

from __future__ import annotations

from math import log2, sqrt
from statistics import mean
from typing import Iterable, Sequence


def classification_metrics(
    labels: Sequence[int | bool],
    scores: Sequence[float],
    *,
    threshold: float = 50.0,
    thresholds: Iterable[float] = (20.0, 35.0, 50.0, 70.0),
) -> dict[str, object]:
    """Return ranking, threshold, calibration, and distribution metrics.

    Scores are expected on the WebArchiver 0--100 scale.  The implementation
    intentionally has no sklearn dependency so a benchmark report can be
    reproduced in the minimal production environment.
    """

    if len(labels) != len(scores):
        raise ValueError("labels and scores must have the same length")
    binary = [1 if bool(label) else 0 for label in labels]
    numeric = [float(score) for score in scores]
    positives = sum(binary)
    negatives = len(binary) - positives
    result: dict[str, object] = {
        "count": len(binary),
        "positive_count": positives,
        "negative_count": negatives,
        "prevalence": positives / len(binary) if binary else 0.0,
        "roc_auc": _roc_auc(binary, numeric),
        "average_precision": _average_precision(binary, numeric),
        "brier": _brier(binary, numeric),
        "ece_10": _expected_calibration_error(binary, numeric, bins=10),
        "score_mean": mean(numeric) if numeric else 0.0,
        "positive_score_mean": _mean_selected(numeric, binary, 1),
        "negative_score_mean": _mean_selected(numeric, binary, 0),
        "score_quantiles": _quantiles(numeric),
        "threshold": _threshold_metrics(binary, numeric, threshold),
        "thresholds": {
            str(float(value)): _threshold_metrics(binary, numeric, float(value))
            for value in thresholds
        },
    }
    return result


def ranking_metrics(
    labels: Sequence[int | bool],
    scores: Sequence[float],
    *,
    ks: Iterable[int] = (1, 5, 10, 20, 50),
) -> dict[str, object]:
    """Evaluate a scored candidate list at multiple retrieval cutoffs."""

    if len(labels) != len(scores):
        raise ValueError("labels and scores must have the same length")
    binary = [1 if bool(label) else 0 for label in labels]
    order = sorted(range(len(binary)), key=lambda index: (-float(scores[index]), index))
    ranked = [binary[index] for index in order]
    positive_count = sum(binary)
    result: dict[str, object] = {
        "count": len(binary),
        "positive_count": positive_count,
        "mrr": _mrr(ranked),
    }
    for raw_k in ks:
        k = max(0, int(raw_k))
        key = str(k)
        top = ranked[:k]
        hits = sum(top)
        result[f"precision_at_{key}"] = hits / k if k else 0.0
        result[f"recall_at_{key}"] = hits / positive_count if positive_count else 0.0
        result[f"ndcg_at_{key}"] = _ndcg(top, min(k, positive_count)) if k else 0.0
        result[f"hits_at_{key}"] = hits
    return result


def aggregate_reports(reports: Sequence[dict[str, object]]) -> dict[str, object]:
    """Aggregate scalar metrics across leave-one-university-out folds."""

    if not reports:
        return {"fold_count": 0, "numeric": {}}
    numeric: dict[str, list[float]] = {}
    for report in reports:
        _collect_numeric(report, numeric)
    summary: dict[str, object] = {"fold_count": len(reports), "numeric": {}}
    for key, values in sorted(numeric.items()):
        if not values:
            continue
        avg = sum(values) / len(values)
        variance = sum((value - avg) ** 2 for value in values) / len(values)
        summary["numeric"][key] = {
            "mean": round(avg, 8),
            "std": round(sqrt(variance), 8),
            "min": round(min(values), 8),
            "max": round(max(values), 8),
            "count": len(values),
        }
    return summary


def _collect_numeric(value: object, output: dict[str, list[float]], prefix: str = "") -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        output.setdefault(prefix.rstrip("."), []).append(float(value))
        return
    if isinstance(value, dict):
        for key, child in value.items():
            child_prefix = f"{prefix}{key}."
            _collect_numeric(child, output, child_prefix)


def _threshold_metrics(labels: Sequence[int], scores: Sequence[float], threshold: float) -> dict[str, object]:
    predicted = [1 if score >= threshold else 0 for score in scores]
    tp = sum(label == 1 and pred == 1 for label, pred in zip(labels, predicted))
    fp = sum(label == 0 and pred == 1 for label, pred in zip(labels, predicted))
    tn = sum(label == 0 and pred == 0 for label, pred in zip(labels, predicted))
    fn = sum(label == 1 and pred == 0 for label, pred in zip(labels, predicted))
    precision = _divide(tp, tp + fp)
    recall = _divide(tp, tp + fn)
    specificity = _divide(tn, tn + fp)
    f1 = _divide(2 * precision * recall, precision + recall)
    return {
        "threshold": threshold,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "specificity": specificity,
        "accuracy": _divide(tp + tn, len(labels)),
        "balanced_accuracy": (recall + specificity) / 2.0,
        "predicted_positive_rate": sum(predicted) / len(predicted) if predicted else 0.0,
    }


def _roc_auc(labels: Sequence[int], scores: Sequence[float]) -> float | None:
    positives = sum(labels)
    negatives = len(labels) - positives
    if not positives or not negatives:
        return None
    # Mann-Whitney U with average ranks for ties.
    ranked = sorted(enumerate(scores), key=lambda item: (item[1], item[0]))
    rank_sum = 0.0
    position = 0
    while position < len(ranked):
        end = position + 1
        while end < len(ranked) and ranked[end][1] == ranked[position][1]:
            end += 1
        average_rank = (position + 1 + end) / 2.0
        rank_sum += sum(average_rank for index, _score in ranked[position:end] if labels[index] == 1)
        position = end
    u = rank_sum - positives * (positives + 1) / 2.0
    return u / (positives * negatives)


def _average_precision(labels: Sequence[int], scores: Sequence[float]) -> float | None:
    positive_count = sum(labels)
    if not positive_count:
        return None
    order = sorted(range(len(labels)), key=lambda index: (-scores[index], index))
    hits = 0
    total = 0.0
    for rank, index in enumerate(order, start=1):
        if labels[index]:
            hits += 1
            total += hits / rank
    return total / positive_count


def _brier(labels: Sequence[int], scores: Sequence[float]) -> float:
    return sum(((score / 100.0) - label) ** 2 for label, score in zip(labels, scores)) / len(labels) if labels else 0.0


def _expected_calibration_error(labels: Sequence[int], scores: Sequence[float], *, bins: int) -> float:
    if not labels:
        return 0.0
    buckets: list[list[tuple[int, float]]] = [[] for _ in range(bins)]
    for label, score in zip(labels, scores):
        probability = max(0.0, min(1.0, score / 100.0))
        index = min(bins - 1, int(probability * bins))
        buckets[index].append((label, probability))
    total = float(len(labels))
    return sum(
        abs(sum(label for label, _ in bucket) / len(bucket) - sum(prob for _, prob in bucket) / len(bucket))
        * len(bucket)
        / total
        for bucket in buckets
        if bucket
    )


def _mean_selected(values: Sequence[float], labels: Sequence[int], selected: int) -> float | None:
    chosen = [value for value, label in zip(values, labels) if label == selected]
    return sum(chosen) / len(chosen) if chosen else None


def _quantiles(values: Sequence[float]) -> dict[str, float | None]:
    if not values:
        return {"p05": None, "p25": None, "p50": None, "p75": None, "p95": None}
    ordered = sorted(values)
    return {key: round(_percentile(ordered, fraction), 8) for key, fraction in (("p05", 0.05), ("p25", 0.25), ("p50", 0.5), ("p75", 0.75), ("p95", 0.95))}


def _percentile(values: Sequence[float], fraction: float) -> float:
    if len(values) == 1:
        return float(values[0])
    position = fraction * (len(values) - 1)
    low = int(position)
    high = min(len(values) - 1, low + 1)
    weight = position - low
    return values[low] * (1.0 - weight) + values[high] * weight


def _mrr(ranked: Sequence[int]) -> float:
    for index, label in enumerate(ranked, start=1):
        if label:
            return 1.0 / index
    return 0.0


def _ndcg(ranked: Sequence[int], ideal_positive_count: int) -> float:
    if not ranked or not ideal_positive_count:
        return 0.0
    dcg = sum(label / log2(index + 2) for index, label in enumerate(ranked))
    ideal = sum(1.0 / log2(index + 2) for index in range(ideal_positive_count))
    return dcg / ideal if ideal else 0.0


def _divide(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


__all__ = ["aggregate_reports", "classification_metrics", "ranking_metrics"]
