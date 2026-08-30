from __future__ import annotations

from copy import deepcopy

import pytest

from benchmarks.g2.learning_frontier.dataset import (
    F0_GATE_NAMES,
    GateThresholdEvidence,
    LearningFrontierInputError,
)
from benchmarks.g2.learning_frontier.experiment import ExperimentBindings
from benchmarks.g2.learning_frontier.evidence_producer import (
    _offline_metrics,
)
from benchmarks.g2.learning_frontier.metrics import (
    evaluate_metrics_and_gates,
)
from benchmarks.g2.learning_frontier.throughput import (
    THROUGHPUT_ENVIRONMENT_PROFILE,
    ThroughputEvidence,
    ThroughputRunSpec,
)


def test_f0_slices_are_exact_and_metrics_are_input_order_stable() -> None:
    records = _metric_records()
    gates = _gates()
    evidence = _throughput_evidence()

    first = evaluate_metrics_and_gates(
        records,
        gates,
        throughput_evidence=evidence,
    )
    second = evaluate_metrics_and_gates(
        tuple(reversed(records)),
        gates,
        throughput_evidence=evidence,
    )

    assert first == second
    metrics, results = first
    page_slices = results["page_strong_auprc_min"]["slices"]
    assert set(page_slices) == {
        "overall",
        'language="en"',
        'language="fr"',
        "short",
        "noisy",
    }
    assert page_slices["short"]["sample_count"] == 6
    assert page_slices["noisy"]["sample_count"] == 6
    assert not any("apex" in name or "template" in name for name in page_slices)
    assert not any("medium" in name or "long" in name for name in page_slices)
    for name, result in results.items():
        if name != "page_strong_auprc_min":
            assert set(result["slices"]) == {"overall"}
    assert metrics["throughput"] == {
        "evidence_artifact_sha256": "d" * 64,
        "measurement_count": 5,
        "candidate_count": 2,
        "operation_count_per_sample": 6,
        "elapsed_ns_samples": [1_000_000_000] * 5,
        "elapsed_ns": 5_000_000_000,
        "feature_candidates_per_second": 6.0,
    }


def test_page_short_and_noisy_slices_are_mandatory_and_fail_closed() -> None:
    records = tuple(
        row
        for row in _metric_records()
        if row["kind"] != "page" or row["group"]["language"] == "fr"
    )

    _metrics, results = evaluate_metrics_and_gates(
        records,
        _gates(),
        throughput_evidence=_throughput_evidence(),
    )

    page = results["page_strong_auprc_min"]
    assert page["status"] == "not_evaluated"
    assert page["slices"]["short"]["status"] == "insufficient_sample"
    assert page["slices"]["noisy"]["status"] == "insufficient_sample"
    assert {item["slice"] for item in page["blockers"]} == {"short", "noisy"}


def test_bootstrap_uses_only_language_and_page_length_strata() -> None:
    records = list(deepcopy(_metric_records()))
    pages = [row for row in records if row["kind"] == "page"]
    pages[0]["prediction"] = 0.05
    pages[1]["prediction"] = 0.95
    singleton_identities = deepcopy(records)
    for index, row in enumerate(singleton_identities):
        if row["kind"] != "page":
            continue
        group = row["group"]
        assert isinstance(group, dict)
        group["apex"] = f"identity-{index}.example"
        group["template"] = f"identity-{index}"

    _metrics, expected = evaluate_metrics_and_gates(
        tuple(records),
        _gates(),
        throughput_evidence=_throughput_evidence(),
    )
    _metrics, observed = evaluate_metrics_and_gates(
        tuple(singleton_identities),
        _gates(),
        throughput_evidence=_throughput_evidence(),
    )

    assert observed["page_strong_auprc_min"] == expected[
        "page_strong_auprc_min"
    ]

    poisoned = deepcopy(records)
    group = poisoned[0]["group"]
    assert isinstance(group, dict)
    group["bootstrap_stratum"] = "caller-controlled"
    with pytest.raises(LearningFrontierInputError, match="exactly apex/template"):
        evaluate_metrics_and_gates(
            tuple(poisoned),
            _gates(),
            throughput_evidence=_throughput_evidence(),
        )


def test_f0_auprc_bootstrap_conditions_on_defined_resamples_deterministically() -> None:
    records = tuple(
        row
        for row in _metric_records()
        if row["kind"] != "page"
        or row["record_id"] in {"page-en-0", "page-en-1"}
    )

    first = evaluate_metrics_and_gates(
        records,
        _gates(),
        throughput_evidence=_throughput_evidence(),
    )[1]["page_strong_auprc_min"]
    second = evaluate_metrics_and_gates(
        tuple(reversed(records)),
        _gates(),
        throughput_evidence=_throughput_evidence(),
    )[1]["page_strong_auprc_min"]

    assert first == second
    assert first["status"] == "passed"
    assert all(
        detail["confidence_interval"] is not None
        for detail in first["slices"].values()
    )


def test_ranking_members_must_share_one_stratum_in_f0_and_sealed_evidence() -> None:
    records = list(deepcopy(_metric_records()))
    direct_bad = next(row for row in records if row["record_id"] == "direct-bad")
    group = direct_bad["group"]
    assert isinstance(group, dict)
    group["language"] = "fr"

    with pytest.raises(LearningFrontierInputError, match="one group"):
        evaluate_metrics_and_gates(
            tuple(records),
            _gates(),
            throughput_evidence=_throughput_evidence(),
        )

    direct_rows = tuple(row for row in records if row["kind"] == "html_link_direct")
    for row in direct_rows:
        row["high_value"] = row["gold_direct_value"] == 1.0
    with pytest.raises(LearningFrontierInputError, match="multiple bootstrap strata"):
        _offline_metrics(direct_rows)


