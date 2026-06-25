from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicScorerVersion
from webarchiver.scoring.topic_link_scorer import TopicScorerParameters
from webarchiver.scoring.topic_scorer_versions import scorer_parameters_to_json

MINIMUM_EXAMPLES = 4
THRESHOLD_DELTA_LIMIT = 20
WEIGHT_DELTA_LIMIT = 30


def training_snapshot(
    examples: list[dict[str, object]],
    *,
    limit: int,
    scorer_version: str,
) -> dict[str, object]:
    label_counts = Counter(str(example["label"]) for example in examples)
    return {
        "limit": limit,
        "scorer_version": scorer_version,
        "example_count": len(examples),
        "label_counts": dict(sorted(label_counts.items())),
        "examples": examples,
    }


def candidate_parameters(
    examples: list[dict[str, object]],
    *,
    base_scorer_version: str,
    base_parameters: TopicScorerParameters,
) -> dict[str, object]:
    parameters = scorer_parameters_to_json(base_parameters)
    parameters["version"] = base_scorer_version
    thresholds = dict(parameters["thresholds"])
    strong_scores = [topic_score(example) for example in examples if example["label"] == TopicPageLabel.STRONG.value]
    weak_scores = [topic_score(example) for example in examples if example["label"] == TopicPageLabel.WEAK.value]

    if strong_scores:
        thresholds["strong"] = max(40, min(int(thresholds["strong"]), min(strong_scores)))
    if weak_scores:
        thresholds["weak"] = max(20, min(int(thresholds["weak"]), min(weak_scores)))

    parameters["thresholds"] = thresholds
    return parameters


def evaluation_report(
    examples: list[dict[str, object]],
    *,
    base_parameters: TopicScorerParameters,
    candidate_parameters: dict[str, object],
    candidate_version: str,
    base_scorer_version: str,
) -> dict[str, object]:
    thresholds = candidate_parameters["thresholds"]
    baseline_thresholds = base_parameters.thresholds
    baseline_weak_threshold = int(baseline_thresholds["weak"])
    candidate_weak_threshold = int(thresholds["weak"])
    candidate_strong_threshold = int(thresholds["strong"])
    label_counts = Counter(str(example["label"]) for example in examples)
    irrelevant_examples = [example for example in examples if example["label"] == TopicPageLabel.IRRELEVANT.value]
    positive_examples = [
        example
        for example in examples
        if example["label"] in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value}
    ]
    strong_examples = [example for example in examples if example["label"] == TopicPageLabel.STRONG.value]
    positive_passes = [example for example in positive_examples if topic_score(example) >= candidate_weak_threshold]
    strong_false_negatives = [
        example for example in strong_examples if topic_score(example) < candidate_strong_threshold
    ]
    baseline_false_positives = [
        example for example in irrelevant_examples if topic_score(example) >= baseline_weak_threshold
    ]
    candidate_false_positives = [
        example for example in irrelevant_examples if topic_score(example) >= candidate_weak_threshold
    ]
    feature_log = feature_log_summary(examples)
    parameter_drift = parameter_drift_report(
        base_thresholds=baseline_thresholds,
        candidate_thresholds=thresholds,
        base_weights=base_parameters.weights,
        candidate_weights=candidate_parameters["weights"],
    )
    return {
        "candidate_scorer_version": candidate_version,
        "base_scorer_version": base_scorer_version,
        "example_count": len(examples),
        "label_counts": dict(sorted(label_counts.items())),
        "irrelevant_example_count": len(irrelevant_examples),
        "positive_example_count": len(positive_examples),
        "positive_pass_count": len(positive_passes),
        "strong_false_negative_count": len(strong_false_negatives),
        "average_topic_hit_score_by_label": {
            label: average(topic_score(example) for example in examples if example["label"] == label)
            for label in sorted(label_counts)
        },
        "baseline_false_positive_count": len(baseline_false_positives),
        "candidate_false_positive_count": len(candidate_false_positives),
        "false_positive_count": len(candidate_false_positives),
        "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
        "feature_log_coverage_count": feature_log["feature_log_coverage_count"],
        "feature_log_coverage_rate": feature_log["feature_log_coverage_rate"],
        "matched_signal_counts": feature_log["matched_signal_counts"],
        "trap_feature_count": feature_log["trap_feature_count"],
        "parameter_drift": parameter_drift,
        "training_validation_split": training_validation_split_report(
            examples,
            baseline_weak_threshold=baseline_weak_threshold,
            candidate_weak_threshold=candidate_weak_threshold,
            candidate_strong_threshold=candidate_strong_threshold,
        ),
        "thresholds": dict(thresholds),
        "weights": dict(candidate_parameters["weights"]),
    }


