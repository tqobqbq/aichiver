"""Frozen-model training and deterministic replay for WP-01."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from math import copysign, isfinite
import random

from aichiver.admission import assess_admission_values, sample_admission_probability
from aichiver.crawl.frontier.state import SWEEP_START_CURSOR
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.crawl.learning.label_authority import page_label_probabilities
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.link_features import (
    LinkFeatureVector,
    extract_html_link_features,
)
from aichiver.learning.model.families import (
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.learning.scheduling.threshold import (
    RoundThresholdController,
    ThresholdParameters,
)
from aichiver.learning.scheduling.urgency import (
    URGENCY_MAX,
    UrgencyParameters,
    UrlUrgencyState,
    fetch_urgency,
)
from aichiver.learning.topic.features import PageFeatureVector, extract_page_features
from aichiver.link_value import (
    aggregate_one_hop,
    correct_one_hop_values,
    top_dominance,
    url_value,
    weak_expansion_weight,
)
from aichiver.crawl.frontier.fast_feedback import (
    FastFeedbackCandidate,
    select_fast_feedback,
)

from .experiment_artifacts import (
    SEALED_OUTPUT_ROW_PROFILE,
    ExperimentConfig,
    _Unavailable,
)
from .experiment_records import (
    _AdmissionRecord,
    _Common,
    _DirectRecord,
    _HtmlLinkEvidence,
    _OneHopRecord,
    _PageRecord,
    _Record,
    _ThroughputRecord,
    _UrgencyRecord,
    _common_output,
    _latest_source_label,
    _provenance_snapshot,
    _scheduler_observation_payload,
)


_BOOTSTRAP_PHASE_BY_ROLE = {
    "page": 0,
    "direct": 1,
    "expansion-shadow": 2,
    "expansion-weak": 3,
}


@dataclass(slots=True)
class _Models:
    page: ModelFamily
    direct: ModelFamily
    expansion_shadow: ModelFamily
    expansion_weak: ModelFamily

    def named(self) -> tuple[tuple[str, ModelFamily], ...]:
        return (
            ("page_direct", self.page),
            ("html_link_direct", self.direct),
            ("one_hop_shadow", self.expansion_shadow),
            ("one_hop_weak", self.expansion_weak),
        )


@dataclass(frozen=True, slots=True)
class PreparedThroughputWorkload:
    """Opaque, verified model/workload pair for in-process runtime timing."""

    sealed_input_snapshot: tuple[dict[str, object], ...]
    workload_snapshot: dict[str, object]
    candidate_count: int
    _models: _Models
    _records: tuple[_ThroughputRecord, ...]
    _config: ExperimentConfig
    _frozen_model_snapshot: dict[str, object]

    def execute_once(self) -> None:
        for workload in self._records:
            _page_vector(workload.document, config=self._config)
            for link in workload.candidate_links:
                vector = _link_vector(link, config=self._config)
                self._models.direct.predict(vector.indices)
                self._models.expansion_weak.predict(vector.indices)

    def assert_frozen(self) -> None:
        if not _same_model_snapshot(_model_snapshot(self._models), self._frozen_model_snapshot):
            raise RuntimeError("throughput workload mutated the frozen model")


def _join_sealed_one_hop(
    metrics: list[dict[str, object]],
    common: _Common,
    gold: Mapping[str, object],
    prediction: Mapping[str, object],
    *,
    config: ExperimentConfig,
) -> None:
    children = gold["children"]
    assert isinstance(children, list)
    known = [child for child in children if child["direct_value"] is not None]
    aggregate = _aggregate(
        tuple(float(child["direct_value"]) for child in known),
        config=config,
    )
    shared = {
        "intent": gold["intent"],
        "shadow_decision": prediction["shadow_decision"],
        "active_decision": prediction["active_decision"],
    }
    if (
        gold["observation_complete"]
        and gold["eligible_child_count"] == len(children)
        and len(known) == len(children)
    ):
        gold_positive = aggregate >= config.expansion_decision_threshold
        metrics.append(
            {
                **_common_output(common),
                "kind": "one_hop",
                "sample_type": "exact",
                "gold_value": aggregate,
                "gold_positive": gold_positive,
                "prediction": prediction["prediction"],
                "false_positive": bool(
                    prediction["active_decision"] and not gold_positive
                ),
                **shared,
            }
        )
        weak = _common_output(common)
        weak["record_id"] = f"{common.record_id}::weak-evaluation"
        metrics.append(
            {
                **weak,
                "kind": "one_hop",
                "sample_type": "weak_evaluation",
                "gold_value": aggregate,
                "shadow_prediction": prediction["shadow_prediction"],
                "weak_prediction": prediction["weak_prediction"],
                "gold_source": "independent_exact",
                "gold_positive": gold_positive,
                "false_positive": bool(
                    prediction["active_decision"] and not gold_positive
                ),
                **shared,
            }
        )
        return
    if aggregate >= config.policy.value.lower_bound_expansion_floor:
        metrics.append(
            {
                **_common_output(common),
                "kind": "one_hop",
                "sample_type": "lower_bound",
                "lower_bound": aggregate,
                "prediction": prediction["prediction"],
                **shared,
            }
        )
        return
    selected = gold["selected_child_id"]
    if selected is None:
        metrics.append(
            {
                **_common_output(common),
                "kind": "one_hop",
                "sample_type": "partial",
                "prediction": prediction["prediction"],
                **shared,
            }
        )
        return
    child_predictions = prediction["child_direct_predictions"]
    assert isinstance(child_predictions, list)
    values = tuple(float(item["prediction"]) for item in child_predictions)
    selected_index = next(
        index
        for index, item in enumerate(child_predictions)
        if item["child_id"] == selected
    )
    selected_child = next(child for child in children if child["child_id"] == selected)
    selected_top1 = selected_index == max(
        range(len(values)),
        key=lambda index: (values[index], -index),
    )
    dominance = top_dominance(
        values,
        selected_index,
        top_k=config.policy.value.aggregate_top_k,
        power=config.policy.value.aggregate_power,
    )
    raw_weight = (
        weak_expansion_weight(
            float(prediction["expansion_trust"]),
            float(selected_child["direct_trust"]),
            dominance,
            config.policy.value.weak_expansion_scale,
        )
        if selected_top1
        else 0.0
    )
    eligible = (
        selected_top1
        and raw_weight > 0.0
        and raw_weight >= config.policy.value.weak_expansion_min_weight
    )
    corrected = correct_one_hop_values(
        values,
        selected_index,
        float(selected_child["direct_value"]),
    )
    metrics.append(
        {
            **_common_output(common),
            "kind": "one_hop",
            "sample_type": "weak_correction",
            "selected_was_prediction_top1": selected_top1,
            "weak_eligible": eligible,
            "sample_weight": raw_weight if eligible else 0.0,
            "corrected_value": _aggregate(corrected, config=config),
            "prediction": prediction["prediction"],
            "shadow_prediction": prediction["shadow_prediction"],
            "weak_prediction": prediction["weak_prediction"],
            "gold_source": "top1_correction_not_benchmark_gold",
            **shared,
        }
    )


def _create_models(config: ExperimentConfig) -> _Models:
    def family(name: ModelFamilyName, role: str) -> ModelFamily:
        return create_model_family(
            name,
            member_count=config.member_count,
            # These models exist only inside this experiment. Configuration,
            # training observations and state are bound separately as raw values.
            lineage_token=f"experiment-v1-{role}",
            bootstrap_phase=_BOOTSTRAP_PHASE_BY_ROLE[role],
            alpha=config.alpha,
            beta=config.beta,
            l1=config.l1,
            l2=config.l2,
        )

    return _Models(
        page=family(ModelFamilyName.PAGE_DIRECT, "page"),
        direct=family(ModelFamilyName.HTML_LINK_DIRECT, "direct"),
        expansion_shadow=family(
            ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION,
            "expansion-shadow",
        ),
        expansion_weak=family(
            ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION,
            "expansion-weak",
        ),
    )


def _train(
    models: _Models,
    records: tuple[_Record, ...],
    *,
    config: ExperimentConfig,
) -> dict[str, object]:
    pages = tuple(record for record in records if isinstance(record, _PageRecord))
    directs = tuple(record for record in records if isinstance(record, _DirectRecord))
    one_hops = tuple(record for record in records if isinstance(record, _OneHopRecord))
    for record in pages:
        assert record.target is not None
        vector = _page_vector(record.document, config=config)
        served = models.page.predict(vector.indices)
        models.page.update(
            vector.indices,
            page_label_probabilities(record.target.label),
            sample_weight=record.target.trust,
            served_prediction=served,
        )
    for record in directs:
        assert record.target is not None
        vector = _link_vector(record.link, config=config)
        served = models.direct.predict(vector.indices)
        models.direct.update(
            vector.indices,
            page_label_probabilities(record.target.label),
            sample_weight=record.target.trust,
            served_prediction=served,
        )

    counts: Counter[str] = Counter()
    for record in one_hops:
        parent = _link_vector(record.parent_link, config=config)
        known = tuple(child for child in record.children if child.target is not None)
        if (
            record.observation_complete
            and record.eligible_child_count == len(record.children)
            and len(known) == len(record.children)
        ):
            target = _aggregate(
                tuple(
                    child.target.value for child in known if child.target is not None
                ),
                config=config,
            )
            label_trust = min(
                (child.target.trust for child in known if child.target is not None),
                default=1.0,
            )
            for family in (models.expansion_shadow, models.expansion_weak):
                served = family.predict(parent.indices)
                family.update(
                    parent.indices,
                    target,
                    sample_weight=label_trust,
                    served_prediction=served,
                )
            counts["exact_updates"] += 1
            continue

        grounded = _aggregate(
            tuple(child.target.value for child in known if child.target is not None),
            config=config,
        )
        if grounded >= config.policy.value.lower_bound_expansion_floor:
            counts["lower_bound_telemetry"] += 1
            continue
        selected = record.selected_child_id
        if selected is None or not record.children:
            counts["partial_authority"] += 1
            continue
        frozen = tuple(
            models.direct.predict(
                _link_vector(child.link, config=config).indices
            ).mean_expected_value
            for child in record.children
        )
        selected_index = next(
            index
            for index, child in enumerate(record.children)
            if child.child_id == selected
        )
        predicted_top = max(
            range(len(frozen)), key=lambda index: (frozen[index], -index)
        )
        if selected_index != predicted_top:
            counts["selected_not_prediction_top1"] += 1
            continue
        observed = record.children[selected_index]
        assert observed.target is not None
        dominance = top_dominance(
            frozen,
            selected_index,
            top_k=config.policy.value.aggregate_top_k,
            power=config.policy.value.aggregate_power,
        )
        corrected = correct_one_hop_values(
            frozen,
            selected_index,
            observed.target.value,
        )
        target = _aggregate(corrected, config=config)
        served = models.expansion_weak.predict(parent.indices)
        weight = weak_expansion_weight(
            served.trust,
            observed.target.trust,
            dominance,
            config.policy.value.weak_expansion_scale,
        )
        if weight == 0.0 or weight < config.policy.value.weak_expansion_min_weight:
            counts["weak_below_weight_floor"] += 1
            continue
        models.expansion_weak.update(
            parent.indices,
            target,
            sample_weight=weight,
            served_prediction=served,
            independent_label=False,
        )
        counts["weak_top1_updates"] += 1
    return {
        "input_counts": {
            "page": len(pages),
            "html_link_direct": len(directs),
            "one_hop": len(one_hops),
        },
        "one_hop": dict(sorted(counts.items())),
        "model_update_counts": dict(_update_counts(models)),
        "authoritative_provenance_snapshot": _provenance_snapshot(records),
    }


def _require_training_coverage(training: Mapping[str, object]) -> None:
    counts = training["input_counts"]
    assert isinstance(counts, Mapping)
    for kind in ("page", "html_link_direct", "one_hop"):
        if int(counts[kind]) == 0:
            raise _Unavailable(
                "training_evidence_missing",
                f"train contains no {kind} observations",
            )
    one_hop = training["one_hop"]
    assert isinstance(one_hop, Mapping)
    if int(one_hop.get("exact_updates", 0)) == 0:
        raise _Unavailable(
            "exact_expansion_training_missing",
            "train contains no exact one-hop model update",
        )
    if int(one_hop.get("weak_top1_updates", 0)) == 0:
        raise _Unavailable(
            "weak_expansion_training_missing",
            "train produced no eligible prediction-top1 weak update",
        )


def _replay(
    models: _Models,
    records: tuple[_Record, ...],
    *,
    config: ExperimentConfig,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    output: list[dict[str, object]] = []
    counts: Counter[str] = Counter()

    for record in records:
        if isinstance(record, _PageRecord):
            assert record.target is not None
            vector = _page_vector(record.document, config=config)
            prediction = models.page.predict(vector.indices).class_probabilities[0]
            output.append(
                {
                    **_common_output(record.common),
                    "kind": "page",
                    "noisy": record.noisy,
                    "gold_label": record.target.label.value,
                    "strong_gold": record.target.label is TopicPageLabel.STRONG,
                    "human_label": _latest_source_label(
                        record.target,
                        PageLabelSource.HUMAN,
                    ),
                    "llm_label": _latest_source_label(
                        record.target,
                        PageLabelSource.LLM,
                    ),
                    "prediction": prediction,
                }
            )
            counts["page"] += 1
        elif isinstance(record, _DirectRecord):
            assert record.target is not None
            vector = _link_vector(record.link, config=config)
            output.append(
                {
                    **_common_output(record.common),
                    "kind": "html_link_direct",
                    "ranking_id": record.ranking_id,
                    "rank_k": record.rank_k,
                    "gold_direct_value": record.target.value,
                    "high_value": (
                        record.target.value >= config.direct_high_value_cutoff
                    ),
                    "fetched": record.fetched,
                    "prediction": models.direct.predict(
                        vector.indices
                    ).mean_expected_value,
                    "baseline_prediction": _keyword_prediction(
                        record.link, config.matcher
                    ),
                }
            )
            counts["html_link_direct"] += 1
        elif isinstance(record, _OneHopRecord):
            _replay_one_hop(output, counts, record, models=models, config=config)

    admissions = tuple(
        record for record in records if isinstance(record, _AdmissionRecord)
    )
    admission_records, admission_diagnostics = _replay_admission(
        admissions,
        models=models,
        config=config,
    )
    output.extend(admission_records)
    counts["admission"] += len(admission_records)

    urgencies = tuple(
        record for record in records if isinstance(record, _UrgencyRecord)
    )
    urgency_records, urgency_diagnostics = _replay_urgency(urgencies, config=config)
    output.extend(urgency_records)
    counts["urgency"] += len(urgency_records)

    throughput = tuple(
        record for record in records if isinstance(record, _ThroughputRecord)
    )
    counts["feature_throughput_workload"] += len(throughput)
    return output, {
        "output_counts": dict(sorted(counts.items())),
        "authoritative_provenance_snapshot": _provenance_snapshot(records),
        "admission": admission_diagnostics,
        "urgency": urgency_diagnostics,
        "throughput": {
            "workload_count": len(throughput),
            "candidate_operation_count": sum(
                len(record.candidate_links) for record in throughput
            ),
            "measurement_artifact_required": True,
        },
    }


def _replay_sealed_inputs(
    models: _Models,
    records: tuple[_Record, ...],
    *,
    config: ExperimentConfig,
) -> tuple[dict[str, object], ...]:
    output: list[dict[str, object]] = []
    for record in records:
        if isinstance(record, _PageRecord):
            vector = _page_vector(record.document, config=config)
            output.append(
                _sealed_output(
                    record.common.record_id,
                    kind="page",
                    prediction=models.page.predict(vector.indices).class_probabilities[0],
                )
            )
        elif isinstance(record, _DirectRecord):
            vector = _link_vector(record.link, config=config)
            output.append(
                _sealed_output(
                    record.common.record_id,
                    kind="html_link_direct",
                    prediction=models.direct.predict(
                        vector.indices
                    ).mean_expected_value,
                    baseline_prediction=_keyword_prediction(
                        record.link, config.matcher
                    ),
                )
            )
        elif isinstance(record, _OneHopRecord):
            prediction = _one_hop_prediction_payload(
                record,
                models=models,
                config=config,
            )
            output.append(
                _sealed_output(
                    record.common.record_id,
                    kind="one_hop",
                    **prediction,
                )
            )

    admissions = tuple(
        record for record in records if isinstance(record, _AdmissionRecord)
    )
    admission_rows = _admission_decisions(
        admissions,
        models=models,
        config=config,
    )
    for item in admission_rows:
        record = _admission_record(item)
        normal = bool(item["normal"])
        fast = bool(item["fast"])
        output.append(
            _sealed_output(
                record.common.record_id,
                kind="admission",
                normal_admitted=normal,
                fast_override=fast,
                final_admitted=normal or fast,
            )
        )

    urgencies = tuple(
        record for record in records if isinstance(record, _UrgencyRecord)
    )
    urgency_rows, _diagnostics = _replay_urgency(urgencies, config=config)
    by_source: dict[str, dict[str, object]] = {
        record.common.record_id: _sealed_output(
            record.common.record_id,
            kind="urgency",
            round_id=record.round_id,
            candidate_id=record.candidate_id,
            restart=record.restart,
            urgency=None,
            selected=None,
            threshold_round=None,
            age_seconds=None,
            network_failure_count=record.network_failure_count,
            process_failure_count=record.process_failure_count,
            never_attempted=False,
            starved=None,
            threshold_round_observation=False,
            threshold_reachable=None,
            threshold_after=None,
            considered_count=None,
            selected_count=None,
            target_count=None,
            direction_correct=None,
        )
        for record in urgencies
    }
    for row in urgency_rows:
        metric_id = str(row["record_id"])
        if row["sample_type"] == "candidate":
            by_source[metric_id].update(
                urgency=row["urgency"],
                selected=row["selected"],
                threshold_round=row["threshold_round"],
                age_seconds=row["age_seconds"],
            )
        elif metric_id.endswith("::never-attempted"):
            source = metric_id.removesuffix("::never-attempted")
            by_source[source]["never_attempted"] = True
            by_source[source]["starved"] = row["starved"]
        elif metric_id.startswith("urgency-round::"):
            round_id = metric_id.removeprefix("urgency-round::")
            source = min(
                record.common.record_id
                for record in urgencies
                if record.round_id == round_id
            )
            by_source[source]["threshold_round_observation"] = True
            by_source[source]["threshold_reachable"] = row["threshold_reachable"]
            by_source[source]["threshold_after"] = row["threshold_after"]
            by_source[source]["considered_count"] = row["considered_count"]
            by_source[source]["selected_count"] = row["selected_count"]
            by_source[source]["target_count"] = row["target_count"]
            by_source[source]["direction_correct"] = row["direction_correct"]
        else:  # pragma: no cover - urgency replay owns this closed shape.
            raise RuntimeError("urgency replay emitted an unknown identity")
    output.extend(by_source.values())

    for record in records:
        if not isinstance(record, _ThroughputRecord):
            continue
        output.append(
            _sealed_output(
                record.common.record_id,
                kind="feature_throughput",
                candidate_count=len(record.candidate_links),
            )
        )
    output.sort(key=lambda row: str(row["output_id"]))
    identities = [row["output_id"] for row in output]
    if len(identities) != len(set(identities)):
        raise RuntimeError("sealed replay emitted duplicate output identity")
    return tuple(output)


def _sealed_output(
    source_record_id: str,
    *,
    kind: str,
    **derived: object,
) -> dict[str, object]:
    return {
        "profile": SEALED_OUTPUT_ROW_PROFILE,
        "output_id": f"{kind}::{source_record_id}",
        "source_record_id": source_record_id,
        "kind": kind,
        **derived,
    }


def _replay_one_hop(
    output: list[dict[str, object]],
    counts: Counter[str],
    record: _OneHopRecord,
    *,
    models: _Models,
    config: ExperimentConfig,
) -> None:
    prediction = _one_hop_prediction_payload(
        record,
        models=models,
        config=config,
    )
    gold = {
        "children": [
            {
                "child_id": child.child_id,
                "direct_value": (None if child.target is None else child.target.value),
                "direct_trust": (None if child.target is None else child.target.trust),
            }
            for child in record.children
        ],
        "selected_child_id": record.selected_child_id,
        "eligible_child_count": record.eligible_child_count,
        "observation_complete": record.observation_complete,
        "intent": record.intent,
    }
    start = len(output)
    _join_sealed_one_hop(
        output,
        record.common,
        gold,
        prediction,
        config=config,
    )
    emitted = output[start:]
    if not emitted:
        counts["one_hop_partial_authority"] += 1
    for row in emitted:
        sample_type = str(row["sample_type"])
        counts[f"one_hop_{sample_type}"] += 1


def _one_hop_prediction_payload(
    record: _OneHopRecord,
    *,
    models: _Models,
    config: ExperimentConfig,
) -> dict[str, object]:
    vector = _link_vector(record.parent_link, config=config)
    shadow_prediction = models.expansion_shadow.predict(vector.indices)
    weak_prediction = models.expansion_weak.predict(vector.indices)
    shadow = shadow_prediction.mean_expected_value
    weak = weak_prediction.mean_expected_value
    return {
        "prediction": weak,
        "shadow_prediction": shadow,
        "weak_prediction": weak,
        "shadow_decision": shadow >= config.expansion_decision_threshold,
        "active_decision": weak >= config.expansion_decision_threshold,
        "child_direct_predictions": [
            {
                "child_id": child.child_id,
                "prediction": models.direct.predict(
                    _link_vector(child.link, config=config).indices
                ).mean_expected_value,
            }
            for child in record.children
        ],
        "expansion_trust": weak_prediction.trust,
    }


def _replay_admission(
    records: tuple[_AdmissionRecord, ...],
    *,
    models: _Models,
    config: ExperimentConfig,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    evaluated = _admission_decisions(records, models=models, config=config)
    output: list[dict[str, object]] = []
    policies: dict[str, list[bool]] = {
        "all_admit": [],
        "keyword_rule": [],
        "direct_model": [],
        "direct_plus_expansion_shadow": [],
        "optimistic_bonus": [],
        "normal_plus_fast_override": [],
    }
    high_values: list[bool] = []
    threshold = config.policy.admission.threshold
    for item in evaluated:
        record = _admission_record(item)
        assert record.target is not None
        high_value = record.target.label is TopicPageLabel.STRONG
        normal = bool(item["normal"])
        fast = bool(item["fast"])
        final = normal or fast
        high_values.append(high_value)
        policies["all_admit"].append(True)
        policies["keyword_rule"].append(bool(item["keyword"]))
        policies["direct_model"].append(float(item["direct_prediction"]) >= threshold)
        policies["direct_plus_expansion_shadow"].append(
            float(item["direct_expansion_prediction"]) >= threshold
        )
        policies["optimistic_bonus"].append(normal)
        policies["normal_plus_fast_override"].append(final)
        output.append(
            {
                **_common_output(record.common),
                "kind": "admission",
                "high_value": high_value,
                "cost_units": record.cost_units,
                "disabled_baseline_admitted": True,
                "normal_admitted": normal,
                "fast_override": fast,
                "final_admitted": final,
            }
        )
    return output, {
        "candidate_count": len(records),
        "high_value_count": sum(high_values),
        "baselines": {
            name: _recall_summary(high_values, decisions)
            for name, decisions in policies.items()
        },
    }


def _admission_decisions(
    records: tuple[_AdmissionRecord, ...],
    *,
    models: _Models,
    config: ExperimentConfig,
) -> list[dict[str, object]]:
    evaluated: list[dict[str, object]] = []
    for record in records:
        vector = _link_vector(record.link, config=config)
        direct = models.direct.predict(vector.indices)
        expansion = models.expansion_shadow.predict(vector.indices)
        assessment = assess_admission_values(
            threshold=config.policy.admission.threshold,
            floor=config.policy.admission.floor,
            cold_exploration=config.policy.admission.cold_exploration,
            mature_exploration=config.policy.admission.mature_exploration,
            learning_available=True,
            predicted_total=direct.mean_expected_value,
            trust=direct.trust,
            exploration_bonus=config.policy.admission.cold_exploration,
        )
        draw = _stable_uniform(config.seed, "admission", record.common.record_id)
        normal = sample_admission_probability(assessment, draw=lambda: draw)
        keyword = bool(_keyword_prediction(record.link, config.matcher))
        evaluated.append(
            {
                "record": record,
                "direct_prediction": direct.mean_expected_value,
                "expansion_prediction": expansion.mean_expected_value,
                "direct_expansion_prediction": url_value(
                    direct.mean_expected_value,
                    expansion.mean_expected_value,
                ),
                "trust": direct.trust,
                "keyword": keyword,
                "normal": normal,
                "fast": False,
            }
        )

    by_batch: dict[str, list[dict[str, object]]] = defaultdict(list)
    for item in evaluated:
        record = item["record"]
        assert isinstance(record, _AdmissionRecord)
        by_batch[record.batch_id].append(item)
    for batch_id, batch in sorted(by_batch.items()):
        batch.sort(key=lambda item: _admission_record(item).common.record_id)
        candidates = tuple(
            FastFeedbackCandidate(index, _admission_record(item).history)
            for index, item in enumerate(batch)
        )
        rng = random.Random(_stable_seed(config.seed, "fast-feedback", batch_id))
        choice = select_fast_feedback(
            candidates,
            fast_feedback_probability=config.policy.fast_feedback.fast_feedback_probability,
            uniform_exploration_probability=(
                config.policy.fast_feedback.uniform_exploration_probability
            ),
            rng=rng,
        )
        if choice is not None and not bool(batch[choice]["normal"]):
            batch[choice]["fast"] = True
    return evaluated


def _admission_record(item: Mapping[str, object]) -> _AdmissionRecord:
    record = item["record"]
    assert isinstance(record, _AdmissionRecord)
    return record


def _recall_summary(
    high_values: list[bool],
    decisions: list[bool],
) -> dict[str, int | float | None]:
    high_count = sum(high_values)
    recovered = sum(
        high and admitted for high, admitted in zip(high_values, decisions, strict=True)
    )
    return {
        "admitted_count": sum(decisions),
        "high_value_count": high_count,
        "high_value_recall_at_admitted_count": (
            None if high_count == 0 else recovered / high_count
        ),
    }


def _replay_urgency(
    records: tuple[_UrgencyRecord, ...],
    *,
    config: ExperimentConfig,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    if not records:
        return [], {
            "round_count": 0,
            "restart_round_count": 0,
            "unreachable_round_count": 0,
            "never_attempted_candidate_count": 0,
            "failure_invariance": None,
            "failure_invariance_pair_count": 0,
            "failure_invariance_violation_count": 0,
            "age_recovery_pair_count": 0,
            "age_recovery_violation_count": 0,
            "restart_reuse_violation_count": 0,
            "threshold_direction_violation_count": 0,
        }
    sweep = config.policy.sweep
    urgency_parameters = UrgencyParameters(
        urgency_max=URGENCY_MAX,
        interest_floor=sweep.interest_floor,
        uncertainty_weight=sweep.uncertainty_weight,
        base_interval_seconds=sweep.base_interval_seconds,
        completion_exponent=sweep.completion_exponent,
        urgency_scale=sweep.urgency_scale,
    )
    threshold_parameters = ThresholdParameters(
        threshold_min=sweep.threshold_min,
        urgency_max=URGENCY_MAX,
        target_fraction=sweep.target_fraction,
        adapt_rate=sweep.adapt_rate,
        deadband=sweep.deadband,
        min_change_factor=sweep.min_change_factor,
        max_change_factor=sweep.max_change_factor,
    )
    rounds: dict[str, list[_UrgencyRecord]] = defaultdict(list)
    for record in records:
        rounds[record.round_id].append(record)
    ordered = sorted(
        rounds.items(),
        key=lambda item: (min(row.sweep_started_at for row in item[1]), item[0]),
    )
    threshold = sweep.threshold_initial
    output: list[dict[str, object]] = []
    traces: dict[str, list[tuple[int, _UrgencyRecord, int, bool]]] = defaultdict(list)
    age_pairs: dict[tuple[object, ...], list[tuple[int, int]]] = defaultdict(list)
    failure_pairs: dict[tuple[object, ...], list[tuple[tuple[int, int], int]]] = (
        defaultdict(list)
    )
    restart_violations = 0
    direction_violations = 0
    restart_round_count = 0
    unreachable_round_count = 0
    round_details: list[dict[str, object]] = []
    for round_index, (round_id, candidates) in enumerate(ordered):
        starts = {row.sweep_started_at for row in candidates}
        restarts = {row.restart for row in candidates}
        candidate_ids = {row.candidate_id for row in candidates}
        if (
            len(starts) != 1
            or len(restarts) != 1
            or len(candidate_ids) != len(candidates)
        ):
            raise ValueError(
                f"urgency round {round_id!r} must have one start/restart and unique candidates"
            )
        restart = next(iter(restarts))
        round_threshold = threshold
        controller = RoundThresholdController(
            threshold_round=round_threshold,
            recovered_round=restart,
        )
        observed_urgencies: list[int] = []
        round_candidate_outputs: list[tuple[_UrgencyRecord, dict[str, object]]] = []
        for record in sorted(candidates, key=lambda item: item.candidate_id):
            state = UrlUrgencyState(
                score=record.score,
                uncertainty=record.uncertainty,
                processing_completed_count=record.processing_completed_count,
                last_processing_attempted_at=record.last_processing_attempted_at,
                last_fetch_attempted_at=record.last_fetch_attempted_at,
                sweep_started_at=record.sweep_started_at,
            )
            urgency = fetch_urgency(state, urgency_parameters)
            admitted = urgency >= round_threshold
            observed_urgencies.append(urgency)
            controller = replace(
                controller,
                considered_count=controller.considered_count + 1,
                selected_count=controller.selected_count + int(admitted),
            )
            effective_last = max(
                value
                for value in (
                    record.last_processing_attempted_at,
                    record.last_fetch_attempted_at,
                    0,
                )
                if value is not None
            )
            observation = record.scheduler_observation
            candidate_output = {
                **_common_output(record.common),
                "kind": "urgency",
                "sample_type": "candidate",
                "round_id": round_id,
                "candidate_id": record.candidate_id,
                "restart": restart,
                "urgency": urgency,
                "selected": admitted,
                "threshold_round": round_threshold,
                "age_seconds": max(
                    0,
                    record.sweep_started_at - effective_last,
                ),
                "network_failure_count": record.network_failure_count,
                "process_failure_count": record.process_failure_count,
                "baseline_selected": (
                    None if observation is None else observation.hard_eligible
                ),
                "reference_revisit_interval_seconds": (
                    None
                    if observation is None
                    else observation.reference_revisit_interval_seconds
                ),
                "rollover_observation": (
                    None
                    if observation is None
                    else _scheduler_observation_payload(observation)["rollover"]
                ),
                "rollover_consistent": None,
            }
            output.append(candidate_output)
            round_candidate_outputs.append((record, candidate_output))
            traces[record.candidate_id].append((round_index, record, urgency, admitted))
            age_signature = (
                record.candidate_id,
                record.score,
                record.uncertainty,
                record.processing_completed_count,
                record.last_processing_attempted_at,
                record.last_fetch_attempted_at,
            )
            age_pairs[age_signature].append((record.sweep_started_at, urgency))
            failure_signature = (
                record.candidate_id,
                record.score,
                record.uncertainty,
                record.processing_completed_count,
                record.last_processing_attempted_at,
                record.last_fetch_attempted_at,
                record.sweep_started_at,
            )
            failure_pairs[failure_signature].append(
                (
                    (record.network_failure_count, record.process_failure_count),
                    urgency,
                )
            )
        round_reachable = any(
            urgency >= round_threshold for urgency in observed_urgencies
        )
        if not round_reachable:
            unreachable_round_count += 1
        if restart:
            restart_round_count += 1
        round_common = _common_output(
            min(candidates, key=lambda item: item.common.record_id).common
        )
        round_common["record_id"] = f"urgency-round::{round_id}"
        next_threshold = controller.next_threshold(threshold_parameters)
        target = controller.target_count(threshold_parameters)
        ratio = (controller.selected_count + 1) / (target + 1)
        if restart:
            direction_correct = next_threshold == round_threshold
        elif 1.0 - sweep.deadband <= ratio <= 1.0 + sweep.deadband:
            direction_correct = next_threshold == round_threshold
        elif ratio > 1.0 + sweep.deadband:
            direction_correct = next_threshold >= round_threshold
        else:
            direction_correct = next_threshold <= round_threshold
        for record, candidate_output in round_candidate_outputs:
            observation = record.scheduler_observation
            rollover = None if observation is None else observation.rollover
            if rollover is None:
                continue
            candidate_output["rollover_consistent"] = (
                rollover.cursor_before == rollover.fixed_tail_before
                and rollover.cursor_after == SWEEP_START_CURSOR
                and rollover.fixed_tail_after == rollover.max_url_id_at_rollover
                and rollover.threshold_after == next_threshold
                and rollover.policy_version_after
                == config.policy.urgency_policy_state
            )
        output.append(
            {
                **round_common,
                "kind": "urgency",
                "sample_type": "threshold_round",
                "threshold_reachable": round_reachable,
                "restart": restart,
                "threshold_before": round_threshold,
                "threshold_after": next_threshold,
                "considered_count": controller.considered_count,
                "selected_count": controller.selected_count,
                "target_count": target,
                "direction_correct": direction_correct,
            }
        )
        if not direction_correct:
            direction_violations += 1
        if restart and next_threshold != round_threshold:
            restart_violations += 1
        round_details.append(
            {
                "round_id": round_id,
                "restart": restart,
                "threshold_before": round_threshold,
                "considered_count": controller.considered_count,
                "selected_count": controller.selected_count,
                "target_count": target,
                "threshold_after": next_threshold,
                "direction_correct": direction_correct,
                "threshold_reachable": round_reachable,
            }
        )
        threshold = next_threshold

    never_count = 0
    for observations in traces.values():
        observations.sort(key=lambda item: item[0])
        first = observations[0][1]
        if first.last_processing_attempted_at is not None:
            continue
        never_count += 1
        common = _common_output(first.common)
        common["record_id"] = f"{first.common.record_id}::never-attempted"
        output.append(
            {
                **common,
                "kind": "urgency",
                "sample_type": "never_attempted_candidate",
                "starved": not any(item[3] for item in observations),
            }
        )

    recovery_violations = 0
    recovery_pair_count = 0
    for observations in age_pairs.values():
        observations.sort()
        for (earlier_time, earlier_urgency), (later_time, later_urgency) in zip(
            observations,
            observations[1:],
            strict=False,
        ):
            if later_time <= earlier_time:
                continue
            recovery_pair_count += 1
            if later_urgency < earlier_urgency:
                recovery_violations += 1
    comparable_failure_pairs = 0
    failure_violations = 0
    for observations in failure_pairs.values():
        for index, (left_failures, left_urgency) in enumerate(observations):
            for right_failures, right_urgency in observations[index + 1 :]:
                if left_failures == right_failures:
                    continue
                comparable_failure_pairs += 1
                if left_urgency != right_urgency:
                    failure_violations += 1
    return output, {
        "round_count": len(ordered),
        "restart_round_count": restart_round_count,
        "unreachable_round_count": unreachable_round_count,
        "never_attempted_candidate_count": never_count,
        "failure_invariance": (
            None if comparable_failure_pairs == 0 else failure_violations == 0
        ),
        "failure_invariance_pair_count": comparable_failure_pairs,
        "failure_invariance_violation_count": failure_violations,
        "failure_fact_count": sum(
            row.network_failure_count + row.process_failure_count for row in records
        ),
        "age_recovery_pair_count": recovery_pair_count,
        "age_recovery_violation_count": recovery_violations,
        "restart_reuse_violation_count": restart_violations,
        "threshold_direction_violation_count": direction_violations,
        "rounds": round_details,
        "final_threshold": threshold,
    }


def _require_validation_coverage(diagnostics: Mapping[str, object]) -> None:
    counts = diagnostics["output_counts"]
    assert isinstance(counts, Mapping)
    required = {
        "page": "page validation observations",
        "html_link_direct": "direct-link validation observations",
        "one_hop_exact": "exact one-hop validation observations",
        "one_hop_lower_bound": "saturated lower-bound telemetry",
        "one_hop_weak_evaluation": "independent exact weak evaluation",
        "admission": "admission replay observations",
        "urgency": "urgency replay outcomes",
        "feature_throughput_workload": "feature throughput workloads",
    }
    for key, description in required.items():
        if int(counts.get(key, 0)) == 0:
            raise _Unavailable(
                "validation_evidence_missing",
                f"validation produced no {description}",
            )
    admission = diagnostics["admission"]
    assert isinstance(admission, Mapping)
    if int(admission["high_value_count"]) == 0:
        raise _Unavailable(
            "admission_high_value_gold_missing",
            "validation admission replay has no high-value gold",
        )
    urgency = diagnostics["urgency"]
    assert isinstance(urgency, Mapping)
    if int(urgency["never_attempted_candidate_count"]) == 0:
        raise _Unavailable(
            "urgency_never_attempted_evidence_missing",
            "validation urgency replay has no never-attempted candidate",
        )
    if int(urgency["failure_invariance_pair_count"]) == 0:
        raise _Unavailable(
            "urgency_failure_pair_evidence_missing",
            "validation urgency replay has no same-state/different-failure pair",
        )
    if urgency["failure_invariance"] is not True:
        raise _Unavailable(
            "urgency_failure_invariance_violated",
            "network/process failure facts changed urgency for a paired state",
        )
    if int(urgency["age_recovery_pair_count"]) == 0:
        raise _Unavailable(
            "urgency_age_recovery_evidence_missing",
            "validation urgency replay has no comparable increasing-age pair",
        )
    if int(urgency["age_recovery_violation_count"]) != 0:
        raise _Unavailable(
            "urgency_age_recovery_violated",
            "urgency decreased as an otherwise identical candidate aged",
        )
    if int(urgency["restart_round_count"]) == 0:
        raise _Unavailable(
            "urgency_restart_evidence_missing",
            "validation urgency replay has no recovered round",
        )
    if int(urgency["restart_reuse_violation_count"]) != 0:
        raise _Unavailable(
            "urgency_restart_reuse_violated",
            "a recovered round changed its persisted threshold",
        )
    if int(urgency["threshold_direction_violation_count"]) != 0:
        raise _Unavailable(
            "urgency_threshold_direction_violated",
            "threshold adaptation moved in the wrong observed direction",
        )
    if int(urgency["unreachable_round_count"]) != 0:
        raise _Unavailable(
            "urgency_threshold_unreachable",
            "at least one replay round had no observed urgency reaching threshold",
        )


def _page_vector(document: str, *, config: ExperimentConfig) -> PageFeatureVector:
    extraction = extract_page_features(
        document,
        approved_terms=(*config.matcher.primary_terms, *config.matcher.approved_terms),
        negative_terms=config.matcher.negative_terms,
    )
    if not extraction.vector.has_sufficient_label_evidence:
        raise _Unavailable(
            "page_feature_evidence_insufficient",
            "a labeled page lacks sufficient immutable text/DOM evidence",
        )
    return extraction.vector


def _link_vector(
    evidence: _HtmlLinkEvidence,
    *,
    config: ExperimentConfig,
) -> LinkFeatureVector:
    return extract_html_link_features(
        evidence,
        source_direct_score=evidence.source_direct_score,
        matcher=config.matcher,
    )


def _aggregate(values: tuple[float | None, ...], *, config: ExperimentConfig) -> float:
    if any(value is None for value in values):  # pragma: no cover - caller invariant.
        raise AssertionError("aggregate received an unknown child")
    return aggregate_one_hop(
        (float(value) for value in values),
        top_k=config.policy.value.aggregate_top_k,
        power=config.policy.value.aggregate_power,
        saturation=config.policy.value.aggregate_saturation,
    )


def _keyword_prediction(
    evidence: _HtmlLinkEvidence,
    matcher: KeywordMatcherSnapshot,
) -> float:
    text = " ".join(
        value
        for value in (
            evidence.anchor_text,
            evidence.surrounding_text,
            evidence.left_context,
            evidence.right_context,
            evidence.container_text,
        )
        if value
    )
    matched = matcher.match(text)
    return float(matched.has_positive and not matched.negative_hits)


def _model_snapshot(models: _Models) -> dict[str, object]:
    payload: dict[str, object] = {}
    for name, family in models.named():
        with family.serialization_guard():
            feature_schema = family.ensemble.feature_schema
            if any(
                coordinate.feature_schema != feature_schema
                for member in family.ensemble.members
                for coordinate in member.coordinates
            ):
                raise RuntimeError("frozen model members have inconsistent feature schemas")
            payload[name] = {
                "family": family.name.value,
                "lineage": family.lineage,
                "feature_schema": feature_schema.payload(),
                "sample_count": family.ensemble.sample_count,
                "bootstrap_phase": family.ensemble.bootstrap_phase,
                "class_count": family.ensemble.class_count,
                "max_features": family.ensemble.max_features,
                "max_feature_bytes": family.ensemble.max_feature_bytes,
                "feature_order": list(family.ensemble.feature_order),
                "calibration": family.calibration.payload(),
                "members": [
                    [{
                        "alpha": coordinate.alpha,
                        "beta": coordinate.beta,
                        "l1": coordinate.l1,
                        "l2": coordinate.l2,
                        "z": [[key, value] for key, value in sorted(coordinate.z.items())],
                        "n": [[key, value] for key, value in sorted(coordinate.n.items())],
                        "feature_observations": [
                            [key, value]
                            for key, value in sorted(coordinate.feature_observations.items())
                        ],
                        "update_count": coordinate.update_count,
                        "independent_count": coordinate.independent_count,
                        "correct_count": coordinate.correct_count,
                        "absolute_error_sum": coordinate.absolute_error_sum,
                    } for coordinate in member.coordinates]
                    for member in family.ensemble.members
                ],
            }
    return payload


def _same_model_snapshot(left: object, right: object) -> bool:
    """Compare detached model state with canonical JSON's scalar semantics."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_model_snapshot(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same_model_snapshot(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, float):
        return (
            isfinite(left)
            and left == right
            and (left != 0.0 or copysign(1.0, left) == copysign(1.0, right))
        )
    return left == right


def _update_counts(models: _Models) -> tuple[tuple[str, int], ...]:
    return tuple((name, family.update_counter) for name, family in models.named())


def _stable_seed(seed: str, *parts: str) -> int:
    # Length framing preserves every UTF-8 byte and field boundary. A leading
    # nonzero byte makes conversion to an integer reversible, including NULs.
    fields = (value.encode("utf-8") for value in (seed, *parts))
    payload = b"\x01" + b"".join(
        len(value).to_bytes(8, "big") + value for value in fields
    )
    return int.from_bytes(payload, "big")


def _stable_uniform(seed: str, *parts: str) -> float:
    return random.Random(_stable_seed(seed, *parts)).random()


__all__ = ["PreparedThroughputWorkload"]
