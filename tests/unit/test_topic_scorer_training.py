from __future__ import annotations

from datetime import UTC, datetime

from webarchiver.application import topic_scorer_training
from webarchiver.db.models import TopicScorerVersion
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS


def test_evaluation_report_activation_and_model_ops_summary() -> None:
    examples = [
        _example(1, "strong", 82, feature_log={"matched_signals": ["anchor"], "looks_like_trap": False}),
        _example(2, "weak", 48, feature_log={"matched_signals": ["url"], "looks_like_trap": False}),
        _example(3, "irrelevant", 10),
        _example(5, "irrelevant", 20),
    ]
    candidate_parameters = topic_scorer_training.candidate_parameters(
        examples,
        base_scorer_version=DEFAULT_TOPIC_SCORER_PARAMETERS.version,
        base_parameters=DEFAULT_TOPIC_SCORER_PARAMETERS,
    )

    report = topic_scorer_training.evaluation_report(
        examples,
        base_parameters=DEFAULT_TOPIC_SCORER_PARAMETERS,
        candidate_parameters=candidate_parameters,
        candidate_version="topic-link-rule-v1-learned-test",
        base_scorer_version=DEFAULT_TOPIC_SCORER_PARAMETERS.version,
    )
    decision = topic_scorer_training.activation_decision(report, auto_activate=True)
    report["activation_decision"] = decision
    scorer = TopicScorerVersion(
        id=9,
        version="topic-link-rule-v1-learned-test",
        status="active",
        base_version=DEFAULT_TOPIC_SCORER_PARAMETERS.version,
        scorer_kind="rule_weighted_topic_link",
        weights_json=candidate_parameters["weights"],
        thresholds_json=candidate_parameters["thresholds"],
        evaluation_report_json=report,
        activated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    assert candidate_parameters["thresholds"]["strong"] == 70
    assert candidate_parameters["thresholds"]["weak"] == 35
    assert report["label_counts"] == {"irrelevant": 2, "strong": 1, "weak": 1}
    assert report["feature_log_coverage_count"] == 2
    assert report["training_validation_split"]["validation_example_count"] == 1
    assert decision["activated"] is True
    assert decision["reason"] == "thresholds_passed"
    serialized = topic_scorer_training.serialize_scorer_version(scorer)
    assert serialized["model_ops_summary"]["activation"] == {
        "activated": True,
        "reason": "thresholds_passed",
    }
    assert serialized["model_ops_summary"]["validation_holdout"]["validation_example_count"] == 1


def test_activation_rejects_false_positive_regression() -> None:
    report = {
        "example_count": 4,
        "irrelevant_example_count": 1,
        "positive_example_count": 3,
        "positive_pass_count": 3,
        "false_positive_regression": True,
    }

    assert topic_scorer_training.activation_decision(report, auto_activate=True)["reason"] == "false_positive_regression"


def _example(
    url_id: int,
    label: str,
    topic_score: int,
    *,
    feature_log: dict[str, object] | None = None,
) -> dict[str, object]:
    features: dict[str, object] = {"topic_hit_score": topic_score}
    if feature_log is not None:
        features["feature_log"] = feature_log
    return {"url_id": url_id, "label": label, "features": features}
