from __future__ import annotations

from collections import Counter
from typing import Any

from webarchiver.db.enums import TopicPageLabel


def drift_profile(
    rows: list[tuple[Any, Any, Any]],
    *,
    limit: int,
) -> dict[str, object]:
    examples = []
    for label, _url, state in rows:
        example = _calibration_example(label, state)
        if example is not None:
            examples.append(example)
    label_counts = Counter(_label_value(getattr(label, "label", None)) for label, _url, _state in rows)
    positive_count = sum(1 for item in examples if item["positive_label"])
    negative_count = len(examples) - positive_count
    calibration = _calibration_summary(examples)
    return {
        "profile": "evidently-river-inspired-topic-calibration-drift-profile-v1",
        "source": "topic_page_labels_joined_to_frontier_state",
        "limit": limit,
        "counts": {
            "input_labels": len(rows),
            "profiled_labels": len(examples),
            "unprofiled_labels": len(rows) - len(examples),
            "positive_labels": positive_count,
            "negative_labels": negative_count,
        },
        "label_counts": {
            "strong": int(label_counts.get("strong", 0)),
            "weak": int(label_counts.get("weak", 0)),
            "irrelevant": int(label_counts.get("irrelevant", 0)),
        },
        "scorer_version_counts": dict(sorted(Counter(str(item["scorer_version"]) for item in examples).items())),
        "score_buckets": _score_buckets(examples),
        "calibration": calibration,
        "window_drift": _window_drift(examples),
        "drift_flags": _drift_flags(examples, calibration),
        "limitations": [
            "compact_profile_only",
            "recent_labels_only",
            "not_full_feature_store",
            "not_time_based_backtest",
            "raw_urls_not_returned",
        ],
    }


def _label_value(label: object) -> str:
    if isinstance(label, TopicPageLabel):
        return label.value
    return str(label or "").strip().lower()


def _calibration_example(label: Any, state: Any | None) -> dict[str, object] | None:
    if state is None:
        return None
    label_value = _label_value(getattr(label, "label", None))
    if label_value not in {"strong", "weak", "irrelevant"}:
        return None
    score = max(0, min(100, _int_or_default(getattr(state, "topic_score", 0), 0)))
    breakdown = getattr(state, "score_breakdown_json", None)
    scorer_version = None
    if isinstance(breakdown, dict):
        scorer_version = breakdown.get("scorer_version")
    return {
        "label": label_value,
        "positive_label": label_value in {"strong", "weak"},
        "topic_score": score,
        "predicted_positive": score >= 50,
        "scorer_version": str(scorer_version or "unknown"),
    }


def _calibration_summary(examples: list[dict[str, object]]) -> dict[str, object]:
    true_positive = sum(1 for item in examples if item["positive_label"] and item["predicted_positive"])
    false_positive = sum(1 for item in examples if not item["positive_label"] and item["predicted_positive"])
    true_negative = sum(1 for item in examples if not item["positive_label"] and not item["predicted_positive"])
    false_negative = sum(1 for item in examples if item["positive_label"] and not item["predicted_positive"])
    return {
        "positive_threshold": 50,
        "positive_labels": ["strong", "weak"],
        "negative_labels": ["irrelevant"],
        "confusion": {
            "true_positive": true_positive,
            "false_positive": false_positive,
            "true_negative": true_negative,
            "false_negative": false_negative,
        },
        "precision": round(_rate(true_positive, true_positive + false_positive), 3),
        "recall": round(_rate(true_positive, true_positive + false_negative), 3),
        "false_positive_rate": round(_rate(false_positive, false_positive + true_negative), 3),
    }


def _score_buckets(examples: list[dict[str, object]]) -> dict[str, dict[str, int]]:
    buckets = {
        "0-19": {"strong": 0, "weak": 0, "irrelevant": 0},
        "20-49": {"strong": 0, "weak": 0, "irrelevant": 0},
        "50-79": {"strong": 0, "weak": 0, "irrelevant": 0},
        "80-100": {"strong": 0, "weak": 0, "irrelevant": 0},
    }
    for item in examples:
        score = int(item["topic_score"])
        if score < 20:
            bucket = "0-19"
        elif score < 50:
            bucket = "20-49"
        elif score < 80:
            bucket = "50-79"
        else:
            bucket = "80-100"
        label = str(item["label"])
        buckets[bucket][label] += 1
    return buckets


def _window_drift(examples: list[dict[str, object]]) -> dict[str, object]:
    midpoint = len(examples) // 2
    current = examples[:midpoint]
    reference = examples[midpoint:]
    current_score = _mean([int(item["topic_score"]) for item in current])
    reference_score = _mean([int(item["topic_score"]) for item in reference])
    current_positive_rate = _rate(
        sum(1 for item in current if item["positive_label"]),
        len(current),
    )
    reference_positive_rate = _rate(
        sum(1 for item in reference if item["positive_label"]),
        len(reference),
    )
    return {
        "comparison": "recent_half_vs_older_half",
        "current_window": {
            "label_count": len(current),
            "mean_topic_score": current_score,
            "positive_label_rate": current_positive_rate,
        },
        "reference_window": {
            "label_count": len(reference),
            "mean_topic_score": reference_score,
            "positive_label_rate": reference_positive_rate,
        },
        "mean_topic_score_delta": round(current_score - reference_score, 4),
        "positive_label_rate_delta": round(current_positive_rate - reference_positive_rate, 4),
    }


def _drift_flags(examples: list[dict[str, object]], calibration: dict[str, object]) -> list[str]:
    flags: list[str] = []
    if len(examples) < 4:
        flags.append("insufficient_profiled_labels")
    confusion = calibration.get("confusion") if isinstance(calibration, dict) else {}
    if isinstance(confusion, dict) and int(confusion.get("false_positive") or 0) > int(confusion.get("true_positive") or 0):
        flags.append("false_positive_pressure")
    drift = _window_drift(examples)
    if abs(float(drift["mean_topic_score_delta"])) >= 20:
        flags.append("mean_score_shift")
    if abs(float(drift["positive_label_rate_delta"])) >= 0.25:
        flags.append("label_mix_shift")
    return flags


def _rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _mean(values: list[int]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 4)


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
