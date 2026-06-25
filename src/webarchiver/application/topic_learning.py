from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.application import topic_active_learning, topic_scorer_training
from webarchiver.application.topic_frontier_learning import TopicFrontierLearningService
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    TopicFrontierState,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.scoring.topic_scorer_versions import (
    DEFAULT_TOPIC_SCORER_PARAMETERS,
    scorer_parameters_from_json,
)


class TopicLearningService:
    def select_topic_active_learning_candidates(
        self,
        db: Session,
        *,
        limit: int = 100,
        candidate_pool_limit: int = 1000,
    ) -> dict[str, object]:
        return topic_active_learning.select_candidates(
            db,
            active_scorer_version=self._active_topic_scorer_version(db),
            limit=limit,
            candidate_pool_limit=candidate_pool_limit,
        )

    def build_frontier_learning_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        return TopicFrontierLearningService().build_profile(db, limit=limit)

    def train_scorer_version(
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
            base_scorer_version = (
                active_scorer.version if active_scorer is not None else DEFAULT_TOPIC_SCORER_PARAMETERS.version
            )
        base_parameters = self._base_scorer_parameters(
            db,
            version=base_scorer_version,
            known_scorer=active_scorer,
        )
        now = datetime.now(UTC)
        examples = self._training_examples(db, limit=limit, scorer_version=base_scorer_version)
        snapshot = topic_scorer_training.training_snapshot(
            examples,
            limit=limit,
            scorer_version=base_scorer_version,
        )
        candidate_parameters = topic_scorer_training.candidate_parameters(
            examples,
            base_scorer_version=base_scorer_version,
            base_parameters=base_parameters,
        )
        candidate_version = topic_scorer_training.candidate_version(base_scorer_version, now=now)
        evaluation_report = topic_scorer_training.evaluation_report(
            examples,
            base_parameters=base_parameters,
            candidate_parameters=candidate_parameters,
            candidate_version=candidate_version,
            base_scorer_version=base_scorer_version,
        )
        activation_decision = topic_scorer_training.activation_decision(
            evaluation_report,
            auto_activate=auto_activate,
        )
        evaluation_report["activation_decision"] = activation_decision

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
            activated_at=now if activated else None,
            metadata_json={
                "training_snapshot": snapshot,
                "auto_activation_decision": activation_decision,
                "training_requested_at": now.isoformat(),
                "candidate_parameters": candidate_parameters,
            },
        )
        db.add(scorer)
        db.commit()
        return topic_scorer_training.serialize_scorer_training_result(
            scorer,
            training_snapshot=snapshot,
            auto_activation_decision=activation_decision,
        )

    def list_scorer_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicScorerVersion)
            .order_by(TopicScorerVersion.created_at.desc(), TopicScorerVersion.id.desc())
            .limit(limit)
            .all()
        )
        return [topic_scorer_training.serialize_scorer_version(row) for row in rows]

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
        metadata = dict(scorer.metadata_json or {})
        metadata["manual_activation"] = {
            "reviewer": reviewer,
            "activated_at": now.isoformat(),
        }
        scorer.metadata_json = metadata
        db.commit()
        return topic_scorer_training.serialize_scorer_version(scorer)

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
