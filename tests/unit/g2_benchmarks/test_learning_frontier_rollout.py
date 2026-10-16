from __future__ import annotations

import json
import math
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from benchmarks.g2.learning_frontier import rollout as rollout_module
from benchmarks.g2.learning_frontier import (
    rollout_catalog as catalog_module,
)
from benchmarks.g2.learning_frontier import (
    rollout_statistics as statistics_module,
)
from benchmarks.g2.learning_frontier.dataset import (
    LearningFrontierInputError,
)
from benchmarks.g2.learning_frontier.evidence_producer import (
    EvidenceDatum,
    MetricEvidence,
    _offline_metrics,
    _runtime_metrics,
    _stratum,
)
from benchmarks.g2.learning_frontier.runtime_trace import (
    ResourceSnapshotEvent,
    RuntimeLearningMode,
)
from benchmarks.g2.learning_frontier.rollout import (
    AssertionObservation,
    GateEvaluation,
    MetricObservation,
    RolloutBindings,
    RolloutEvaluation,
)
from benchmarks.g2.learning_frontier.rollout_catalog import (
    ASSERTION_CATALOG,
    METRIC_CATALOG,
    AssertionThreshold,
    ConfidencePolicy,
    FrozenRolloutPolicy,
    GateName,
    MetricName,
    MetricThreshold,
    SliceCategory,
    ThresholdDirection,
    decode_rollout_policy_json,
    encode_rollout_policy_json,
)
from benchmarks.g2.learning_frontier import (
    rollout_conformance as conformance_module,
)


def test_rollout_catalogs_are_exact_and_unique() -> None:
    metric_names = [item.name for item in METRIC_CATALOG]
    assertion_names = [item.name for item in ASSERTION_CATALOG]

    assert len(metric_names) == len(set(metric_names)) == len(MetricName) == 52
    assert len(assertion_names) == len(set(assertion_names)) == 20


def test_rollout_pass_requires_the_exact_unique_a_to_e_gate_census() -> None:
    evaluation = _synthetic_evaluation()
    assert evaluation.sealed_rollout_passed

    duplicate_a = replace(
        evaluation,
        gates=(
            GateEvaluation(GateName.A, True, ()),
            GateEvaluation(GateName.A, True, ()),
            GateEvaluation(GateName.B, True, ()),
            GateEvaluation(GateName.C, True, ()),
            GateEvaluation(GateName.D, True, ()),
        ),
    )

    assert not duplicate_a.sealed_rollout_passed


def test_rollout_pass_cannot_be_forged_with_missing_observations() -> None:
    evaluation = _synthetic_evaluation()
    forged = replace(
        evaluation,
        metrics=tuple(
            replace(
                item,
                status="missing",
                estimate=None,
                confidence_lower=None,
                confidence_upper=None,
            )
            for item in evaluation.metrics
        ),
        assertions=tuple(
            replace(item, status="missing", passed=None)
            for item in evaluation.assertions
        ),
    )

    assert not forged.sealed_rollout_passed


def test_metric_thresholds_must_stay_inside_the_metric_domain() -> None:
    policy = _policy()
    index = next(
        index
        for index, item in enumerate(policy.metrics)
        if item.metric is MetricName.DIRECT_RECALL_AT_K
    )
    thresholds = list(policy.metrics)
    thresholds[index] = replace(thresholds[index], pass_minimum=-0.01)

    with pytest.raises(LearningFrontierInputError) as captured:
        encode_rollout_policy_json(replace(policy, metrics=tuple(thresholds)))

    assert captured.value.code == "rollout_policy_invalid"


