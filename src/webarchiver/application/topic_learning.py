from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierAttempt,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicLinkObservation,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.scoring.topic_scorer_versions import (
    DEFAULT_TOPIC_SCORER_PARAMETERS,
    scorer_parameters_from_json,
    scorer_parameters_to_json,
)


class TopicLearningService:
    minimum_examples = 4
    threshold_delta_limit = 20
    weight_delta_limit = 30

    def _frontier_attempt_decision_evidence(self, db: Session, *, limit: int) -> list[FrontierDecisionEvidence]:
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
            .limit(limit)
            .all()
        )
        audits: list[FrontierDecisionEvidence] = []
        for attempt in attempts:
            audit = self._frontier_attempt_decision_evidence_row(attempt)
            if audit is not None:
                audits.append(audit)
        return audits

    def _frontier_attempt_decision_evidence_row(self, attempt: FrontierAttempt) -> FrontierDecisionEvidence | None:
        result = getattr(attempt, "result_json", None)
        if not isinstance(result, dict):
            return None
        payload = result.get("frontier_decision_audit")
        if not isinstance(payload, dict):
            return None
        decision_json = payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {}
        selected = decision_json.get("selected") if isinstance(decision_json, dict) else None
        selected_url = payload.get("selected_url")
        if not isinstance(selected_url, str) and isinstance(selected, dict):
            candidate_url = selected.get("url")
            selected_url = candidate_url if isinstance(candidate_url, str) else None
        return FrontierDecisionEvidence(
            id=getattr(attempt, "id", None),
            decision_kind=str(payload.get("decision_kind") or "") or None,
            status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
            reason=str(payload.get("reason") or getattr(attempt, "decision_reason", "") or "") or None,
            selected_url_id=self._safe_int_id(payload.get("selected_url_id"))
            or self._safe_int_id(getattr(attempt, "url_id", None)),
            selected_url=selected_url,
            selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
            decision_json=decision_json,
            counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
            result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
            created_at=getattr(attempt, "started_at", None) or getattr(attempt, "created_at", None),
        )

    def _normalized_frontier_decision_audit(self, audit: object) -> FrontierDecisionEvidence:
        decision_json = getattr(audit, "decision_json", None) if isinstance(getattr(audit, "decision_json", None), dict) else {}
        result_json = getattr(audit, "result_json", None) if isinstance(getattr(audit, "result_json", None), dict) else {}
        selected = decision_json.get("selected")
        if isinstance(selected, dict):
            decision_json = dict(decision_json)
            if "selected_topic_score" not in decision_json and selected.get("topic_score") is not None:
                decision_json["selected_topic_score"] = selected.get("topic_score")
            if "selected_uncertainty_score" not in decision_json and selected.get("uncertainty_score") is not None:
                decision_json["selected_uncertainty_score"] = selected.get("uncertainty_score")
        return FrontierDecisionEvidence(
            id=getattr(audit, "id", None),
            decision_kind=getattr(audit, "decision_kind", None),
            status=getattr(audit, "status", None),
            reason=getattr(audit, "reason", None),
            selected_url_id=getattr(audit, "selected_url_id", None),
            selected_url=getattr(audit, "selected_url", None),
            selected_status=getattr(audit, "selected_status", None),
            decision_json=decision_json,
            counts_json=getattr(audit, "counts_json", None) if isinstance(getattr(audit, "counts_json", None), dict) else {},
            result_json=result_json,
            created_at=getattr(audit, "created_at", None),
        )


    def _bounded_positive_limit(self, limit: int, *, maximum: int) -> int:
        if isinstance(limit, bool):
            raise ValueError("limit must be >= 1")
        try:
            parsed_limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be >= 1") from exc
        if parsed_limit < 1:
            raise ValueError("limit must be >= 1")
        return min(parsed_limit, maximum)

    def _ltr_feature_log_names(self, feature_log: dict[str, object]) -> list[str]:
        names: set[str] = set()
        for key, value in feature_log.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if isinstance(value, dict):
                names.add(key.strip())
            elif isinstance(value, int | float | bool | str) or value is None:
                names.add(key.strip())
        return sorted(names)

    def _safe_ltr_feature_name(self, name: str) -> bool:
        normalized = name.strip().lower()
        return normalized not in {"raw_url", "url", "raw_page_text", "page_text", "html", "raw_html"}


    def select_topic_active_learning_candidates(
        self,
        db: Session,
        *,
        limit: int = 100,
        candidate_pool_limit: int = 1000,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if isinstance(candidate_pool_limit, bool) or candidate_pool_limit < 1:
            raise ValueError("candidate_pool_limit must be >= 1")
        bounded_limit = min(limit, 1000)
        bounded_pool_limit = min(max(candidate_pool_limit, bounded_limit), 10_000)
        active_scorer_version = self._active_topic_scorer_version(db)
        rows = (
            db.query(TopicFrontierState, Url)
            .join(Url, Url.id == TopicFrontierState.url_id)
            .filter(
                Url.is_deleted.is_(False),
                TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit", "captured")),
            )
            .order_by(
                TopicFrontierState.uncertainty_score.desc(),
                TopicFrontierState.topic_score.desc(),
                TopicFrontierState.priority_score.desc(),
                TopicFrontierState.id.asc(),
            )
            .limit(bounded_pool_limit)
            .all()
        )
        labeled_url_ids = self._labeled_url_ids(db, rows)
        candidates: list[dict[str, object]] = []
        for row in rows:
            state, url = self._state_url_pair(row)
            if state is None or url is None:
                continue
            if int(getattr(state, "url_id", 0) or 0) in labeled_url_ids:
                continue
            candidate = self._active_learning_candidate(
                state,
                url,
                active_scorer_version=active_scorer_version,
            )
            if candidate is not None:
                candidates.append(candidate)
        candidates.sort(
            key=lambda item: (
                -int(item["review_priority"]),
                int(item["url_id"]),
            )
        )
        selected = candidates[:bounded_limit]
        reason_counts = Counter(str(item["sample_reason"]) for item in selected)
        return {
            "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
            "source": "topic_frontier_states_join_urls",
            "active_scorer_version": active_scorer_version,
            "limit": bounded_limit,
            "candidate_pool_limit": bounded_pool_limit,
            "candidate_pool_count": len(rows),
            "returned_count": len(selected),
            "reason_counts": dict(sorted(reason_counts.items())),
            "items": selected,
            "limitations": [
                "bounded_candidate_pool",
                "not_review_queue_persistence",
                "not_labeling_job",
                "not_online_training_job",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }


    def create_learning_run(
        self,
        db: Session,
        *,
        limit: int = 100,
        auto_activate: bool = True,
        base_scorer_version: str | None = None,
    ) -> dict[str, object]:
        active_scorer = None
        if base_scorer_version is None:
            active_scorer = self._active_topic_scorer(db)
            base_scorer_version = active_scorer.version if active_scorer is not None else DEFAULT_TOPIC_SCORER_PARAMETERS.version
        base_parameters = self._base_scorer_parameters(
            db,
            version=base_scorer_version,
            known_scorer=active_scorer,
        )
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

        candidate_parameters = self._candidate_parameters(
            examples,
            base_scorer_version=base_scorer_version,
            base_parameters=base_parameters,
        )
        candidate_version = self._candidate_version(base_scorer_version, run.id)
        evaluation_report = self._evaluation_report(
            examples,
            base_parameters=base_parameters,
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
        scorer_version = scorer_version or self._active_topic_scorer_version(db)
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

    def _active_topic_scorer_version(self, db: Session) -> str:
        row = self._active_topic_scorer(db)
        if row is not None and row.version:
            return row.version
        return DEFAULT_TOPIC_SCORER_PARAMETERS.version

    def _active_topic_scorer(self, db: Session) -> TopicScorerVersion | None:
        row = (
            db.query(TopicScorerVersion)
            .filter(
                TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                TopicScorerVersion.status == "active",
            )
            .order_by(TopicScorerVersion.activated_at.desc().nullslast(), TopicScorerVersion.id.desc())
            .first()
        )
        return row if isinstance(row, TopicScorerVersion) else None

    def _base_scorer_parameters(
        self,
        db: Session,
        *,
        version: str,
        known_scorer: TopicScorerVersion | None,
    ):
        scorer = known_scorer
        if scorer is None and version != DEFAULT_TOPIC_SCORER_PARAMETERS.version:
            scorer = (
                db.query(TopicScorerVersion)
                .filter(
                    TopicScorerVersion.version == version,
                    TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                )
                .order_by(TopicScorerVersion.id.desc())
                .first()
            )
            if not isinstance(scorer, TopicScorerVersion):
                scorer = None
        if scorer is None:
            return DEFAULT_TOPIC_SCORER_PARAMETERS
        return scorer_parameters_from_json(
            {
                "version": scorer.version,
                "weights": scorer.weights_json,
                "thresholds": scorer.thresholds_json,
            }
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

    def _recent_topic_label_rows(
        self,
        db: Session,
        *,
        limit: int,
    ) -> list[tuple[TopicPageLabelRecord, Url, TopicFrontierState | None]]:
        return (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )

    def _labeled_url_ids(self, db: Session, rows: list[object]) -> set[int]:
        url_ids: set[int] = set()
        for row in rows:
            state, url = self._state_url_pair(row)
            if state is not None:
                value = getattr(state, "url_id", None)
            elif url is not None:
                value = getattr(url, "id", None)
            else:
                value = None
            if isinstance(value, int):
                url_ids.add(value)
        if not url_ids:
            return set()
        labels = (
            db.query(TopicPageLabelRecord)
            .filter(TopicPageLabelRecord.url_id.in_(sorted(url_ids)))
            .all()
        )
        return {
            int(label.url_id)
            for label in labels
            if isinstance(getattr(label, "url_id", None), int)
        }

    def _state_url_pair(self, row: object) -> tuple[TopicFrontierState | None, Url | None]:
        if isinstance(row, tuple) and len(row) >= 2:
            first, second = row[0], row[1]
            if isinstance(first, TopicFrontierState) and isinstance(second, Url):
                return first, second
            if isinstance(first, Url) and isinstance(second, TopicFrontierState):
                return second, first
        return None, None

    def _active_learning_candidate(
        self,
        state: TopicFrontierState,
        url: Url,
        *,
        active_scorer_version: str,
    ) -> dict[str, object] | None:
        topic_score = _bounded_int(getattr(state, "topic_score", 0), minimum=0, maximum=100)
        uncertainty_score = _bounded_int(getattr(state, "uncertainty_score", 0), minimum=0, maximum=100)
        priority_score = _bounded_int(getattr(state, "priority_score", 0), minimum=0, maximum=100)
        novelty_score = self._active_learning_novelty_score(state)
        sample_reason = None
        boundary_bonus = max(0, 40 - abs(topic_score - 50))
        if uncertainty_score >= 70 or boundary_bonus >= 30:
            sample_reason = "uncertain_topic_score"
            review_priority = priority_score + uncertainty_score + boundary_bonus
        elif novelty_score >= 70:
            sample_reason = "novel_link_neighborhood"
            review_priority = priority_score + novelty_score + 15
        if sample_reason is None:
            return None
        original_url = str(getattr(url, "original_url", "") or "")
        return {
            "url_id": int(url.id),
            "topic_frontier_state_id": int(state.id),
            "topic_score": topic_score,
            "uncertainty_score": uncertainty_score,
            "priority_score": priority_score,
            "novelty_score": novelty_score,
            "sample_reason": sample_reason,
            "review_priority": int(review_priority),
            "scorer_version": self._state_scorer_version(state, fallback=active_scorer_version),
            "topic_bucket": _active_learning_topic_bucket(topic_score),
            "url_digest64": hashlib.sha256(original_url.encode("utf-8")).hexdigest()[:16],
        }

    def _active_learning_novelty_score(self, state: TopicFrontierState) -> int:
        breakdown = getattr(state, "score_breakdown_json", None)
        if isinstance(breakdown, dict):
            for key in ("novelty_score", "novel_link_neighborhood", "graph_novelty_score"):
                value = breakdown.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return _bounded_int(value, minimum=0, maximum=100)
        return 0

    def _state_scorer_version(self, state: TopicFrontierState, *, fallback: str) -> str:
        breakdown = getattr(state, "score_breakdown_json", None)
        if isinstance(breakdown, dict):
            value = breakdown.get("scorer_version")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return fallback

    def _maintenance_example(
        self,
        label: TopicPageLabelRecord,
        state: TopicFrontierState | None,
    ) -> dict[str, object] | None:
        if state is None:
            return None
        label_value = self._label_value(label.label)
        if label_value not in {
            TopicPageLabel.STRONG.value,
            TopicPageLabel.WEAK.value,
            TopicPageLabel.IRRELEVANT.value,
        }:
            return None
        score = max(0, min(100, int(getattr(state, "topic_score", 0) or 0)))
        breakdown = getattr(state, "score_breakdown_json", None)
        scorer_version = None
        if isinstance(breakdown, dict):
            scorer_version = breakdown.get("scorer_version")
        return {
            "label": label_value,
            "positive_label": label_value in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value},
            "topic_score": score,
            "predicted_positive": score >= 50,
            "scorer_version": str(scorer_version or "unknown"),
            "label_created_at": self._as_utc_datetime(getattr(label, "created_at", None)),
        }

    def _maintenance_active_scorer_summary(
        self,
        active_scorer: TopicScorerVersion | None,
        *,
        now: datetime,
    ) -> dict[str, object]:
        if active_scorer is None:
            return {
                "id": None,
                "status": "fallback",
                "version": DEFAULT_TOPIC_SCORER_PARAMETERS.version,
                "activated_at": None,
                "age_hours": None,
                "fallback_default": True,
            }
        activated_at = self._as_utc_datetime(active_scorer.activated_at)
        age_hours = None
        if activated_at is not None:
            age_hours = round(max((now - activated_at).total_seconds(), 0) / 3600, 2)
        return {
            "id": active_scorer.id,
            "status": active_scorer.status,
            "version": active_scorer.version,
            "activated_at": activated_at.isoformat() if activated_at else None,
            "age_hours": age_hours,
            "fallback_default": False,
        }

    def _labels_since_active_scorer(
        self,
        examples: list[dict[str, object]],
        active_scorer: TopicScorerVersion | None,
    ) -> int:
        activated_at = self._as_utc_datetime(active_scorer.activated_at) if active_scorer is not None else None
        if activated_at is None:
            return len(examples)
        count = 0
        for example in examples:
            created_at = self._as_utc_datetime(example.get("label_created_at"))
            if created_at is None or created_at >= activated_at:
                count += 1
        return count

    def _maintenance_calibration_summary(
        self,
        examples: list[dict[str, object]],
    ) -> dict[str, object]:
        true_positive = sum(1 for item in examples if item["positive_label"] and item["predicted_positive"])
        false_positive = sum(1 for item in examples if not item["positive_label"] and item["predicted_positive"])
        true_negative = sum(1 for item in examples if not item["positive_label"] and not item["predicted_positive"])
        false_negative = sum(1 for item in examples if item["positive_label"] and not item["predicted_positive"])
        return {
            "positive_threshold": 50,
            "confusion": {
                "true_positive": true_positive,
                "false_positive": false_positive,
                "true_negative": true_negative,
                "false_negative": false_negative,
            },
            "precision": round(self._ratio(true_positive, true_positive + false_positive), 3),
            "recall": round(self._ratio(true_positive, true_positive + false_negative), 3),
            "false_positive_rate": round(self._ratio(false_positive, false_positive + true_negative), 3),
        }

    def _maintenance_window_drift(
        self,
        examples: list[dict[str, object]],
    ) -> dict[str, object]:
        midpoint = len(examples) // 2
        current = examples[:midpoint]
        reference = examples[midpoint:]
        current_score = self._float_mean(int(item["topic_score"]) for item in current)
        reference_score = self._float_mean(int(item["topic_score"]) for item in reference)
        current_positive_rate = self._ratio(
            sum(1 for item in current if item["positive_label"]),
            len(current),
        )
        reference_positive_rate = self._ratio(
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

    def _maintenance_flags(
        self,
        examples: list[dict[str, object]],
        calibration: dict[str, object],
        window_drift: dict[str, object],
    ) -> list[str]:
        if len(examples) < self.minimum_examples:
            return ["insufficient_recent_labels"]
        flags: list[str] = []
        confusion = calibration.get("confusion") if isinstance(calibration, dict) else {}
        if isinstance(confusion, dict) and int(confusion.get("false_positive") or 0) > int(confusion.get("true_positive") or 0):
            flags.append("false_positive_pressure")
        if abs(float(window_drift["mean_topic_score_delta"])) >= 20:
            flags.append("mean_score_shift")
        if abs(float(window_drift["positive_label_rate_delta"])) >= 0.25:
            flags.append("label_mix_shift")
        return flags

    def _maintenance_recommended_action(
        self,
        flags: list[str],
        *,
        labels_since_active: int,
        example_count: int,
    ) -> dict[str, object]:
        if "insufficient_recent_labels" in flags:
            return {
                "action": "none",
                "reason": "insufficient_recent_labels",
                "auto_activate": False,
            }
        if flags and labels_since_active >= self.minimum_examples:
            return {
                "action": "create_learning_run_manual_review",
                "reason": "drift_flags_with_new_labels",
                "auto_activate": False,
            }
        if flags:
            return {
                "action": "review_drift_profile",
                "reason": "drift_flags_without_enough_new_labels",
                "auto_activate": False,
            }
        if example_count >= self.minimum_examples and labels_since_active >= self.minimum_examples:
            return {
                "action": "recompute_branch_yield",
                "reason": "new_labels_without_calibration_drift",
                "auto_activate": False,
            }
        return {
            "action": "none",
            "reason": "no_maintenance_needed",
            "auto_activate": False,
        }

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
        metadata = getattr(state, "metadata_json", None)
        feature_log = metadata.get("topic_feature_log") if isinstance(metadata, dict) else None
        if isinstance(feature_log, dict):
            features["feature_log"] = feature_log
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
        base_parameters,
    ) -> dict[str, object]:
        parameters = scorer_parameters_to_json(base_parameters)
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
        base_parameters,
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
        feature_log_summary = self._feature_log_summary(examples)
        averages = {
            label: self._average(self._topic_score(example) for example in examples if example["label"] == label)
            for label in sorted(label_counts)
        }
        parameter_drift = self._parameter_drift_report(
            base_thresholds=baseline_thresholds,
            candidate_thresholds=thresholds,
            base_weights=base_parameters.weights,
            candidate_weights=candidate_parameters["weights"],
        )
        training_validation_split = self._training_validation_split_report(
            examples,
            baseline_weak_threshold=baseline_weak_threshold,
            candidate_weak_threshold=candidate_weak_threshold,
            candidate_strong_threshold=candidate_strong_threshold,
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
            "average_topic_hit_score_by_label": averages,
            "baseline_false_positive_count": len(baseline_false_positives),
            "candidate_false_positive_count": len(candidate_false_positives),
            "false_positive_count": len(candidate_false_positives),
            "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
            "feature_log_coverage_count": feature_log_summary["feature_log_coverage_count"],
            "feature_log_coverage_rate": feature_log_summary["feature_log_coverage_rate"],
            "matched_signal_counts": feature_log_summary["matched_signal_counts"],
            "trap_feature_count": feature_log_summary["trap_feature_count"],
            "parameter_drift": parameter_drift,
            "training_validation_split": training_validation_split,
            "thresholds": dict(thresholds),
            "weights": dict(candidate_parameters["weights"]),
        }

    def _training_validation_split_report(
        self,
        examples: list[dict[str, object]],
        *,
        baseline_weak_threshold: int,
        candidate_weak_threshold: int,
        candidate_strong_threshold: int,
    ) -> dict[str, object]:
        train_examples, validation_examples = self._split_examples_by_validation_bucket(examples)
        return {
            "profile": "topic-learning-deterministic-holdout-v1",
            "split_key": "url_id_modulo_5",
            "validation_bucket_count": 1,
            "validation_bucket_values": [0],
            "train_example_count": len(train_examples),
            "validation_example_count": len(validation_examples),
            "train_label_counts": self._label_counts(train_examples),
            "validation_label_counts": self._label_counts(validation_examples),
            "validation_metrics": self._evaluation_metrics_for_examples(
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

    def _split_examples_by_validation_bucket(
        self,
        examples: list[dict[str, object]],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        train_examples: list[dict[str, object]] = []
        validation_examples: list[dict[str, object]] = []
        for example in examples:
            url_id = self._example_url_id(example)
            if url_id is not None and url_id % 5 == 0:
                validation_examples.append(example)
            else:
                train_examples.append(example)
        return train_examples, validation_examples

    def _example_url_id(self, example: dict[str, object]) -> int | None:
        try:
            url_id = int(example.get("url_id") or 0)
        except (TypeError, ValueError):
            return None
        return url_id if url_id > 0 else None

    def _label_counts(self, examples: list[dict[str, object]]) -> dict[str, int]:
        label_counts = Counter(str(example["label"]) for example in examples)
        return dict(sorted(label_counts.items()))

    def _evaluation_metrics_for_examples(
        self,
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

    def _feature_log_summary(self, examples: list[dict[str, object]]) -> dict[str, object]:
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
        parameter_drift = evaluation_report.get("parameter_drift")
        if isinstance(parameter_drift, dict) and self._parameter_drift_too_large(parameter_drift):
            return {
                "activated": False,
                "reason": "parameter_drift_too_large",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
                "parameter_drift": parameter_drift,
            }
        return {
            "activated": True,
            "reason": "thresholds_passed",
            "minimum_examples": self.minimum_examples,
            "example_count": example_count,
        }

    def _parameter_drift_report(
        self,
        *,
        base_thresholds: dict[str, int],
        candidate_thresholds: dict[str, object],
        base_weights: dict[str, int],
        candidate_weights: dict[str, object],
    ) -> dict[str, object]:
        threshold_deltas = self._parameter_deltas(base_thresholds, candidate_thresholds)
        weight_deltas = self._parameter_deltas(base_weights, candidate_weights)
        return {
            "threshold_deltas": threshold_deltas,
            "weight_deltas": weight_deltas,
            "max_threshold_delta": max(threshold_deltas.values(), default=0),
            "max_weight_delta": max(weight_deltas.values(), default=0),
            "threshold_delta_limit": self.threshold_delta_limit,
            "weight_delta_limit": self.weight_delta_limit,
        }

    def _parameter_deltas(self, base_values: dict[str, int], candidate_values: dict[str, object]) -> dict[str, int]:
        keys = sorted(set(base_values) | set(candidate_values))
        return {
            key: abs(int(candidate_values.get(key, base_values.get(key, 0))) - int(base_values.get(key, 0)))
            for key in keys
        }

    def _parameter_drift_too_large(self, parameter_drift: dict[str, object]) -> bool:
        max_threshold_delta = int(parameter_drift.get("max_threshold_delta") or 0)
        max_weight_delta = int(parameter_drift.get("max_weight_delta") or 0)
        threshold_limit = int(parameter_drift.get("threshold_delta_limit") or self.threshold_delta_limit)
        weight_limit = int(parameter_drift.get("weight_delta_limit") or self.weight_delta_limit)
        return max_threshold_delta > threshold_limit or max_weight_delta > weight_limit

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
        evaluation_report = scorer.evaluation_report_json or {}
        return {
            "id": scorer.id,
            "version": scorer.version,
            "status": scorer.status,
            "base_version": scorer.base_version,
            "scorer_kind": scorer.scorer_kind,
            "weights": scorer.weights_json,
            "thresholds": scorer.thresholds_json,
            "evaluation_report": evaluation_report,
            "model_ops_summary": self._model_ops_summary(scorer, evaluation_report),
            "created_by_event_id": scorer.created_by_event_id,
            "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
            "metadata": scorer.metadata_json or {},
        }

    def _scorer_promotion_candidate_profile(
        self,
        scorer: TopicScorerVersion,
        *,
        branch_metrics: list[BranchYieldMetric],
    ) -> dict[str, object]:
        evaluation_report = scorer.evaluation_report_json if isinstance(scorer.evaluation_report_json, dict) else {}
        activation_decision = evaluation_report.get("activation_decision")
        if not isinstance(activation_decision, dict):
            activation_decision = {}
        parameter_drift = evaluation_report.get("parameter_drift")
        parameter_drift_too_large = (
            bool(parameter_drift.get("too_large"))
            if isinstance(parameter_drift, dict) and "too_large" in parameter_drift
            else isinstance(parameter_drift, dict) and self._parameter_drift_too_large(parameter_drift)
        )
        false_positive_regression = bool(evaluation_report.get("false_positive_regression"))
        false_positive_count = int(
            evaluation_report.get("candidate_false_positive_count")
            or evaluation_report.get("false_positive_count")
            or 0
        )
        branch_selected_count = sum(max(int(getattr(metric, "selected_count", 0) or 0), 0) for metric in branch_metrics)
        positive_branch_metric_count = 0
        low_yield_branch_metric_count = 0
        yield_scores: list[int] = []
        for metric in branch_metrics:
            yield_score = int(getattr(metric, "yield_score", 0) or 0)
            yield_scores.append(yield_score)
            positive_count = int(getattr(metric, "strong_label_count", 0) or 0) + int(
                getattr(metric, "weak_label_count", 0) or 0
            )
            irrelevant_count = int(getattr(metric, "irrelevant_label_count", 0) or 0)
            if positive_count > irrelevant_count:
                positive_branch_metric_count += 1
            if int(getattr(metric, "selected_count", 0) or 0) > 0 and yield_score < 20:
                low_yield_branch_metric_count += 1
        risk_flags: list[str] = []
        if false_positive_regression:
            risk_flags.append("false_positive_regression")
        if parameter_drift_too_large:
            risk_flags.append("parameter_drift_too_large")
        if low_yield_branch_metric_count:
            risk_flags.append("low_branch_yield")
        if not branch_metrics:
            risk_flags.append("missing_branch_yield")
        if false_positive_regression or parameter_drift_too_large or low_yield_branch_metric_count:
            promotion_status = "blocked"
        elif not branch_metrics:
            promotion_status = "needs_branch_yield_review"
        else:
            promotion_status = "review_candidate"
        return {
            "scorer_version": scorer.version,
            "status": scorer.status,
            "base_version": scorer.base_version,
            "activation_decision": {
                "activated": bool(activation_decision.get("activated")),
                "reason": activation_decision.get("reason"),
                "example_count": activation_decision.get("example_count"),
            },
            "promotion_status": promotion_status,
            "risk_flags": risk_flags,
            "example_count": int(evaluation_report.get("example_count") or 0),
            "false_positive_count": false_positive_count,
            "false_positive_regression": false_positive_regression,
            "parameter_drift_too_large": parameter_drift_too_large,
            "branch_metric_count": len(branch_metrics),
            "branch_selected_count": branch_selected_count,
            "positive_branch_metric_count": positive_branch_metric_count,
            "low_yield_branch_metric_count": low_yield_branch_metric_count,
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _promotion_status_sort_key(self, promotion_status: str) -> int:
        return {
            "review_candidate": 0,
            "needs_branch_yield_review": 1,
            "blocked": 2,
        }.get(promotion_status, 99)

    def _frontier_selection_mode(self, *, topic_score: int, uncertainty_score: int) -> str:
        if uncertainty_score >= 70:
            return "uncertainty_exploration"
        if topic_score < 40:
            return "low_score_exploration"
        return "exploitation"

    def _uncertainty_bucket(self, uncertainty_score: int) -> str:
        if uncertainty_score < 25:
            return "0-24"
        if uncertainty_score < 50:
            return "25-49"
        if uncertainty_score < 75:
            return "50-74"
        return "75-100"

    def _audit_int_value(self, audit: object, keys: tuple[str, ...]) -> int | None:
        for payload in (
            getattr(audit, "decision_json", None),
            getattr(audit, "result_json", None),
            getattr(audit, "counts_json", None),
        ):
            value = self._nested_payload_value(payload, keys)
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                return int(value)
        return None

    def _audit_strategy_version(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            value = self._nested_payload_value(payload, ("strategy_version", "version"))
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _audit_has_logged_feedback_fields(self, audit: object) -> bool:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            if payload.get("action_probability") is not None or payload.get("selection_probability") is not None:
                return True
            if isinstance(payload.get("logged_bandit_feedback"), dict):
                return True
        return False

    def _audit_has_ranking_event(self, audit: object) -> bool:
        if self._safe_int_id(getattr(audit, "selected_url_id", None)) is not None:
            return True
        if str(getattr(audit, "status", "") or "").strip().lower() == "selected":
            return True
        if str(getattr(audit, "selected_status", "") or "").strip():
            return True
        return any(
            self._audit_int_value(audit, keys) is not None
            for keys in (
                ("selected_topic_score", "topic_score", "topic_hit_score"),
                ("selected_uncertainty_score", "uncertainty_score", "topic_uncertainty_score"),
                ("selected_priority", "priority_score"),
            )
        )

    def _frontier_attempt_has_terminal_status(self, attempt: FrontierAttempt) -> bool:
        return str(getattr(attempt, "status", "") or "").strip().lower() in {
            "captured",
            "failed",
            "trial_captured",
            "trial_failed",
            "blocked",
            "blocked_trial_quota",
            "expired",
            "completed",
        }

    def _frontier_attempt_has_result_event(self, attempt: FrontierAttempt) -> bool:
        result = getattr(attempt, "result_json", None)
        if isinstance(result, dict) and bool(result):
            return True
        return self._frontier_attempt_has_terminal_status(attempt)

    def _branch_yield_metric_has_reward_signal(self, metric: BranchYieldMetric) -> bool:
        return any(
            int(getattr(metric, field_name, 0) or 0) > 0
            for field_name in (
                "selected_count",
                "success_count",
                "failure_count",
                "strong_label_count",
                "weak_label_count",
                "irrelevant_label_count",
            )
        )

    def _latest_frontier_attempts_by_url_id(self, attempts: list[FrontierAttempt]) -> dict[int, FrontierAttempt]:
        attempts_by_url_id: dict[int, FrontierAttempt] = {}
        for attempt in attempts:
            url_id = self._safe_int_id(getattr(attempt, "url_id", None))
            if url_id is None or url_id in attempts_by_url_id:
                continue
            attempts_by_url_id[url_id] = attempt
        return attempts_by_url_id

    def _latest_topic_labels_by_url_id(self, labels: list[TopicPageLabelRecord]) -> dict[int, TopicPageLabelRecord]:
        labels_by_url_id: dict[int, TopicPageLabelRecord] = {}
        for label in labels:
            url_id = self._safe_int_id(getattr(label, "url_id", None))
            if url_id is None or url_id in labels_by_url_id:
                continue
            labels_by_url_id[url_id] = label
        return labels_by_url_id

    def _frontier_decision_day(self, audit: object) -> str | None:
        created_at = self._as_utc_datetime(getattr(audit, "created_at", None))
        if created_at is None:
            return None
        return created_at.date().isoformat()

    def _frontier_reward_join_row(
        self,
        audit: object,
        attempt: FrontierAttempt | None,
        label: TopicPageLabelRecord | None,
    ) -> dict[str, object]:
        selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None)) or 0
        label_bucket = self._topic_label_reward_bucket(label)
        capture_bucket = self._attempt_capture_success_bucket(attempt)
        saved_bucket = self._attempt_saved_information_bucket(attempt)
        reward_bucket = self._frontier_reward_bucket(
            topic_label_bucket=label_bucket,
            capture_success_bucket=capture_bucket,
            saved_information_bucket=saved_bucket,
        )
        return {
            "profile": "feast-inspired-frontier-compact-reward-row-v1",
            "decision_id": self._safe_int_id(getattr(audit, "id", None)) or 0,
            "selected_url_id": selected_url_id,
            "attempt_id": self._safe_int_id(getattr(attempt, "id", None)) if attempt is not None else None,
            "topic_label_id": self._safe_int_id(getattr(label, "id", None)) if label is not None else None,
            "logged_feedback_ready": self._audit_has_logged_feedback_fields(audit),
            "behavior_policy_id": self._audit_behavior_policy_id(audit),
            "action_probability_present": self._audit_has_logged_feedback_fields(audit),
            "topic_label_bucket": label_bucket,
            "capture_success_bucket": capture_bucket,
            "saved_information_bucket": saved_bucket,
            "reward_bucket": reward_bucket,
            "reward_observed": reward_bucket != "reward_missing",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        }

    def _frontier_candidate_action_row(
        self,
        audit: object,
        item: dict[str, object],
        *,
        rank: int,
        selected_url_id: int | None,
        selected: bool,
        candidate_set_hash_prefix: str | None,
    ) -> dict[str, object]:
        topic_score = self._safe_non_negative_int(item.get("topic_hit_score"))
        uncertainty_score = self._safe_non_negative_int(item.get("topic_uncertainty_score"))
        return {
            "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
            "decision_id": self._safe_int_id(getattr(audit, "id", None)) or 0,
            "selected_url_id": selected_url_id,
            "candidate_url_id": self._safe_int_id(item.get("url_id")) or 0,
            "candidate_frontier_id": self._safe_int_id(item.get("frontier_id")),
            "candidate_rank": rank,
            "candidate_status": self._candidate_action_status_bucket(item.get("status")),
            "selected": selected,
            "candidate_set_hash_prefix": candidate_set_hash_prefix,
            "behavior_policy_id": self._audit_behavior_policy_id(audit),
            "action_probability_present": self._audit_has_logged_feedback_fields(audit),
            "topic_score_bucket": _active_learning_topic_bucket(topic_score),
            "uncertainty_bucket": self._uncertainty_bucket(uncertainty_score),
            "suggested_priority_bucket": self._candidate_action_priority_bucket(item.get("suggested_priority")),
            "suppression_bucket": "suppressed" if item.get("suppression_hint") is not None else "not_suppressed",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_branch_scope_key_persisted": False,
        }

    def _audit_candidate_snapshot(self, audit: object) -> dict[str, object] | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            snapshot = payload.get("candidate_snapshot")
            if isinstance(snapshot, dict):
                return snapshot
        return None

    def _audit_candidate_set_hash_prefix(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            logged_feedback = payload.get("logged_bandit_feedback")
            if isinstance(logged_feedback, dict):
                value = logged_feedback.get("candidate_set_hash_prefix")
                if isinstance(value, str) and value.strip():
                    return value.strip()
            value = payload.get("candidate_set_hash_prefix")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _candidate_action_status_bucket(self, value: object) -> str:
        status = str(value or "").strip().lower()
        if status in {"queued", "retry", "revisit"}:
            return "candidate_selectable"
        if status in {"blocked", "suppressed"}:
            return "candidate_blocked"
        if status in {"captured", "failed", "retired"}:
            return "candidate_terminal"
        return "candidate_unknown"

    def _candidate_action_priority_bucket(self, value: object) -> str:
        if isinstance(value, bool) or value is None:
            return "priority_missing"
        try:
            priority = int(value)
        except (TypeError, ValueError):
            return "priority_missing"
        if priority < 20:
            return "0-19"
        if priority < 50:
            return "20-49"
        if priority < 80:
            return "50-79"
        return "80-plus"

    def _topic_label_reward_bucket(self, label: TopicPageLabelRecord | None) -> str:
        if label is None:
            return "label_missing"
        label_value = self._label_value(getattr(label, "label", None)).strip().lower()
        if label_value == TopicPageLabel.STRONG.value:
            return "topic_strong"
        if label_value == TopicPageLabel.WEAK.value:
            return "topic_weak"
        if label_value == TopicPageLabel.IRRELEVANT.value:
            return "topic_irrelevant"
        return "label_unknown"

    def _attempt_capture_success_bucket(self, attempt: FrontierAttempt | None) -> str:
        if attempt is None:
            return "attempt_missing"
        status = str(getattr(attempt, "status", "") or "").strip().lower()
        if status in {"captured", "trial_captured", "completed"}:
            return "capture_success"
        if status in {"failed", "trial_failed", "blocked", "blocked_trial_quota", "expired"}:
            return "capture_unsuccessful"
        if self._frontier_attempt_has_result_event(attempt):
            return "capture_result_observed"
        return "capture_unknown"

    def _attempt_saved_information_bucket(self, attempt: FrontierAttempt | None) -> str:
        if attempt is None:
            return "saved_information_missing"
        result = getattr(attempt, "result_json", None)
        summary = result.get("saved_information_summary") if isinstance(result, dict) else None
        if not isinstance(summary, dict):
            return "saved_information_missing"
        saved_records = self._safe_non_negative_int(summary.get("saved_record_count"))
        structured_fields = self._safe_non_negative_int(summary.get("structured_field_count"))
        if saved_records > 0 or structured_fields > 0:
            return "saved_information_present"
        return "saved_information_empty"

    def _frontier_reward_bucket(
        self,
        *,
        topic_label_bucket: str,
        capture_success_bucket: str,
        saved_information_bucket: str,
    ) -> str:
        if topic_label_bucket in {"topic_strong", "topic_weak"}:
            return "positive_topic_reward"
        if topic_label_bucket == "topic_irrelevant":
            return "negative_topic_reward"
        if saved_information_bucket == "saved_information_present":
            return "positive_saved_information_reward"
        if capture_success_bucket == "capture_success":
            return "capture_only_reward"
        if capture_success_bucket == "capture_unsuccessful":
            return "negative_capture_reward"
        return "reward_missing"

    def _frontier_branch_reward_summary(self, metrics: list[BranchYieldMetric]) -> dict[str, object]:
        yield_scores = [int(getattr(metric, "yield_score", 0) or 0) for metric in metrics]
        return {
            "metric_count": len(metrics),
            "selected_count": sum(max(0, int(getattr(metric, "selected_count", 0) or 0)) for metric in metrics),
            "positive_metric_count": sum(1 for score in yield_scores if score >= 50),
            "low_yield_metric_count": sum(1 for score in yield_scores if score < 30),
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _audit_behavior_policy_id(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            value = payload.get("behavior_policy_id")
            if isinstance(value, str) and value.strip():
                return value.strip()
            logged_feedback = payload.get("logged_bandit_feedback")
            if isinstance(logged_feedback, dict):
                nested_value = logged_feedback.get("behavior_policy_id")
                if isinstance(nested_value, str) and nested_value.strip():
                    return nested_value.strip()
        return self._audit_strategy_version(audit)

    def _safe_non_negative_int(self, value: object) -> int:
        if isinstance(value, bool) or value is None:
            return 0
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def _safe_int_id(self, value: object) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def _nested_payload_value(self, payload: object, keys: tuple[str, ...]) -> object | None:
        if not isinstance(payload, dict):
            return None
        for key in keys:
            if key in payload:
                return payload[key]
        for nested_key in ("selected", "candidate", "selected_item", "strategy", "ranking", "frontier"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                for key in keys:
                    if key in nested:
                        return nested[key]
        return None

    def _branch_yield_exploration_summary(self, metrics: list[BranchYieldMetric]) -> dict[str, object]:
        selected_count = 0
        low_yield_metric_count = 0
        positive_metric_count = 0
        yield_scores: list[int] = []
        for metric in metrics:
            metric_selected_count = max(int(getattr(metric, "selected_count", 0) or 0), 0)
            selected_count += metric_selected_count
            yield_score = int(getattr(metric, "yield_score", 0) or 0)
            yield_scores.append(yield_score)
            positive_count = int(getattr(metric, "strong_label_count", 0) or 0) + int(
                getattr(metric, "weak_label_count", 0) or 0
            )
            irrelevant_count = int(getattr(metric, "irrelevant_label_count", 0) or 0)
            if positive_count > irrelevant_count:
                positive_metric_count += 1
            if metric_selected_count > 0 and yield_score < 20:
                low_yield_metric_count += 1
        return {
            "metric_count": len(metrics),
            "selected_count": selected_count,
            "positive_metric_count": positive_metric_count,
            "low_yield_metric_count": low_yield_metric_count,
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _exploration_policy_adjustment(
        self,
        *,
        exploration_rate: float,
        target_exploration_rate: float,
        branch_summary: dict[str, object],
    ) -> dict[str, object]:
        low_yield_metric_count = int(branch_summary.get("low_yield_metric_count") or 0)
        if exploration_rate < target_exploration_rate:
            status = "increase_exploration"
            recommended_rate = target_exploration_rate
        elif exploration_rate > min(target_exploration_rate * 2, 1.0):
            status = "reduce_exploration"
            recommended_rate = target_exploration_rate
        elif low_yield_metric_count:
            status = "hold_and_review_low_yield_branches"
            recommended_rate = exploration_rate
        else:
            status = "within_target"
            recommended_rate = exploration_rate
        return {
            "status": status,
            "recommended_exploration_rate": round(recommended_rate, 4),
            "reason": status,
        }

    def _model_ops_summary(
        self,
        scorer: TopicScorerVersion,
        evaluation_report: dict[str, object],
    ) -> dict[str, object]:
        activation = evaluation_report.get("activation_decision")
        if not isinstance(activation, dict):
            activation = scorer.auto_activation_decision_json or {}

        parameter_drift = evaluation_report.get("parameter_drift")
        if isinstance(parameter_drift, dict):
            parameter_drift_summary = {
                "max_threshold_delta": parameter_drift.get("max_threshold_delta"),
                "max_weight_delta": parameter_drift.get("max_weight_delta"),
                "too_large": bool(parameter_drift.get("too_large")),
            }
        else:
            parameter_drift_summary = {}

        feature_log_coverage_rate = float(evaluation_report.get("feature_log_coverage_rate") or 0.0)
        summary = {
            "status": scorer.status,
            "base_version": scorer.base_version,
            "example_count": int(evaluation_report.get("example_count") or 0),
            "activation": {
                "activated": bool(activation.get("activated")),
                "reason": activation.get("reason"),
            },
            "false_positive_regression": bool(evaluation_report.get("false_positive_regression")),
            "feature_log_coverage_rate": feature_log_coverage_rate,
            "feature_log_coverage_status": self._feature_log_coverage_status(feature_log_coverage_rate),
            "trap_feature_count": int(evaluation_report.get("trap_feature_count") or 0),
            "parameter_drift": parameter_drift_summary,
        }
        validation_holdout = self._validation_holdout_summary(evaluation_report)
        if validation_holdout is not None:
            summary["validation_holdout"] = validation_holdout
        return summary

    def _scorer_deployment_profile_item(self, scorer: TopicScorerVersion) -> dict[str, object]:
        evaluation_report = scorer.evaluation_report_json if isinstance(scorer.evaluation_report_json, dict) else {}
        model_ops_summary = self._model_ops_summary(scorer, evaluation_report)
        activation = model_ops_summary.get("activation")
        activation_reason = activation.get("reason") if isinstance(activation, dict) else None
        validation_holdout_status = "available" if "validation_holdout" in model_ops_summary else "missing"
        deployment_status = self._scorer_deployment_status(
            str(scorer.status),
            model_ops_summary,
            activation_reason=activation_reason,
        )
        return {
            "scorer_version_id": scorer.id,
            "scorer_version": scorer.version,
            "status": scorer.status,
            "deployment_status": deployment_status,
            "base_version": scorer.base_version,
            "example_count": int(model_ops_summary.get("example_count") or 0),
            "feature_log_coverage_status": model_ops_summary.get("feature_log_coverage_status"),
            "activation_reason": activation_reason,
            "validation_holdout_status": validation_holdout_status,
            "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
        }

    def _scorer_deployment_status(
        self,
        status: str,
        model_ops_summary: dict[str, object],
        *,
        activation_reason: object,
    ) -> str:
        if status == "active":
            return "active"
        if bool(model_ops_summary.get("false_positive_regression")):
            return "blocked"
        parameter_drift = model_ops_summary.get("parameter_drift")
        if isinstance(parameter_drift, dict) and bool(parameter_drift.get("too_large")):
            return "blocked"
        if status in {"candidate", "rejected"}:
            return "needs_manual_review" if status == "candidate" else "blocked"
        if activation_reason in {"manual_review_required", "auto_activation_disabled"}:
            return "needs_manual_review"
        return "inactive"

    def _validation_holdout_summary(self, evaluation_report: dict[str, object]) -> dict[str, object] | None:
        split = evaluation_report.get("training_validation_split")
        if not isinstance(split, dict):
            return None
        metrics = split.get("validation_metrics")
        if not isinstance(metrics, dict):
            metrics = {}
        return {
            "profile": split.get("profile"),
            "status": "available",
            "validation_example_count": int(split.get("validation_example_count") or 0),
            "validation_label_counts": split.get("validation_label_counts") if isinstance(split.get("validation_label_counts"), dict) else {},
            "positive_pass_count": int(metrics.get("positive_pass_count") or 0),
            "false_positive_regression": bool(metrics.get("false_positive_regression")),
        }

    def _feature_log_coverage_status(self, coverage_rate: float) -> str:
        if coverage_rate >= 1:
            return "complete"
        if coverage_rate > 0:
            return "partial"
        return "missing"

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

    def _float_mean(self, values: Any) -> float:
        items = list(values)
        if not items:
            return 0.0
        return round(sum(items) / len(items), 4)

    def _ratio(self, numerator: int, denominator: int) -> float:
        if denominator <= 0:
            return 0.0
        return round(numerator / denominator, 4)

    def _as_utc_datetime(self, value: object) -> datetime | None:
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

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


def _bounded_int(value: object, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return minimum
    return max(minimum, min(maximum, int(value)))


def _active_learning_topic_bucket(topic_score: int) -> str:
    if topic_score < 20:
        return "0-19"
    if topic_score < 40:
        return "20-39"
    if topic_score < 60:
        return "40-59"
    if topic_score < 80:
        return "60-79"
    return "80-100"