def activation_decision(
    report: dict[str, object],
    *,
    auto_activate: bool,
    minimum_examples: int = MINIMUM_EXAMPLES,
) -> dict[str, object]:
    example_count = int(report["example_count"])
    base = {"minimum_examples": minimum_examples, "example_count": example_count}
    if example_count < minimum_examples:
        return {"activated": False, "reason": "too_few_examples", **base}
    if not auto_activate:
        return {"activated": False, "reason": "auto_activation_disabled", **base}
    if int(report.get("irrelevant_example_count") or 0) == 0:
        return {"activated": False, "reason": "missing_irrelevant_examples", **base}
    if int(report.get("positive_example_count") or 0) == 0:
        return {"activated": False, "reason": "missing_positive_examples", **base}
    if int(report.get("positive_pass_count") or 0) == 0:
        return {"activated": False, "reason": "missing_positive_signal", **base}
    if report["false_positive_regression"]:
        return {"activated": False, "reason": "false_positive_regression", **base}
    parameter_drift = report.get("parameter_drift")
    if isinstance(parameter_drift, dict) and parameter_drift_too_large(parameter_drift):
        return {
            "activated": False,
            "reason": "parameter_drift_too_large",
            "parameter_drift": parameter_drift,
            **base,
        }
    return {"activated": True, "reason": "thresholds_passed", **base}


def candidate_version(base_scorer_version: str, *, now: datetime) -> str:
    suffix = now.strftime("%Y%m%d%H%M%S%f")
    if base_scorer_version.startswith("topic-link-rule-v"):
        return f"{base_scorer_version}-learned-{suffix}"
    return f"topic-link-rule-v1-learned-{suffix}"


def serialize_scorer_version(scorer: TopicScorerVersion) -> dict[str, object]:
    report = scorer.evaluation_report_json or {}
    return {
        "id": scorer.id,
        "version": scorer.version,
        "status": scorer.status,
        "base_version": scorer.base_version,
        "scorer_kind": scorer.scorer_kind,
        "weights": scorer.weights_json,
        "thresholds": scorer.thresholds_json,
        "evaluation_report": report,
        "model_ops_summary": model_ops_summary(scorer, report),
        "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
        "metadata": scorer.metadata_json or {},
    }


def serialize_scorer_training_result(
    scorer: TopicScorerVersion,
    *,
    training_snapshot: dict[str, object],
    auto_activation_decision: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": "topic-scorer-training-result-v1",
        "status": scorer.status,
        "scorer_version_id": scorer.id,
        "candidate_scorer_version": scorer.version,
        "base_scorer_version": scorer.base_version,
        "training_snapshot": training_snapshot,
        "evaluation_report": scorer.evaluation_report_json or {},
        "auto_activation_decision": auto_activation_decision,
        "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
    }


def training_validation_split_report(
    examples: list[dict[str, object]],
    *,
    baseline_weak_threshold: int,
    candidate_weak_threshold: int,
    candidate_strong_threshold: int,
) -> dict[str, object]:
    train_examples, validation_examples = split_examples_by_validation_bucket(examples)
    return {
        "profile": "topic-learning-deterministic-holdout-v1",
        "split_key": "url_id_modulo_5",
        "validation_bucket_count": 1,
        "validation_bucket_values": [0],
        "train_example_count": len(train_examples),
        "validation_example_count": len(validation_examples),
        "train_label_counts": label_counts(train_examples),
        "validation_label_counts": label_counts(validation_examples),
        "validation_metrics": evaluation_metrics_for_examples(
            validation_examples,
            baseline_weak_threshold=baseline_weak_threshold,
            candidate_weak_threshold=candidate_weak_threshold,
            candidate_strong_threshold=candidate_strong_threshold,
        ),
        "limitations": [
            "deterministic_url_id_holdout_only",
            "not_time_based_backtest",
            "not_online_ab_test",
        ],
    }