@pytest.mark.parametrize(
    ("metric", "changes"),
    (
        (MetricName.PAGE_ECE, {"metric_parameter": 1}),
        (
            MetricName.PAGE_ECE,
            {"metric_parameter": catalog_module.MAX_ECE_BINS + 1},
        ),
        (MetricName.DIRECT_RECALL_AT_K, {"metric_parameter": 0}),
        (
            MetricName.DIRECT_RECALL_AT_K,
            {"metric_parameter": catalog_module.MAX_RANK_K + 1},
        ),
        (MetricName.DIRECT_RECALL_AT_K, {"minimum_sample_size": 1}),
        (MetricName.DIRECT_RECALL_AT_K, {"pass_minimum": math.nan}),
    ),
)
def test_policy_rejects_invalid_parameter_sample_and_numeric_bounds(
    metric: MetricName,
    changes: dict[str, object],
) -> None:
    policy = _policy()
    invalid = _replace_first_metric(policy, metric, **changes)

    with pytest.raises(LearningFrontierInputError) as captured:
        encode_rollout_policy_json(invalid)

    assert captured.value.code == "rollout_policy_invalid"


@pytest.mark.parametrize(
    "mutation",
    ("duplicate-metric", "missing-metric", "duplicate-assertion", "missing-assertion"),
)
def test_policy_rejects_duplicate_or_incomplete_census(mutation: str) -> None:
    policy = _policy()
    if mutation == "duplicate-metric":
        invalid = replace(policy, metrics=policy.metrics + (policy.metrics[0],))
    elif mutation == "missing-metric":
        invalid = replace(policy, metrics=policy.metrics[1:])
    elif mutation == "duplicate-assertion":
        invalid = replace(policy, assertions=policy.assertions + (policy.assertions[0],))
    else:
        invalid = replace(policy, assertions=policy.assertions[1:])

    with pytest.raises(LearningFrontierInputError) as captured:
        encode_rollout_policy_json(invalid)

    assert captured.value.code == "rollout_policy_invalid"


def test_policy_json_integer_limit_failure_is_translated_to_domain_error() -> None:
    raw = b'{"value":' + b"1" * 5_000 + b"}"

    with pytest.raises(LearningFrontierInputError) as captured:
        decode_rollout_policy_json(raw)

    assert captured.value.code == "rollout_policy_invalid"


