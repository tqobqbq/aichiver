from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicLinkObservation,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.scoring.topic_scorer_versions import (
    DEFAULT_TOPIC_SCORER_PARAMETERS,
    scorer_parameters_to_json,
)


class TopicLearningService:
    minimum_examples = 4

    def create_learning_run(
        self,
        db: Session,
        *,
        limit: int = 100,
        auto_activate: bool = True,
        base_scorer_version: str | None = None,
    ) -> dict[str, object]:
        base_scorer_version = base_scorer_version or DEFAULT_TOPIC_SCORER_PARAMETERS.version
        now = datetime.now(UTC)
        examples = self._training_examples(db, limit=limit, scorer_version=base_scorer_version)
        snapshot = self._training_snapshot(examples, limit=limit, scorer_version=base_scorer_version)

        run = TopicLearningRun(
            status="created",
            base_scorer_version=base_scorer_version,
            training_snapshot_json=snapshot,
        )
        db.add(run)
        db.flush()

        created_event = self._event(
            "topic_learning_run_created",
            scorer_version=base_scorer_version,
            effective_at=now,
            after_json={"status": "created", "base_scorer_version": base_scorer_version},
            evidence_json={"limit": limit, "training_snapshot": snapshot},
        )
        db.add(created_event)
        db.flush()
        run.created_event_id = created_event.id

        candidate_parameters = self._candidate_parameters(examples, base_scorer_version=base_scorer_version)
        candidate_version = self._candidate_version(base_scorer_version, run.id)
        evaluation_report = self._evaluation_report(
            examples,
            candidate_parameters=candidate_parameters,
            candidate_version=candidate_version,
            base_scorer_version=base_scorer_version,
        )
        activation_decision = self._activation_decision(
            evaluation_report,
            auto_activate=auto_activate,
        )
        evaluation_report["activation_decision"] = activation_decision

        candidate_event = self._event(
            "topic_scorer_candidate_created",
            scorer_version=candidate_version,
            effective_at=now,
            before_json={"scorer_version": base_scorer_version},
            after_json={"scorer_version": candidate_version, "parameters": candidate_parameters},
            evidence_json={"learning_run_id": run.id, "evaluation_report": evaluation_report},
        )
        db.add(candidate_event)
        db.flush()

        activated = bool(activation_decision["activated"])
        if activated:
            self._deactivate_active_scorers(db, scorer_kind="rule_weighted_topic_link")
        scorer = TopicScorerVersion(
            version=candidate_version,
            status="active" if activated else "rejected",
            base_version=base_scorer_version,
            scorer_kind="rule_weighted_topic_link",
            weights_json=dict(candidate_parameters["weights"]),
            thresholds_json=dict(candidate_parameters["thresholds"]),
            evaluation_report_json=evaluation_report,
            created_by_event_id=candidate_event.id,
            activated_at=now if activated else None,
            metadata_json={"learning_run_id": run.id},
        )
        db.add(scorer)

        run.status = "auto_activated" if activated else "rejected"
        run.candidate_scorer_version = candidate_version
        run.evaluation_report_json = evaluation_report
        run.auto_activation_decision_json = activation_decision
        run.finished_at = now

        if activated:
            db.add(
                self._event(
                    "topic_scorer_auto_activated",
                    scorer_version=candidate_version,
                    effective_at=now,
                    before_json={"scorer_version": base_scorer_version},
                    after_json={"scorer_version": candidate_version, "status": "active"},
                    evidence_json={"learning_run_id": run.id, "activation_decision": activation_decision},
                )
            )

        db.commit()
        return self._serialize_learning_run(run)

    def list_learning_runs(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(TopicLearningRun).order_by(TopicLearningRun.created_at.desc(), TopicLearningRun.id.desc()).limit(limit).all()
        return [self._serialize_learning_run(row) for row in rows]

    def list_scorer_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicScorerVersion)
            .order_by(TopicScorerVersion.created_at.desc(), TopicScorerVersion.id.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_scorer_version(row) for row in rows]

    def activate_scorer_version(
        self,
        db: Session,
        *,
        scorer_version_id: int,
        reviewer: str | None,
    ) -> dict[str, object] | None:
        scorer = db.query(TopicScorerVersion).filter(TopicScorerVersion.id == scorer_version_id).one_or_none()
        if scorer is None:
            return None

        now = datetime.now(UTC)
        self._deactivate_active_scorers(db, scorer_kind=scorer.scorer_kind)
        scorer.status = "active"
        scorer.activated_at = now
        db.add(
            FrontierLearningEvent(
                event_type="topic_scorer_manually_activated",
                source="human",
                reviewed=True,
                reviewed_at=now,
                reviewer=reviewer,
                review_status="accepted",
                scorer_version=scorer.version,
                effective_at=now,
                after_json={"scorer_version": scorer.version, "status": "active"},
                evidence_json={"scorer_version_id": scorer.id},
            )
        )
        db.commit()
        return self._serialize_scorer_version(scorer)

    def list_branch_yield_metrics(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(BranchYieldMetric).order_by(BranchYieldMetric.yield_score.desc()).limit(limit).all()
        return [self._serialize_branch_yield_metric(row) for row in rows]

    def recompute_branch_yield_metrics(
        self,
        db: Session,
        *,
        observations: list[TopicLinkObservation] | None = None,
        labels_by_url_id: dict[int, str | TopicPageLabel] | None = None,
        scorer_version: str | None = None,
    ) -> dict[str, object]:
        scorer_version = scorer_version or DEFAULT_TOPIC_SCORER_PARAMETERS.version
        if observations is None:
            observations = self._topic_link_observations_for_scorer(db, scorer_version=scorer_version)
        else:
            observations = [
                observation
                for observation in observations
                if self._observation_scorer_version(observation) == scorer_version
            ]
        if labels_by_url_id is None:
            labels_by_url_id = self._labels_by_url_id(db, observations)

        groups: dict[tuple[str, str], dict[str, object]] = {}
        for observation in observations:
            target_parts = urlsplit(observation.target_url)
            host_key = target_parts.netloc.lower()
            path_signature = self._path_signature(target_parts.path)
            score = self._observation_hit_score(observation)
            label = self._label_value(labels_by_url_id.get(observation.target_url_id or -1))

            scope_specs = [
                (
                    "source_url",
                    str(observation.source_url_id) if observation.source_url_id is not None else observation.source_url,
                    {
                        "source_url_id": observation.source_url_id,
                    },
                )
            ]
            if host_key:
                scope_specs.append(
                    (
                        "host",
                        host_key,
                        {
                            "host_key": host_key,
                        },
                    )
                )
                scope_specs.append(
                    (
                        "path_signature",
                        path_signature,
                        {
                            "path_signature": path_signature,
                        },
                    )
                )
            for scope_type, scope_key, attrs in scope_specs:
                group = groups.setdefault(
                    (scope_type, scope_key),
                    {
                        "scope_type": scope_type,
                        "scope_key": scope_key,
                        "source_url_id": attrs.get("source_url_id"),
                        "host_key": attrs.get("host_key"),
                        "path_signature": attrs.get("path_signature"),
                        "scores": [],
                        "labels": Counter(),
                        "last_observed_at": None,
                    },
                )
                group["scores"].append(score)
                group["labels"][label] += 1
                observed_at = getattr(observation, "created_at", None)
                if observed_at and (
                    group["last_observed_at"] is None or observed_at > group["last_observed_at"]
                ):
                    group["last_observed_at"] = observed_at

        existing_metrics = self._existing_branch_metrics(db, scorer_version)
        for key, group in groups.items():
            metric = existing_metrics.get(key)
            if metric is None:
                metric = BranchYieldMetric()
                db.add(metric)
            self._apply_branch_metric_values(metric, group, scorer_version=scorer_version)

        db.add(
            self._event(
                "branch_yield_metrics_updated",
                scorer_version=scorer_version,
                effective_at=datetime.now(UTC),
                evidence_json={"metric_count": len(groups)},
            )
        )
        db.commit()
        return {"metric_count": len(groups), "scorer_version": scorer_version}

    def _topic_link_observations_for_scorer(
        self,
        db: Session,
        *,
        scorer_version: str,
    ) -> list[TopicLinkObservation]:
        return (
            db.query(TopicLinkObservation)
            .filter(TopicLinkObservation.score_json["scorer_version"].as_string() == scorer_version)
            .order_by(TopicLinkObservation.created_at.desc(), TopicLinkObservation.id.desc())
            .limit(1000)
            .all()
        )

    def _training_examples(
        self,
        db: Session,
        *,
        limit: int,
        scorer_version: str,
    ) -> list[dict[str, object]]:
        rows = (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )
        return [
            self._serialize_training_example(label, url, state, scorer_version=scorer_version)
            for label, url, state in rows
        ]

    def _serialize_training_example(
        self,
        label: TopicPageLabelRecord,
        url: Url,
        state: TopicFrontierState | None,
        *,
        scorer_version: str,
    ) -> dict[str, object]:
        label_value = label.label.value if isinstance(label.label, TopicPageLabel) else str(label.label)
        score_breakdown = state.score_breakdown_json if state and isinstance(state.score_breakdown_json, dict) else {}
        features = {
            "topic_hit_score": int(state.topic_score or 0) if state else 0,
            "topic_uncertainty_score": int(state.uncertainty_score or 0) if state else 100,
            "priority_score": int(state.priority_score or 0) if state else 0,
            "crawl_status": state.crawl_status if state else None,
            "score_breakdown": score_breakdown,
            "scorer_version": score_breakdown.get("scorer_version", scorer_version),
        }
        return {
            "url_id": label.url_id,
            "url": url.original_url,
            "label": label_value,
            "reviewer": label.reviewer,
            "evidence": label.evidence_json or {},
            "features": features,
        }

    def _training_snapshot(
        self,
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

    def _candidate_parameters(
        self,
        examples: list[dict[str, object]],
        *,
        base_scorer_version: str,
    ) -> dict[str, object]:
        parameters = scorer_parameters_to_json(DEFAULT_TOPIC_SCORER_PARAMETERS)
        parameters["version"] = base_scorer_version
        thresholds = dict(parameters["thresholds"])
        strong_scores = [self._topic_score(example) for example in examples if example["label"] == TopicPageLabel.STRONG.value]
        weak_scores = [self._topic_score(example) for example in examples if example["label"] == TopicPageLabel.WEAK.value]

        if strong_scores:
            thresholds["strong"] = max(40, min(int(thresholds["strong"]), min(strong_scores)))
        if weak_scores:
            thresholds["weak"] = max(20, min(int(thresholds["weak"]), min(weak_scores)))

        parameters["thresholds"] = thresholds
        return parameters

    def _evaluation_report(
        self,
        examples: list[dict[str, object]],
        *,
        candidate_parameters: dict[str, object],
        candidate_version: str,
        base_scorer_version: str,
    ) -> dict[str, object]:
        thresholds = candidate_parameters["thresholds"]
        baseline_thresholds = DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds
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
        positive_passes = [
            example
            for example in positive_examples
            if self._topic_score(example) >= candidate_weak_threshold
        ]
        strong_false_negatives = [
            example
            for example in strong_examples
            if self._topic_score(example) < candidate_strong_threshold
        ]
        baseline_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= baseline_weak_threshold
        ]
        candidate_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= candidate_weak_threshold
        ]
        averages = {
            label: self._average(self._topic_score(example) for example in examples if example["label"] == label)
            for label in sorted(label_counts)
        }
        return {
            "candidate_scorer_version": candidate_version,
            "base_scorer_version": base_scorer_version,
            "example_count": len(examples),
            "label_counts": dict(sorted(label_counts.items())),
            "irrelevant_example_count": len(irrelevant_examples),
            "positive_example_count": len(positive_examples),
            "positive_pass_count": len(positive_passes),
            "strong_false_negative_count": len(strong_false_negatives),
            "average_topic_hit_score_by_label": averages,
            "baseline_false_positive_count": len(baseline_false_positives),
            "candidate_false_positive_count": len(candidate_false_positives),
            "false_positive_count": len(candidate_false_positives),
            "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
            "thresholds": dict(thresholds),
            "weights": dict(candidate_parameters["weights"]),
        }

    def _activation_decision(
        self,
        evaluation_report: dict[str, object],
        *,
        auto_activate: bool,
    ) -> dict[str, object]:
        example_count = int(evaluation_report["example_count"])
        if example_count < self.minimum_examples:
            return {
                "activated": False,
                "reason": "too_few_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if not auto_activate:
            return {
                "activated": False,
                "reason": "auto_activation_disabled",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("irrelevant_example_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_irrelevant_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("positive_example_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_positive_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("positive_pass_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_positive_signal",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if evaluation_report["false_positive_regression"]:
            return {
                "activated": False,
                "reason": "false_positive_regression",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        return {
            "activated": True,
            "reason": "thresholds_passed",
            "minimum_examples": self.minimum_examples,
            "example_count": example_count,
        }

    def _candidate_version(self, base_scorer_version: str, run_id: int | None) -> str:
        suffix = run_id if run_id is not None else int(datetime.now(UTC).timestamp())
        if base_scorer_version.startswith("topic-link-rule-v"):
            return f"{base_scorer_version}-learned-{suffix}"
        return f"topic-link-rule-v1-learned-{suffix}"

    def _deactivate_active_scorers(self, db: Session, *, scorer_kind: str) -> None:
        rows = (
            db.query(TopicScorerVersion)
            .filter(
                TopicScorerVersion.scorer_kind == scorer_kind,
                TopicScorerVersion.status == "active",
            )
            .all()
        )
        for row in rows:
            row.status = "inactive"

    def _event(
        self,
        event_type: str,
        *,
        scorer_version: str,
        effective_at: datetime,
        before_json: dict[str, object] | None = None,
        after_json: dict[str, object] | None = None,
        evidence_json: dict[str, object] | None = None,
    ) -> FrontierLearningEvent:
        return FrontierLearningEvent(
            event_type=event_type,
            source="evaluation",
            reviewed=False,
            scorer_version=scorer_version,
            effective_at=effective_at,
            before_json=before_json,
            after_json=after_json,
            evidence_json=evidence_json,
        )

    def _serialize_learning_run(self, run: TopicLearningRun) -> dict[str, object]:
        return {
            "id": run.id,
            "status": run.status,
            "base_scorer_version": run.base_scorer_version,
            "candidate_scorer_version": run.candidate_scorer_version,
            "training_snapshot": run.training_snapshot_json or {},
            "evaluation_report": run.evaluation_report_json or {},
            "auto_activation_decision": run.auto_activation_decision_json or {},
            "created_event_id": run.created_event_id,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "error": run.error_json,
        }

    def _serialize_scorer_version(self, scorer: TopicScorerVersion) -> dict[str, object]:
        return {
            "id": scorer.id,
            "version": scorer.version,
            "status": scorer.status,
            "base_version": scorer.base_version,
            "scorer_kind": scorer.scorer_kind,
            "weights": scorer.weights_json,
            "thresholds": scorer.thresholds_json,
            "evaluation_report": scorer.evaluation_report_json or {},
            "created_by_event_id": scorer.created_by_event_id,
            "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
            "metadata": scorer.metadata_json or {},
        }

    def _serialize_branch_yield_metric(self, metric: BranchYieldMetric) -> dict[str, object]:
        return {
            "id": metric.id,
            "scope_type": metric.scope_type,
            "scope_key": metric.scope_key,
            "source_url_id": metric.source_url_id,
            "host_key": metric.host_key,
            "path_signature": metric.path_signature,
            "selected_count": metric.selected_count,
            "success_count": metric.success_count,
            "failure_count": metric.failure_count,
            "strong_label_count": metric.strong_label_count,
            "weak_label_count": metric.weak_label_count,
            "irrelevant_label_count": metric.irrelevant_label_count,
            "average_topic_score": metric.average_topic_score,
            "yield_score": metric.yield_score,
            "last_observed_at": metric.last_observed_at.isoformat() if metric.last_observed_at else None,
            "scorer_version": metric.scorer_version,
            "metadata": metric.metadata_json or {},
        }

    def _topic_score(self, example: dict[str, object]) -> int:
        features = example.get("features")
        if not isinstance(features, dict):
            return 0
        return int(features.get("topic_hit_score") or 0)

    def _average(self, values: Any) -> int:
        items = list(values)
        if not items:
            return 0
        return int(round(sum(items) / len(items)))

    def _labels_by_url_id(
        self,
        db: Session,
        observations: list[TopicLinkObservation],
    ) -> dict[int, str]:
        target_ids = [observation.target_url_id for observation in observations if observation.target_url_id is not None]
        if not target_ids:
            return {}
        rows = (
            db.query(TopicPageLabelRecord)
            .filter(TopicPageLabelRecord.url_id.in_(target_ids))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .all()
        )
        labels = {}
        for row in rows:
            if row.url_id not in labels:
                labels[row.url_id] = self._label_value(row.label)
        return labels

    def _existing_branch_metrics(
        self,
        db: Session,
        scorer_version: str,
    ) -> dict[tuple[str, str], BranchYieldMetric]:
        rows = db.query(BranchYieldMetric).filter(BranchYieldMetric.scorer_version == scorer_version).all()
        return {(row.scope_type, row.scope_key): row for row in rows}

    def _apply_branch_metric_values(
        self,
        metric: BranchYieldMetric,
        group: dict[str, object],
        *,
        scorer_version: str,
    ) -> None:
        labels = group["labels"]
        strong_count = int(labels[TopicPageLabel.STRONG.value])
        weak_count = int(labels[TopicPageLabel.WEAK.value])
        irrelevant_count = int(labels[TopicPageLabel.IRRELEVANT.value])
        selected_count = len(group["scores"])
        success_count = strong_count + weak_count
        failure_count = irrelevant_count
        scores = group["scores"]
        average_topic_score = self._average(scores)
        if selected_count:
            raw_yield = ((strong_count * 100) + (weak_count * 50) - (irrelevant_count * 100)) / selected_count
        else:
            raw_yield = 0
        yield_score = max(-100, min(100, int(round(raw_yield))))
        metric.scope_type = str(group["scope_type"])
        metric.scope_key = str(group["scope_key"])
        metric.source_url_id = group["source_url_id"]
        metric.host_key = group["host_key"]
        metric.path_signature = group["path_signature"]
        metric.selected_count = selected_count
        metric.success_count = success_count
        metric.failure_count = failure_count
        metric.strong_label_count = strong_count
        metric.weak_label_count = weak_count
        metric.irrelevant_label_count = irrelevant_count
        metric.average_topic_score = average_topic_score
        metric.yield_score = yield_score
        metric.last_observed_at = group["last_observed_at"]
        metric.scorer_version = scorer_version
        metric.metadata_json = {"source": "topic_learning"}

    def _label_value(self, label: str | TopicPageLabel | None) -> str:
        if isinstance(label, TopicPageLabel):
            return label.value
        return str(label or "")

    def _observation_hit_score(self, observation: TopicLinkObservation) -> int:
        score = observation.score_json if isinstance(observation.score_json, dict) else {}
        return int(score.get("hit_score") or 0)

    def _observation_scorer_version(self, observation: TopicLinkObservation) -> str | None:
        score = observation.score_json if isinstance(observation.score_json, dict) else {}
        raw_version = score.get("scorer_version")
        return str(raw_version).strip() if raw_version is not None else None

    def _path_signature(self, path: str) -> str:
        normalized_path = path or "/"
        return re.sub(r"/\d+(?=/|$)", "/:id", normalized_path)