def split_examples_by_validation_bucket(
    examples: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    train_examples: list[dict[str, object]] = []
    validation_examples: list[dict[str, object]] = []
    for example in examples:
        url_id = example_url_id(example)
        if url_id is not None and url_id % 5 == 0:
            validation_examples.append(example)
        else:
            train_examples.append(example)
    return train_examples, validation_examples


def evaluation_metrics_for_examples(
    examples: list[dict[str, object]],
    *,
    baseline_weak_threshold: int,
    candidate_weak_threshold: int,
    candidate_strong_threshold: int,
) -> dict[str, object]:
    irrelevant_examples = [example for example in examples if example["label"] == TopicPageLabel.IRRELEVANT.value]
    positive_examples = [
        example
        for example in examples
        if example["label"] in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value}
    ]
    strong_examples = [example for example in examples if example["label"] == TopicPageLabel.STRONG.value]
    positive_passes = [example for example in positive_examples if topic_score(example) >= candidate_weak_threshold]
    strong_false_negatives = [
        example for example in strong_examples if topic_score(example) < candidate_strong_threshold
    ]
    baseline_false_positives = [
        example for example in irrelevant_examples if topic_score(example) >= baseline_weak_threshold
    ]
    candidate_false_positives = [
        example for example in irrelevant_examples if topic_score(example) >= candidate_weak_threshold
    ]
    return {
        "example_count": len(examples),
        "irrelevant_example_count": len(irrelevant_examples),
        "positive_example_count": len(positive_examples),
        "positive_pass_count": len(positive_passes),
        "strong_false_negative_count": len(strong_false_negatives),
        "baseline_false_positive_count": len(baseline_false_positives),
        "candidate_false_positive_count": len(candidate_false_positives),
        "false_positive_count": len(candidate_false_positives),
        "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
    }


def feature_log_summary(examples: list[dict[str, object]]) -> dict[str, object]:
    feature_log_coverage_count = 0
    matched_signal_counts: dict[str, int] = {}
    trap_feature_count = 0
    for example in examples:
        features = example.get("features")
        if not isinstance(features, dict):
            continue
        feature_log = features.get("feature_log")
        if not isinstance(feature_log, dict):
            continue
        feature_log_coverage_count += 1
        if bool(feature_log.get("looks_like_trap")):
            trap_feature_count += 1
        matched_signals = feature_log.get("matched_signals")
        if isinstance(matched_signals, list):
            for signal in matched_signals:
                if isinstance(signal, str) and signal:
                    matched_signal_counts[signal] = matched_signal_counts.get(signal, 0) + 1

    return {
        "feature_log_coverage_count": feature_log_coverage_count,
        "feature_log_coverage_rate": round(feature_log_coverage_count / len(examples), 2) if examples else 0.0,
        "matched_signal_counts": dict(sorted(matched_signal_counts.items())),
        "trap_feature_count": trap_feature_count,
    }


def model_ops_summary(scorer: TopicScorerVersion, report: dict[str, object]) -> dict[str, object]:
    activation = report.get("activation_decision")
    if not isinstance(activation, dict):
        metadata = scorer.metadata_json if isinstance(scorer.metadata_json, dict) else {}
        activation = metadata.get("auto_activation_decision") if isinstance(metadata.get("auto_activation_decision"), dict) else {}

    parameter_drift = report.get("parameter_drift")
    parameter_drift_summary = (
        {
            "max_threshold_delta": parameter_drift.get("max_threshold_delta"),
            "max_weight_delta": parameter_drift.get("max_weight_delta"),
            "too_large": bool(parameter_drift.get("too_large")),
        }
        if isinstance(parameter_drift, dict)
        else {}
    )
    feature_log_coverage_rate = float(report.get("feature_log_coverage_rate") or 0.0)
    summary: dict[str, object] = {
        "status": scorer.status,
        "base_version": scorer.base_version,
        "example_count": int(report.get("example_count") or 0),
        "activation": {
            "activated": bool(activation.get("activated")),
            "reason": activation.get("reason"),
        },
        "false_positive_regression": bool(report.get("false_positive_regression")),
        "feature_log_coverage_rate": feature_log_coverage_rate,
        "feature_log_coverage_status": feature_log_coverage_status(feature_log_coverage_rate),
        "trap_feature_count": int(report.get("trap_feature_count") or 0),
        "parameter_drift": parameter_drift_summary,
    }
    validation_holdout = validation_holdout_summary(report)
    if validation_holdout is not None:
        summary["validation_holdout"] = validation_holdout
    return summary