@pytest.fixture
def source_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Exercise real file reads in an isolated copy of the execution tree."""

    entries = conformance_module._source_entries()
    root = tmp_path / "source"
    for relative in conformance_module._SOURCE_ROOTS:
        (root / relative).mkdir(parents=True, exist_ok=True)
    for entry in entries:
        target = root / entry["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry["content"].encode("utf-8"))
    monkeypatch.setattr(conformance_module, "_PROJECT_ROOT", root)
    return root


def test_no_propensity_conformance_compares_frozen_source_and_raw_surfaces() -> None:
    expected = conformance_module.rollout_source_snapshot()
    cases = conformance_module.no_online_propensity_cases(
        expected_source_snapshot=expected,
    )

    assert len(cases) == len({case.case_id for case in cases}) == 2
    assert all(case.passed for case in cases)
    assert cases[0].surface == expected["public_api"]
    assert cases[1].surface == expected["persistence"]
    assert all(set(entry) == {"path", "content"} for entry in expected["files"])
    assert expected["files"]


def test_no_propensity_conformance_rejects_source_tampering(source_tree: Path) -> None:
    expected = conformance_module.rollout_source_snapshot()
    target = source_tree / conformance_module._SOURCE_FILES[0]
    target.write_bytes(target.read_bytes() + b"\n# changed after authority freeze\n")

    with pytest.raises(LearningFrontierInputError) as captured:
        conformance_module.verify_rollout_source(expected)

    assert captured.value.code == "rollout_source_mismatch"


@pytest.mark.parametrize("mutation", ("added", "changed"))
def test_persistence_conformance_rejects_migration_tree_drift(
    source_tree: Path,
    mutation: str,
) -> None:
    expected = conformance_module.rollout_source_snapshot()
    directory = source_tree / "migrations/versions"
    if mutation == "added":
        (directory / "0002_unregistered.py").write_text("revision = 'unregistered'\n")
    else:
        target = next(directory.glob("*.py"))
        target.write_bytes(target.read_bytes() + b"\n# changed migration\n")

    with pytest.raises(LearningFrontierInputError) as captured:
        conformance_module.no_online_propensity_cases(expected_source_snapshot=expected)

    assert captured.value.code == "rollout_source_mismatch"


@pytest.mark.parametrize("mutation", ("table", "column"))
def test_persistence_conformance_rejects_orm_schema_drift(mutation: str) -> None:
    from sqlalchemy import Column, Integer, Table
    from aichiver.db.models import Base

    expected = conformance_module.rollout_source_snapshot()
    if mutation == "table":
        table = Table("unregistered_table", Base.metadata, Column("id", Integer))
        added_column = None
    else:
        table = Base.metadata.tables["get_urls"]
        added_column = Column("unregistered_column", Integer)
        table.append_column(added_column)
    try:
        with pytest.raises(LearningFrontierInputError) as captured:
            conformance_module.verify_rollout_source(expected)
        assert captured.value.code == "rollout_source_mismatch"
    finally:
        if added_column is None:
            Base.metadata.remove(table)
        else:
            table._columns.remove(added_column)


def test_persistence_conformance_rejects_dossier_profile_source_drift(
    source_tree: Path,
) -> None:
    expected = conformance_module.rollout_source_snapshot()
    target = source_tree / "benchmarks/g2/learning_frontier/rollout.py"
    original = target.read_bytes()
    changed = original.replace(
        rollout_module.ROLLOUT_DOSSIER_PROFILE.encode("ascii"),
        b"unregistered-dossier-profile",
    )
    assert changed != original
    target.write_bytes(changed)

    with pytest.raises(LearningFrontierInputError) as captured:
        conformance_module.verify_rollout_source(expected)

    assert captured.value.code == "rollout_source_mismatch"


def test_no_propensity_conformance_rejects_a_new_public_export(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.admission as admission

    expected = conformance_module.rollout_source_snapshot()
    monkeypatch.setattr(admission, "__all__", (*admission.__all__, "online_propensity_claim"))
    with pytest.raises(LearningFrontierInputError) as captured:
        conformance_module.verify_rollout_source(expected)
    assert captured.value.code == "rollout_source_mismatch"

    observed = conformance_module.rollout_source_snapshot()
    cases = conformance_module.no_online_propensity_cases(expected_source_snapshot=observed)
    assert not next(case for case in cases if case.name == "public-admission-api").passed
    assert next(case for case in cases if case.name == "persistence-and-dossier-schema").passed


def test_no_propensity_conformance_rejects_an_actually_mounted_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver.api import app as app_module
    from aichiver.config import Settings
    from pydantic import BaseModel

    application = app_module.create_app(
        settings=Settings(
            app_name="Aichiver",
            _env_file=None,
        )
    )
    monkeypatch.setattr(app_module, "create_app", lambda *, settings: application)
    expected = conformance_module.rollout_source_snapshot()

    class LearningState(BaseModel):
        online_propensity_claim: bool

    @application.get("/api/learning-state", response_model=LearningState)
    def learning_state() -> LearningState:
        return LearningState(online_propensity_claim=True)

    application.openapi_schema = None
    with pytest.raises(LearningFrontierInputError) as captured:
        conformance_module.verify_rollout_source(expected)
    assert captured.value.code == "rollout_source_mismatch"

    observed = conformance_module.rollout_source_snapshot()
    cases = conformance_module.no_online_propensity_cases(expected_source_snapshot=observed)
    assert not next(case for case in cases if case.name == "public-admission-api").passed


def test_bootstrap_strata_use_only_the_frozen_stratification_fields() -> None:
    first = {
        "group": {
            "apex": "first.example",
            "template": "article",
            "language": "en",
            "page_length": "long",
        }
    }
    second = {
        "group": {
            "apex": "second.example",
            "template": "listing",
            "language": "en",
            "page_length": "long",
        }
    }

    assert _stratum(first) == _stratum(second)


def test_revisit_divergence_uses_selected_non_first_fetch_cases_only() -> None:
    group = {
        "apex": "example.test",
        "template": "article",
        "language": "en",
        "page_length": "long",
    }
    rows = (
        {
            "kind": "urgency",
            "sample_type": "candidate",
            "record_id": "selected-revisit",
            "group": group,
            "selected": True,
            "never_attempted": False,
            "age_seconds": 900,
            "reference_revisit_interval_seconds": 600,
        },
        {
            "kind": "urgency",
            "sample_type": "candidate",
            "record_id": "first-fetch",
            "group": group,
            "selected": True,
            "never_attempted": True,
            "age_seconds": 0,
            "reference_revisit_interval_seconds": 600,
        },
        {
            "kind": "urgency",
            "sample_type": "candidate",
            "record_id": "not-selected",
            "group": group,
            "selected": False,
            "never_attempted": False,
            "age_seconds": 1_200,
            "reference_revisit_interval_seconds": 600,
        },
    )

    metrics, _slices = _offline_metrics(rows)
    evidence = next(
        item
        for item in metrics
        if item.metric == "scheduler.revisit_distribution_divergence"
    )

    assert len(evidence.data) == 1
    assert evidence.data[0].value == pytest.approx(1.0 / 3.0)


def test_revisit_divergence_missing_reference_remains_missing_and_invalid_data_fails() -> None:
    base = {
        "kind": "urgency",
        "sample_type": "candidate",
        "record_id": "revisit",
        "group": {
            "apex": "a",
            "template": "t",
            "language": "en",
            "page_length": "medium",
        },
        "selected": True,
        "never_attempted": False,
        "age_seconds": 10,
    }
    metrics, _slices = _offline_metrics((base,))
    assert not any(
        item.metric == "scheduler.revisit_distribution_divergence"
        for item in metrics
    )

    with pytest.raises(LearningFrontierInputError) as captured:
        _offline_metrics(
            (
                {
                    **base,
                    "reference_revisit_interval_seconds": 5,
                    "age_seconds": "forged",
                },
            )
        )

    assert captured.value.code == "sealed_join_invalid"


def test_expansion_false_positive_rate_uses_only_gold_negative_cases() -> None:
    common = {
        "kind": "one_hop",
        "sample_type": "exact",
        "group": {
            "apex": "a",
            "template": "t",
            "language": "en",
            "page_length": "medium",
        },
    }
    rows = (
        {
            **common,
            "record_id": "positive",
            "prediction": 0.9,
            "gold_value": 1.0,
            "gold_positive": True,
            "intent": "search",
            "shadow_decision": True,
            "active_decision": True,
            "false_positive": False,
        },
        {
            **common,
            "record_id": "negative",
            "prediction": 0.8,
            "gold_value": 0.0,
            "gold_positive": False,
            "intent": "navigation",
            "shadow_decision": False,
            "active_decision": True,
            "false_positive": True,
        },
    )

    metrics, _slices = _offline_metrics(rows)
    evidence = next(
        item
        for item in metrics
        if item.metric == "expansion.false_positive_amplification"
    )

    assert len(evidence.data) == 1
    assert evidence.data[0].value == 1.0


def test_resource_metrics_are_isolated_by_rollout_mode() -> None:
    stratum = "resource-stratum"

    def snapshot(
        label: str,
        mode: RuntimeLearningMode,
        *,
        ticket_live: int,
        frame_live: int,
        waiting: int,
        served: int,
    ) -> ResourceSnapshotEvent:
        return ResourceSnapshotEvent(
            f"case:{label}",
            stratum,
            mode,
            f"subject:{label}",
            ticket_live,
            frame_live,
            waiting,
            served,
        )

    events = (
        snapshot(
            "training",
            RuntimeLearningMode.TRAINING,
            ticket_live=1,
            frame_live=91,
            waiting=100,
            served=100,
        ),
        snapshot(
            "active",
            RuntimeLearningMode.ACTIVE,
            ticket_live=92,
            frame_live=93,
            waiting=10,
            served=4,
        ),
        snapshot(
            "expansion",
            RuntimeLearningMode.EXPANSION_ACTIVE,
            ticket_live=94,
            frame_live=0,
            waiting=100,
            served=100,
        ),
    )

    metrics = {
        item.metric: item.data
        for item in _runtime_metrics(SimpleNamespace(events=events))  # type: ignore[arg-type]
    }

    assert tuple(item.value for item in metrics["system.ticket_live_count"]) == (
        1.0,
    )
    assert tuple(item.value for item in metrics["system.frame_live_count"]) == (
        0.0,
    )
    assert tuple(
        item.value for item in metrics["system.normal_backlog_fairness"]
    ) == ((4, 10),)


@pytest.mark.parametrize(
    "values",
    (
        ((0.9, 0.0, "a"), (0.1, 0.0, "b")),
        ((0.9, 1.0, "a"), (0.1, 1.0, "b")),
    ),
)
def test_auprc_rejects_single_class_slices(
    values: tuple[tuple[float, float, str], ...],
) -> None:
    with pytest.raises(LearningFrontierInputError) as captured:
        statistics_module._auprc(values)

    assert captured.value.code == "derived_metric_invalid"


def test_auprc_is_invariant_to_input_order_with_tied_scores() -> None:
    first = (
        (0.8, 1.0, "a"),
        (0.8, 0.0, "b"),
        (0.2, 1.0, "c"),
        (0.2, 0.0, "d"),
    )
    second = tuple(reversed(first))

    assert statistics_module._auprc(first) == statistics_module._auprc(second)


def test_auprc_bootstrap_skips_single_class_draws_deterministically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_random = statistics_module.random.Random
    seeds: list[int] = []

    def seeded(seed: int):
        assert type(seed) is int
        seeds.append(seed)
        return original_random(seed)

    monkeypatch.setattr(statistics_module.random, "Random", seeded)
    spec = next(item for item in METRIC_CATALOG if item.statistic == "auprc")
    threshold = MetricThreshold(
        metric=spec.name,
        slice_name="overall",
        slice_category=SliceCategory.OVERALL,
        minimum_sample_size=2,
        pass_minimum=0.0,
    )
    evidence = MetricEvidence(
        metric=spec.name.value,
        slice_name="overall",
        provenance="sealed_gold_replay",
        data=(
            EvidenceDatum("negative", "en:short", (0.1, 0.0, "negative")),
            EvidenceDatum("positive", "en:short", (0.9, 1.0, "positive")),
        ),
    )
    series = statistics_module.build_metric_series(evidence, spec, threshold)
    assert series.bootstrap_statistic is not None
    bootstrap_statistic = series.bootstrap_statistic
    undefined: list[bool] = []

    def observe(values: tuple[object, ...]) -> float | None:
        result = bootstrap_statistic(values)
        undefined.append(result is None)
        return result

    observed_series = replace(series, bootstrap_statistic=observe)
    policy = ConfidencePolicy(
        method="stratified_percentile_bootstrap",
        confidence_level=0.95,
        resamples=1_000,
        seed=42,
    )

    first = statistics_module.stratified_interval(
        observed_series,
        policy,
        salt="page.strong_auprc:overall",
    )
    first_undefined = tuple(undefined)
    undefined.clear()
    second = statistics_module.stratified_interval(
        observed_series,
        policy,
        salt="page.strong_auprc:overall",
    )

    assert first == second
    assert first_undefined == tuple(undefined)
    assert any(first_undefined)
    assert len(seeds) == 2 and seeds[0] == seeds[1]


def test_direct_ranking_ties_use_stable_identity_not_input_order() -> None:
    group = (
        ("b", 0.8, False, 0.1),
        ("a", 0.8, True, 1.0),
        ("c", 0.2, False, 0.0),
    )

    first = statistics_module._direct_rank(((group, 1),), 1, ndcg=False)
    reversed_order = statistics_module._direct_rank(
        ((tuple(reversed(group)), 1),),
        1,
        ndcg=False,
    )

    assert first == reversed_order == 1.0


def test_fetch_budget_counts_only_the_prediction_top_k() -> None:
    group = (
        ("top", 0.9, True, 1.0),
        ("middle", 0.8, False, 0.0),
        ("bottom", 0.1, True, 1.0),
    )

    assert statistics_module._direct_budget(((group, 2),), 2) == 0.5


def test_rollout_dossier_is_canonical_and_write_once(tmp_path: Path) -> None:
    evaluation = _synthetic_evaluation()
    dossier = tmp_path / "authority" / "rollout-dossier.json"

    stored_path = rollout_module.write_rollout_dossier_once(dossier, evaluation)
    original = dossier.read_bytes()

    assert stored_path == str(dossier.resolve())
    assert stat.S_IMODE(dossier.stat().st_mode) == 0o600
    assert original == rollout_module._canonical_json(evaluation.as_dict())
    assert (
        rollout_module.load_and_verify_rollout_dossier(
            dossier,
            expected=evaluation,
        )
        is evaluation
    )
    with pytest.raises(LearningFrontierInputError) as captured:
        rollout_module.write_rollout_dossier_once(dossier, evaluation)
    assert captured.value.code == "rollout_dossier_exists"
    assert dossier.read_bytes() == original


def test_rollout_dossier_rejects_a_non_evaluator_token(tmp_path: Path) -> None:
    forged = replace(_synthetic_evaluation(), _token=object())

    with pytest.raises(LearningFrontierInputError) as captured:
        rollout_module.write_rollout_dossier_once(tmp_path / "dossier.json", forged)

    assert captured.value.code == "rollout_dossier_invalid"


@pytest.mark.parametrize(
    "mutation",
    (
        "binding",
        "manifest",
        "missing-metric",
        "duplicate-assertion",
        "gate-result",
        "top-level-pass",
    ),
)
def test_rollout_dossier_loader_rejects_any_durable_result_tamper(
    tmp_path: Path,
    mutation: str,
) -> None:
    evaluation = _synthetic_evaluation()
    dossier = tmp_path / "rollout-dossier.json"
    rollout_module.write_rollout_dossier_once(dossier, evaluation)
    payload = json.loads(dossier.read_bytes())

    if mutation == "binding":
        payload["bindings"]["challenge_id"] = "another-challenge"
    elif mutation == "manifest":
        payload["bindings"]["execution_manifest"]["dataset_id"] = "another-dataset"
    elif mutation == "missing-metric":
        payload["metrics"].pop()
    elif mutation == "duplicate-assertion":
        payload["assertions"].append(payload["assertions"][0])
    elif mutation == "gate-result":
        payload["gates"]["A"]["passed"] = False
    else:
        payload["sealed_rollout_passed"] = False
    dossier.write_bytes(rollout_module._canonical_json(payload))

    with pytest.raises(LearningFrontierInputError) as captured:
        rollout_module.load_and_verify_rollout_dossier(
            dossier,
            expected=evaluation,
        )

    assert captured.value.code == "rollout_dossier_mismatch"


@pytest.mark.parametrize(
    "raw",
    (
        b'{"profile":"first","profile":"second"}',
        b'{"value":NaN}',
        b'{"value":1} ',
        b'{"value":' + b"[" * 70 + b"0" + b"]" * 70 + b"}",
    ),
)
def test_rollout_dossier_loader_rejects_non_authoritative_json(
    tmp_path: Path,
    raw: bytes,
) -> None:
    dossier = tmp_path / "rollout-dossier.json"
    dossier.write_bytes(raw)

    with pytest.raises(LearningFrontierInputError) as captured:
        rollout_module.load_and_verify_rollout_dossier(
            dossier,
            expected=_synthetic_evaluation(),
        )

    assert captured.value.code == "rollout_dossier_invalid"


def test_rollout_dossier_loader_rejects_symlink_oversize_and_untrusted_expected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluation = _synthetic_evaluation()
    dossier = tmp_path / "rollout-dossier.json"
    rollout_module.write_rollout_dossier_once(dossier, evaluation)
    link = tmp_path / "dossier-link.json"
    link.symlink_to(dossier)

    with pytest.raises(LearningFrontierInputError) as symlinked:
        rollout_module.load_and_verify_rollout_dossier(link, expected=evaluation)
    assert symlinked.value.code == "rollout_dossier_invalid"

    with pytest.raises(LearningFrontierInputError) as untrusted:
        rollout_module.load_and_verify_rollout_dossier(
            dossier,
            expected=replace(evaluation, _token=object()),
        )
    assert untrusted.value.code == "rollout_dossier_invalid"

    monkeypatch.setattr(rollout_module, "MAX_ROLLOUT_DOSSIER_BYTES", 16)
    with pytest.raises(LearningFrontierInputError) as oversized:
        rollout_module.load_and_verify_rollout_dossier(
            dossier,
            expected=evaluation,
        )
    assert oversized.value.code == "rollout_dossier_invalid"


def _synthetic_evaluation() -> RolloutEvaluation:
    policy = _policy()
    metric_specs = {item.name: item for item in METRIC_CATALOG}
    metrics = tuple(
        MetricObservation(
            metric=threshold.metric,
            gate=metric_specs[threshold.metric].gate,
            provenance=metric_specs[threshold.metric].source,
            slice_name=threshold.slice_name,
            sample_size=2,
            status="available",
            estimate=0.5,
            confidence_lower=0.4,
            confidence_upper=0.6,
            pass_minimum=threshold.pass_minimum,
            pass_maximum=threshold.pass_maximum,
        )
        for threshold in policy.metrics
    )
    assertions = tuple(
        AssertionObservation(
            assertion=spec.name,
            gate=spec.gate,
            provenance=spec.source,
            sample_size=2,
            status="available",
            passed=True,
        )
        for spec in ASSERTION_CATALOG
    )
    bindings = RolloutBindings(
        registry_id="authority",
        challenge_id="challenge",
        output_path="/authority/output.json",
        execution_manifest={
            "dataset_id": "dossier-codec-fixture",
            "rollout_policy": policy.as_dict(),
            "run_profile": {"challenge_id": "challenge"},
        },
    )
    return RolloutEvaluation(
        bindings=bindings,
        gates=tuple(GateEvaluation(gate, True, ()) for gate in GateName),
        metrics=metrics,
        assertions=assertions,
        _token=rollout_module._ROLLOUT_EVALUATION_TOKEN,
    )


def _policy() -> FrozenRolloutPolicy:
    metrics: list[MetricThreshold] = []
    for spec in METRIC_CATALOG:
        slices = (
            (
                (SliceCategory.OVERALL, "overall"),
                (SliceCategory.LANGUAGE, "language:en"),
                (SliceCategory.SHORT, "short"),
                (SliceCategory.NOISY, "noisy"),
            )
            if spec.page_slices
            else ((SliceCategory.OVERALL, "overall"),)
        )
        for category, name in slices:
            minimum: float | None = None
            maximum: float | None = None
            if spec.direction is ThresholdDirection.MINIMUM:
                minimum = spec.domain_minimum if spec.domain_minimum is not None else 0.0
            elif spec.direction is ThresholdDirection.MAXIMUM:
                maximum = spec.domain_maximum if spec.domain_maximum is not None else 1.0
            else:
                minimum = spec.domain_minimum if spec.domain_minimum is not None else 0.0
                maximum = spec.domain_maximum if spec.domain_maximum is not None else 1.0
            metrics.append(
                MetricThreshold(
                    metric=spec.name,
                    slice_name=name,
                    slice_category=category,
                    minimum_sample_size=2,
                    pass_minimum=minimum,
                    pass_maximum=maximum,
                    metric_parameter=spec.parameter_minimum,
                )
            )
    return FrozenRolloutPolicy(
        confidence=ConfidencePolicy(
            method="stratified-bootstrap-v1",
            confidence_level=0.95,
            resamples=1_000,
            seed=17,
        ),
        metrics=tuple(metrics),
        assertions=tuple(
            AssertionThreshold(spec.name, minimum_sample_size=2)
            for spec in ASSERTION_CATALOG
        ),
    )


def _replace_first_metric(
    policy: FrozenRolloutPolicy,
    metric: MetricName,
    **changes: object,
) -> FrozenRolloutPolicy:
    thresholds = list(policy.metrics)
    index = next(
        index
        for index, threshold in enumerate(thresholds)
        if threshold.metric is metric
    )
    thresholds[index] = replace(thresholds[index], **changes)
    return replace(policy, metrics=tuple(thresholds))