def test_noisy_membership_comes_only_from_the_page_boolean() -> None:
    records = list(deepcopy(_metric_records()))
    false_noisy = next(
        row
        for row in records
        if row["kind"] == "page" and row["group"]["template"] == "noisy"
    )
    false_noisy["noisy"] = "false"

    with pytest.raises(LearningFrontierInputError, match="page.noisy must be boolean"):
        evaluate_metrics_and_gates(
            tuple(records),
            _gates(),
            throughput_evidence=_throughput_evidence(),
        )


def test_elapsed_rows_cannot_reenter_the_metric_authority_boundary() -> None:
    injected = (
        *_metric_records(),
        {
            "record_id": "caller-timing",
            "kind": "feature_throughput",
            "candidate_count": 10**12,
            "elapsed_seconds": 1e-12,
        },
    )

    with pytest.raises(
        LearningFrontierInputError,
        match="runtime-derived kind",
    ):
        evaluate_metrics_and_gates(
            injected,
            _gates(),
            throughput_evidence=_throughput_evidence(),
        )


def _metric_records() -> tuple[dict[str, object], ...]:
    rows: list[dict[str, object]] = []
    for language, page_length, noisy, template in (
        ("en", "short", True, "article"),
        ("fr", "long", False, "noisy"),
    ):
        for index in range(6):
            strong = index % 2 == 0
            rows.append(
                {
                    **_common(
                        f"page-{language}-{index}",
                        language=language,
                        page_length=page_length,
                        template=template,
                    ),
                    "kind": "page",
                    "noisy": noisy,
                    "gold_label": "strong" if strong else "irrelevant",
                    "prediction": 0.9 if strong else 0.1,
                }
            )
    rows.extend(
        (
            {
                **_common("direct-good"),
                "kind": "html_link_direct",
                "ranking_id": "ranking-1",
                "rank_k": 2,
                "gold_direct_value": 1.0,
                "prediction": 0.9,
                "baseline_prediction": 0.1,
            },
            {
                **_common("direct-bad"),
                "kind": "html_link_direct",
                "ranking_id": "ranking-1",
                "rank_k": 2,
                "gold_direct_value": 0.0,
                "prediction": 0.1,
                "baseline_prediction": 0.9,
            },
            {
                **_common("exact"),
                "kind": "one_hop",
                "sample_type": "exact",
                "gold_value": 0.8,
                "prediction": 0.8,
            },
            {
                **_common("lower"),
                "kind": "one_hop",
                "sample_type": "lower_bound",
                "lower_bound": 0.7,
                "prediction": 0.8,
            },
            {
                **_common("weak"),
                "kind": "one_hop",
                "sample_type": "weak_evaluation",
                "gold_value": 0.8,
                "shadow_prediction": 0.7,
                "weak_prediction": 0.75,
            },
            {
                **_common("admission"),
                "kind": "admission",
                "high_value": True,
                "normal_admitted": False,
                "fast_override": True,
                "final_admitted": True,
            },
            {
                **_common("urgency-candidate"),
                "kind": "urgency",
                "sample_type": "never_attempted_candidate",
                "starved": False,
            },
            {
                **_common("urgency-round"),
                "kind": "urgency",
                "sample_type": "threshold_round",
                "threshold_reachable": True,
            },
        )
    )
    return tuple(rows)


def _common(
    record_id: str,
    *,
    language: str = "en",
    page_length: str = "medium",
    template: str = "article",
) -> dict[str, object]:
    return {
        "record_id": record_id,
        "group": {
            "apex": "validation.example",
            "template": template,
            "language": language,
            "page_length": page_length,
        },
    }


def _gates() -> GateThresholdEvidence:
    thresholds: dict[str, int | float] = {
        "page_strong_auprc_min": 0.0,
        "link_direct_ndcg_at_k_lift_min": -1.0,
        "one_hop_exact_sample_count_min": 1,
        "weak_expansion_error_delta_max": 1.0,
        "admission_high_value_recall_min": 0.0,
        "urgency_never_attempted_starvation_rate_max": 1.0,
        "urgency_unreachable_threshold_round_rate_max": 1.0,
        "feature_candidates_per_second_min": 0.0,
    }
    return GateThresholdEvidence(
        path="f0-gates.json",
        sha256="1" * 64,
        dataset_manifest_sha256="2" * 64,
        confidence_interval=(
            ("method", "stratified-bootstrap-v1"),
            ("confidence_level", 0.95),
            ("resamples", 1_000),
            ("seed", 11),
        ),
        minimum_slice_sizes=tuple((name, 1) for name in F0_GATE_NAMES),
        thresholds=tuple((name, thresholds[name]) for name in F0_GATE_NAMES),
    )


def _throughput_evidence() -> ThroughputEvidence:
    spec = ThroughputRunSpec()
    return ThroughputEvidence._from_measurement(
        bindings=ExperimentBindings(
            config_sha256="3" * 64,
            code_sha256="4" * 64,
            feature_schema_sha256="5" * 64,
            train_input_sha256="6" * 64,
            validation_input_sha256="7" * 64,
            model_sha256="8" * 64,
            model_lineages=(("page_direct", "lineage"),),
            model_update_counts=(("page_direct", 1),),
        ),
        sealed_input_sha256="9" * 64,
        workload_sha256="a" * 64,
        run_spec=spec,
        run_spec_sha256="b" * 64,
        environment={"profile": THROUGHPUT_ENVIRONMENT_PROFILE},
        environment_sha256="c" * 64,
        candidate_count=2,
        operation_count_per_sample=6,
        elapsed_ns_samples=(1_000_000_000,) * spec.sample_count,
        artifact_sha256="d" * 64,
    )