def validation_holdout_summary(report: dict[str, object]) -> dict[str, object] | None:
    split = report.get("training_validation_split")
    if not isinstance(split, dict):
        return None
    metrics = split.get("validation_metrics")
    if not isinstance(metrics, dict):
        metrics = {}
    return {
        "profile": split.get("profile"),
        "status": "available",
        "validation_example_count": int(split.get("validation_example_count") or 0),
        "validation_label_counts": split.get("validation_label_counts")
        if isinstance(split.get("validation_label_counts"), dict)
        else {},
        "positive_pass_count": int(metrics.get("positive_pass_count") or 0),
        "false_positive_regression": bool(metrics.get("false_positive_regression")),
    }


def parameter_drift_report(
    *,
    base_thresholds: dict[str, int],
    candidate_thresholds: dict[str, object],
    base_weights: dict[str, int],
    candidate_weights: dict[str, object],
) -> dict[str, object]:
    threshold_deltas = parameter_deltas(base_thresholds, candidate_thresholds)
    weight_deltas = parameter_deltas(base_weights, candidate_weights)
    return {
        "threshold_deltas": threshold_deltas,
        "weight_deltas": weight_deltas,
        "max_threshold_delta": max(threshold_deltas.values(), default=0),
        "max_weight_delta": max(weight_deltas.values(), default=0),
        "threshold_delta_limit": THRESHOLD_DELTA_LIMIT,
        "weight_delta_limit": WEIGHT_DELTA_LIMIT,
    }


def parameter_deltas(base_values: dict[str, int], candidate_values: dict[str, object]) -> dict[str, int]:
    keys = sorted(set(base_values) | set(candidate_values))
    return {
        key: abs(int(candidate_values.get(key, base_values.get(key, 0))) - int(base_values.get(key, 0)))
        for key in keys
    }


def parameter_drift_too_large(parameter_drift: dict[str, object]) -> bool:
    max_threshold_delta = int(parameter_drift.get("max_threshold_delta") or 0)
    max_weight_delta = int(parameter_drift.get("max_weight_delta") or 0)
    threshold_limit = int(parameter_drift.get("threshold_delta_limit") or THRESHOLD_DELTA_LIMIT)
    weight_limit = int(parameter_drift.get("weight_delta_limit") or WEIGHT_DELTA_LIMIT)
    return max_threshold_delta > threshold_limit or max_weight_delta > weight_limit


def topic_score(example: dict[str, object]) -> int:
    features = example.get("features")
    if not isinstance(features, dict):
        return 0
    return int(features.get("topic_hit_score") or 0)


def example_url_id(example: dict[str, object]) -> int | None:
    try:
        url_id = int(example.get("url_id") or 0)
    except (TypeError, ValueError):
        return None
    return url_id if url_id > 0 else None


def label_counts(examples: list[dict[str, object]]) -> dict[str, int]:
    counts = Counter(str(example["label"]) for example in examples)
    return dict(sorted(counts.items()))


def average(values: Any) -> int:
    items = list(values)
    if not items:
        return 0
    return int(round(sum(items) / len(items)))


def feature_log_coverage_status(coverage_rate: float) -> str:
    if coverage_rate >= 1:
        return "complete"
    if coverage_rate > 0:
        return "partial"
    return "missing"


__all__ = [
    "MINIMUM_EXAMPLES",
    "THRESHOLD_DELTA_LIMIT",
    "WEIGHT_DELTA_LIMIT",
    "activation_decision",
    "candidate_parameters",
    "candidate_version",
    "evaluation_report",
    "feature_log_summary",
    "model_ops_summary",
    "serialize_scorer_training_result",
    "serialize_scorer_version",
    "training_snapshot",
]
