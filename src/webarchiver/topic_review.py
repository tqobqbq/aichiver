from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel, TopicTermApprovalStatus
from webarchiver.db.models import (
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLinkObservation,
    TopicPageLabelRecord,
    TopicScorerVersion,
    TopicTermApproval,
    TopicTermCandidate,
    TopicTrainingExample,
    Url,
)
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


_REVIEWABLE_FRONTIER_STATUSES = {"queued", "retry", "revisit"}
_HIGH_TOPIC_THRESHOLD = 50
_UNCERTAIN_TOPIC_THRESHOLD = 50
_TERM_STOPWORDS = {"about", "click here", "continue", "home", "next", "previous", "read more", "search"}
_LABEL_STUDIO_IMPORT_PROFILE = "label-studio-inspired-topic-review-annotation-import-v1"


class TopicReviewService:
    def review_queue(self, db: Session, *, limit: int = 25) -> list[dict[str, object]]:
        rows = (
            db.query(TopicFrontierState, Url, TopicPageLabelRecord)
            .join(Url, Url.id == TopicFrontierState.url_id)
            .outerjoin(TopicPageLabelRecord, TopicPageLabelRecord.url_id == Url.id)
            .filter(
                Url.is_deleted.is_(False),
                TopicPageLabelRecord.id.is_(None),
                TopicFrontierState.suppression_reason.is_(None),
                TopicFrontierState.crawl_status.in_(tuple(_REVIEWABLE_FRONTIER_STATUSES)),
            )
            .order_by(
                TopicFrontierState.topic_score.desc(),
                TopicFrontierState.uncertainty_score.desc(),
                TopicFrontierState.priority_score.desc(),
                TopicFrontierState.id.asc(),
            )
            .limit(max(limit * 5, limit))
            .all()
        )
        candidates = [
            self._serialize_review_candidate(state, url)
            for state, url, label in rows
            if label is None and self._is_reviewable_frontier_candidate(state, url)
        ]
        candidates.sort(
            key=lambda item: (
                -int(item["topic_hit_score"]),
                -int(item["topic_uncertainty_score"]),
                -int(item["priority_score"]),
                int(item["url_id"]),
            )
        )
        return candidates[:limit]

    def export_label_studio_tasks(self, db: Session, *, limit: int = 25) -> dict[str, object]:
        scorer_version = self._normalize_scorer_version_for_db(db, scorer_version=None)
        items_probe = self.review_queue(db, limit=limit + 1)
        items = items_probe[:limit]
        tasks = [self._label_studio_task(item, scorer_version=scorer_version) for item in items]
        return {
            "profile": "label-studio-inspired-topic-review-task-export-v1",
            "source": "topic_frontier_states_review_queue",
            "scorer_version": scorer_version,
            "task_count": len(tasks),
            "task_limit": limit,
            "task_truncated": len(items_probe) > limit,
            "label_config": {
                "data_object": "url",
                "choice_from_name": "topic_label",
                "choice_to_name": "url",
                "choices": ["strong", "weak", "irrelevant"],
            },
            "tasks": tasks,
            "limitations": [
                "compact_task_export_only",
                "not_label_studio_api_sync",
                "annotation_import_requires_posted_task_payload",
                "raw_html_not_included",
                "raw_page_text_not_included",
            ],
        }

    def import_label_studio_annotation(self, db: Session, *, task: dict[str, object]) -> dict[str, object]:
        annotation = self._label_studio_selected_annotation(task)
        label = TopicPageLabel(self._label_studio_choice(annotation))
        url_id = self._label_studio_url_id(task)
        reviewer = self._label_studio_reviewer(annotation)
        annotation_id = str(annotation.get("id") or "")
        prediction = self._label_studio_selected_prediction(task)
        model_label = self._label_studio_choice(prediction) if prediction is not None else None
        agreement_status = self._label_studio_agreement_status(label.value, model_label)
        evidence = {
            "profile": _LABEL_STUDIO_IMPORT_PROFILE,
            "source": "label_studio_annotation_import",
            "task_id": str(task.get("id") or f"topic-review-url-{url_id}"),
            "annotation_id": annotation_id,
            "model_version": str(prediction.get("model_version") or "") if prediction is not None else None,
            "model_score": prediction.get("score") if prediction is not None else None,
            "model_label": model_label,
            "agreement_status": agreement_status,
            "review_reason": self._label_studio_review_reason(task),
        }
        row = self.record_page_label(
            db,
            url_id=url_id,
            label=label,
            reviewer=reviewer,
            evidence=evidence,
        )
        row_label = row.label.value if hasattr(row.label, "value") else str(row.label)
        return {
            "profile": _LABEL_STUDIO_IMPORT_PROFILE,
            "task_id": evidence["task_id"],
            "annotation_id": annotation_id,
            "url_id": row.url_id,
            "label": row_label,
            "reviewer": row.reviewer,
            "model_label": model_label,
            "agreement_status": agreement_status,
        }

    def review_qa_summary(
        self,
        db: Session,
        *,
        limit: int = 25,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = max(int(limit), 1)
        now = self._as_utc_datetime(now or datetime.now(UTC)) or datetime.now(UTC)
        pending_probe = self.review_queue(db, limit=bounded_limit + 1)
        pending_items = pending_probe[:bounded_limit]
        recent_labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(max(bounded_limit * 5, bounded_limit))
            .all()
        )
        return {
            "profile": "label-studio-inspired-topic-review-qa-summary-v1",
            "source": "topic_review_queue_and_recent_labels",
            "limit": bounded_limit,
            "pending_review": self._review_qa_pending_summary(
                pending_items,
                pending_truncated=len(pending_probe) > bounded_limit,
                limit=bounded_limit,
                now=now,
            ),
            "recent_labels": self._review_qa_recent_label_summary(recent_labels),
            "annotation_agreement": self._review_qa_annotation_agreement(recent_labels),
            "limitations": [
                "bounded_recent_window_only",
                "not_full_label_audit",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def scorer_drift_summary(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        bounded_limit = max(int(limit), 1)
        recent_labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )
        version_summaries: dict[str, dict[str, object]] = {}
        model_suggested_label_count = 0
        no_prediction_count = 0
        for label in recent_labels:
            evidence = getattr(label, "evidence_json", None)
            if not isinstance(evidence, dict):
                continue
            model_label = evidence.get("model_label")
            model_version = evidence.get("model_version")
            if not isinstance(model_label, str) or not model_label.strip():
                no_prediction_count += 1
                continue
            if not isinstance(model_version, str) or not model_version.strip():
                model_version = "unknown"
            version_key = model_version.strip()
            model_label_value = model_label.strip().lower()
            human_label_value = self._label_value(getattr(label, "label", None))
            agreement_status = str(evidence.get("agreement_status") or "unknown")
            summary = version_summaries.setdefault(
                version_key,
                {
                    "model_version": version_key,
                    "label_count": 0,
                    "model_suggested_label_count": 0,
                    "agreement_counts": Counter(),
                    "accepted_count": 0,
                    "score_total": 0.0,
                    "score_count": 0,
                    "human_label_counts": Counter(),
                    "model_label_counts": Counter(),
                },
            )
            summary["label_count"] = int(summary["label_count"]) + 1
            summary["model_suggested_label_count"] = int(summary["model_suggested_label_count"]) + 1
            agreement_counts = summary["agreement_counts"]
            human_label_counts = summary["human_label_counts"]
            model_label_counts = summary["model_label_counts"]
            if isinstance(agreement_counts, Counter):
                agreement_counts[agreement_status] += 1
            if isinstance(human_label_counts, Counter):
                human_label_counts[human_label_value] += 1
            if isinstance(model_label_counts, Counter):
                model_label_counts[model_label_value] += 1
            if model_label_value == human_label_value:
                summary["accepted_count"] = int(summary["accepted_count"]) + 1
            model_score = evidence.get("model_score")
            if isinstance(model_score, int | float) and not isinstance(model_score, bool):
                summary["score_total"] = float(summary["score_total"]) + float(model_score)
                summary["score_count"] = int(summary["score_count"]) + 1
            model_suggested_label_count += 1

        scorer_versions = [self._serialize_scorer_drift_summary(item) for item in version_summaries.values()]
        scorer_versions.sort(
            key=lambda item: (
                -int(item["model_suggested_label_count"]),
                -float(item["acceptance_rate"]),
                str(item["model_version"]),
            )
        )
        return {
            "profile": "label-studio-inspired-topic-scorer-drift-summary-v1",
            "source": "recent_label_studio_annotation_import_evidence",
            "limit": bounded_limit,
            "recent_label_count": len(recent_labels),
            "model_suggested_label_count": model_suggested_label_count,
            "no_prediction_count": no_prediction_count,
            "scorer_version_count": len(scorer_versions),
            "scorer_versions": scorer_versions,
            "limitations": [
                "bounded_recent_window_only",
                "annotation_import_evidence_only",
                "not_statistical_significance_test",
                "not_automatic_model_promotion",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def list_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicTermCandidate)
            .order_by(TopicTermCandidate.created_at.desc(), TopicTermCandidate.id.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_term_candidate(row) for row in rows]

    def record_term_candidate_decision(
        self,
        db: Session,
        *,
        candidate_id: int,
        status: TopicTermApprovalStatus,
        reviewer: str | None,
    ) -> TopicTermCandidate | None:
        candidate = db.query(TopicTermCandidate).filter(TopicTermCandidate.id == candidate_id).one_or_none()
        if candidate is None:
            return None
        candidate.status = status
        db.add(TopicTermApproval(candidate_id=candidate_id, status=status, reviewer=reviewer))
        db.commit()
        return candidate

    def mine_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicLinkObservation, TopicPageLabelRecord)
            .join(TopicPageLabelRecord, TopicPageLabelRecord.url_id == TopicLinkObservation.target_url_id)
            .filter(TopicPageLabelRecord.label.in_((TopicPageLabel.STRONG, TopicPageLabel.IRRELEVANT)))
            .limit(max(limit * 20, limit))
            .all()
        )
        existing_by_term = {self._normalize_term_key(row.term): row for row in db.query(TopicTermCandidate).all()}
        mined: dict[str, dict[str, object]] = {}
        terms_by_key: dict[str, str] = {}
        for observation, label in rows:
            for term in self._candidate_terms_from_observation(observation):
                key = self._normalize_term_key(term)
                if not key:
                    continue
                terms_by_key.setdefault(key, term)
                evidence = mined.setdefault(key, {"strong_count": 0, "irrelevant_count": 0, "examples": []})
                if label.label == TopicPageLabel.STRONG:
                    evidence["strong_count"] = int(evidence["strong_count"]) + 1
                    examples = evidence["examples"]
                    if isinstance(examples, list) and len(examples) < 5:
                        examples.append(self._term_example(observation))
                elif label.label == TopicPageLabel.IRRELEVANT:
                    evidence["irrelevant_count"] = int(evidence["irrelevant_count"]) + 1

        candidates: list[TopicTermCandidate] = []
        for key, evidence in mined.items():
            if int(evidence["strong_count"]) <= int(evidence["irrelevant_count"]):
                continue
            term = terms_by_key[key]
            candidate = existing_by_term.get(key)
            if candidate is None:
                candidate = TopicTermCandidate(
                    term=term,
                    evidence_json=evidence,
                    status=TopicTermApprovalStatus.PENDING,
                )
                db.add(candidate)
            else:
                candidate.evidence_json = evidence
            candidates.append(candidate)
            if len(candidates) >= limit:
                break
        db.commit()
        return [self._serialize_term_candidate(candidate) for candidate in candidates]

    def record_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        label: TopicPageLabel,
        reviewer: str | None,
        evidence: dict | None,
    ) -> TopicPageLabelRecord:
        row = TopicPageLabelRecord(url_id=url_id, label=label, reviewer=reviewer, evidence_json=evidence)
        db.add(row)
        self._apply_page_label_to_frontier_state(
            db,
            url_id=url_id,
            label=label,
            reviewer=reviewer,
            evidence=evidence,
        )
        db.commit()
        return row

    def export_training_examples(
        self,
        db: Session,
        *,
        limit: int = 100,
        scorer_version: str | None = None,
    ) -> list[dict[str, object]]:
        scorer_version = self._normalize_scorer_version_for_db(db, scorer_version=scorer_version)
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

    def create_training_dataset_snapshot(
        self,
        db: Session,
        *,
        limit: int = 100,
        scorer_version: str | None = None,
    ) -> dict[str, object]:
        scorer_version = self._normalize_scorer_version_for_db(db, scorer_version=scorer_version)
        examples = self.export_training_examples(db, limit=limit, scorer_version=scorer_version)
        evaluation_report = self._training_dataset_evaluation_report(
            examples,
            scorer_version=scorer_version,
        )
        now = datetime.now(UTC)
        event = FrontierLearningEvent(
            event_type="topic_training_dataset_snapshot",
            source="evaluation",
            reviewed=False,
            scorer_version=scorer_version,
            effective_at=now,
            after_json={"evaluation_report": evaluation_report},
            evidence_json={"limit": limit, "examples": examples},
        )
        db.add(event)
        db.commit()
        return {
            "scorer_version": scorer_version,
            "evaluation_report": evaluation_report,
            "examples": examples,
        }

    def export_training_example(
        self,
        db: Session,
        *,
        url_id: int | None,
        source_url: str | None,
        target_url: str | None,
        label: str,
        features: dict | None,
    ) -> TopicTrainingExample:
        row = TopicTrainingExample(
            url_id=url_id,
            source_url=source_url,
            target_url=target_url,
            label=label,
            features_json=features,
        )
        db.add(row)
        db.commit()
        return row

    def _is_reviewable_frontier_candidate(self, state: TopicFrontierState, url: Url) -> bool:
        if getattr(url, "is_deleted", False):
            return False
        if getattr(state, "suppression_reason", None):
            return False
        return str(getattr(state, "crawl_status", "") or "") in _REVIEWABLE_FRONTIER_STATUSES

    def _serialize_review_candidate(self, state: TopicFrontierState, url: Url) -> dict[str, object]:
        topic_score = int(getattr(state, "topic_score", 0) or 0)
        uncertainty_score = int(getattr(state, "uncertainty_score", 0) or 0)
        return {
            "url_id": url.id,
            "url": url.original_url,
            "crawl_status": state.crawl_status,
            "topic_hit_score": topic_score,
            "topic_uncertainty_score": uncertainty_score,
            "priority_score": int(getattr(state, "priority_score", 0) or 0),
            "score_breakdown": state.score_breakdown_json or {},
            "discovered_at": state.discovered_at.isoformat() if state.discovered_at else None,
            "review_reason": self._review_reason(topic_score=topic_score, uncertainty_score=uncertainty_score),
        }

    def _review_reason(self, *, topic_score: int, uncertainty_score: int) -> str:
        if topic_score >= _HIGH_TOPIC_THRESHOLD:
            return "high-topic"
        if uncertainty_score >= _UNCERTAIN_TOPIC_THRESHOLD:
            return "uncertain-topic"
        return "frontier-candidate"

    def _label_studio_task(self, item: dict[str, object], *, scorer_version: str) -> dict[str, object]:
        url_id = int(item["url_id"])
        topic_hit_score = int(item.get("topic_hit_score") or 0)
        suggested_label = "strong" if topic_hit_score >= _HIGH_TOPIC_THRESHOLD else "weak"
        return {
            "id": f"topic-review-url-{url_id}",
            "data": {
                "url_id": url_id,
                "url": item.get("url"),
                "review_reason": item.get("review_reason"),
            },
            "predictions": [
                {
                    "model_version": scorer_version,
                    "score": round(max(0, min(topic_hit_score, 100)) / 100, 2),
                    "result": [
                        {
                            "from_name": "topic_label",
                            "to_name": "url",
                            "type": "choices",
                            "value": {"choices": [suggested_label]},
                        }
                    ],
                }
            ],
            "meta": {
                "crawl_status": item.get("crawl_status"),
                "topic_hit_score": topic_hit_score,
                "topic_uncertainty_score": int(item.get("topic_uncertainty_score") or 0),
                "priority_score": int(item.get("priority_score") or 0),
                "score_breakdown": item.get("score_breakdown") if isinstance(item.get("score_breakdown"), dict) else {},
                "raw_html_included": False,
                "raw_page_text_included": False,
            },
        }

    def _label_studio_selected_annotation(self, task: dict[str, object]) -> dict[str, object]:
        annotations = task.get("annotations")
        if not isinstance(annotations, list) or not annotations:
            raise ValueError("missing annotation")
        annotation = annotations[-1]
        if not isinstance(annotation, dict):
            raise ValueError("invalid annotation")
        return annotation

    def _label_studio_selected_prediction(self, task: dict[str, object]) -> dict[str, object] | None:
        predictions = task.get("predictions")
        if not isinstance(predictions, list) or not predictions:
            return None
        prediction = predictions[0]
        return prediction if isinstance(prediction, dict) else None

    def _label_studio_choice(self, container: dict[str, object]) -> str:
        results = container.get("result")
        if not isinstance(results, list):
            raise ValueError("missing label result")
        for result in results:
            if not isinstance(result, dict):
                continue
            if result.get("from_name") != "topic_label" or result.get("type") != "choices":
                continue
            value = result.get("value")
            choices = value.get("choices") if isinstance(value, dict) else None
            if isinstance(choices, list) and choices:
                return str(choices[0]).strip().lower()
        raise ValueError("missing topic label choice")

    def _label_studio_url_id(self, task: dict[str, object]) -> int:
        data = task.get("data")
        if isinstance(data, dict) and data.get("url_id") is not None:
            return int(data["url_id"])
        task_id = str(task.get("id") or "")
        match = re.fullmatch(r"topic-review-url-(\d+)", task_id)
        if match is None:
            raise ValueError("missing url_id")
        return int(match.group(1))

    def _label_studio_reviewer(self, annotation: dict[str, object]) -> str | None:
        completed_by = annotation.get("completed_by")
        if isinstance(completed_by, dict):
            for key in ("email", "username", "id"):
                value = completed_by.get(key)
                if value is not None and str(value).strip():
                    return str(value).strip()
        if completed_by is not None and str(completed_by).strip():
            return str(completed_by).strip()
        return None

    def _label_studio_agreement_status(self, label: str, model_label: str | None) -> str:
        if model_label is None:
            return "no_prediction"
        if label == model_label:
            return "agreed"
        return "disagreed"

    def _label_studio_review_reason(self, task: dict[str, object]) -> str | None:
        data = task.get("data")
        if isinstance(data, dict) and data.get("review_reason") is not None:
            return str(data["review_reason"])
        return None

    def _review_qa_pending_summary(
        self,
        pending_items: list[dict[str, object]],
        *,
        pending_truncated: bool,
        limit: int,
        now: datetime,
    ) -> dict[str, object]:
        high_impact_pending = [
            self._review_qa_pending_item(item, now=now)
            for item in pending_items
        ]
        ages = [
            int(item["pending_age_seconds"])
            for item in high_impact_pending
            if isinstance(item.get("pending_age_seconds"), int)
        ]
        return {
            "pending_count": len(pending_items),
            "pending_limit": limit,
            "pending_truncated": pending_truncated,
            "max_pending_age_seconds": max(ages) if ages else 0,
            "high_impact_pending": high_impact_pending,
        }

    def _review_qa_pending_item(self, item: dict[str, object], *, now: datetime) -> dict[str, object]:
        discovered_at = self._parse_datetime(item.get("discovered_at"))
        pending_age_seconds = 0
        if discovered_at is not None:
            pending_age_seconds = max(0, int((now - discovered_at).total_seconds()))
        return {
            "url_id": int(item.get("url_id") or 0),
            "topic_hit_score": int(item.get("topic_hit_score") or 0),
            "topic_uncertainty_score": int(item.get("topic_uncertainty_score") or 0),
            "priority_score": int(item.get("priority_score") or 0),
            "review_reason": str(item.get("review_reason") or ""),
            "pending_age_seconds": pending_age_seconds,
        }

    def _review_qa_recent_label_summary(self, labels: list[TopicPageLabelRecord]) -> dict[str, object]:
        label_counts: Counter[str] = Counter()
        reviewers: set[str] = set()
        for label in labels:
            label_counts[self._label_value(getattr(label, "label", None))] += 1
            reviewer = getattr(label, "reviewer", None)
            if isinstance(reviewer, str) and reviewer.strip():
                reviewers.add(reviewer.strip())
        return {
            "recent_label_count": len(labels),
            "label_counts": dict(sorted(label_counts.items())),
            "reviewer_count": len(reviewers),
        }

    def _review_qa_annotation_agreement(self, labels: list[TopicPageLabelRecord]) -> dict[str, object]:
        agreement_counts: Counter[str] = Counter()
        model_suggested_label_count = 0
        model_suggested_label_acceptance_count = 0
        for label in labels:
            evidence = getattr(label, "evidence_json", None)
            if not isinstance(evidence, dict):
                continue
            agreement_status = str(evidence.get("agreement_status") or "unknown")
            agreement_counts[agreement_status] += 1
            model_label = evidence.get("model_label")
            if isinstance(model_label, str) and model_label.strip():
                model_suggested_label_count += 1
                if model_label.strip().lower() == self._label_value(getattr(label, "label", None)):
                    model_suggested_label_acceptance_count += 1
        return {
            "agreement_counts": dict(sorted(agreement_counts.items())),
            "model_suggested_label_count": model_suggested_label_count,
            "model_suggested_label_acceptance_count": model_suggested_label_acceptance_count,
            "model_suggested_label_acceptance_rate": round(
                model_suggested_label_acceptance_count / model_suggested_label_count,
                2,
            )
            if model_suggested_label_count
            else 0.0,
        }

    def _serialize_scorer_drift_summary(self, summary: dict[str, object]) -> dict[str, object]:
        suggested_count = int(summary["model_suggested_label_count"])
        accepted_count = int(summary["accepted_count"])
        score_count = int(summary["score_count"])
        agreement_counts = summary["agreement_counts"]
        human_label_counts = summary["human_label_counts"]
        model_label_counts = summary["model_label_counts"]
        return {
            "model_version": summary["model_version"],
            "label_count": summary["label_count"],
            "model_suggested_label_count": suggested_count,
            "agreement_counts": dict(sorted(agreement_counts.items())) if isinstance(agreement_counts, Counter) else {},
            "accepted_count": accepted_count,
            "acceptance_rate": round(accepted_count / suggested_count, 2) if suggested_count else 0.0,
            "average_model_score": round(float(summary["score_total"]) / score_count, 2) if score_count else 0.0,
            "human_label_counts": dict(sorted(human_label_counts.items())) if isinstance(human_label_counts, Counter) else {},
            "model_label_counts": dict(sorted(model_label_counts.items())) if isinstance(model_label_counts, Counter) else {},
        }

    def _label_value(self, label: object) -> str:
        if hasattr(label, "value"):
            return str(label.value)
        return str(label or "")

    def _parse_datetime(self, value: object) -> datetime | None:
        if isinstance(value, datetime):
            return self._as_utc_datetime(value)
        if not isinstance(value, str) or not value:
            return None
        try:
            return self._as_utc_datetime(datetime.fromisoformat(value))
        except ValueError:
            return None

    def _as_utc_datetime(self, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _serialize_training_example(
        self,
        label: TopicPageLabelRecord,
        url: Url,
        state: TopicFrontierState | None,
        *,
        scorer_version: str,
    ) -> dict[str, object]:
        return {
            "url_id": label.url_id,
            "url": url.original_url,
            "label": label.label.value if hasattr(label.label, "value") else str(label.label),
            "reviewer": label.reviewer,
            "evidence": label.evidence_json or {},
            "features": self._training_features(state, scorer_version=scorer_version),
        }

    def _training_features(self, state: TopicFrontierState | None, *, scorer_version: str) -> dict[str, object]:
        if state is None:
            return {"scorer_version": scorer_version}
        features: dict[str, object] = {
            "topic_hit_score": int(getattr(state, "topic_score", 0) or 0),
            "topic_uncertainty_score": int(getattr(state, "uncertainty_score", 0) or 0),
            "priority_score": int(getattr(state, "priority_score", 0) or 0),
            "crawl_status": state.crawl_status,
            "score_breakdown": state.score_breakdown_json or {},
            "scorer_version": scorer_version,
        }
        metadata = getattr(state, "metadata_json", None)
        feature_log = metadata.get("topic_feature_log") if isinstance(metadata, dict) else None
        if isinstance(feature_log, dict):
            features["feature_log"] = feature_log
        return features

    def _training_dataset_evaluation_report(
        self,
        examples: list[dict[str, object]],
        *,
        scorer_version: str,
    ) -> dict[str, object]:
        label_counts: dict[str, int] = {}
        hit_score_totals: dict[str, int] = {}
        uncertainty_score_totals: dict[str, int] = {}
        matched_signal_counts: dict[str, int] = {}
        feature_log_coverage_count = 0
        trap_feature_count = 0
        for example in examples:
            label = str(example.get("label") or "unknown")
            features = example.get("features")
            if not isinstance(features, dict):
                features = {}
            label_counts[label] = label_counts.get(label, 0) + 1
            hit_score_totals[label] = hit_score_totals.get(label, 0) + int(features.get("topic_hit_score") or 0)
            uncertainty_score_totals[label] = uncertainty_score_totals.get(label, 0) + int(
                features.get("topic_uncertainty_score") or 0
            )
            feature_log = features.get("feature_log")
            if isinstance(feature_log, dict):
                feature_log_coverage_count += 1
                if bool(feature_log.get("looks_like_trap")):
                    trap_feature_count += 1
                matched_signals = feature_log.get("matched_signals")
                if isinstance(matched_signals, list):
                    for signal in matched_signals:
                        if isinstance(signal, str) and signal:
                            matched_signal_counts[signal] = matched_signal_counts.get(signal, 0) + 1

        return {
            "example_count": len(examples),
            "label_counts": dict(sorted(label_counts.items())),
            "average_topic_hit_score_by_label": self._averages_by_label(hit_score_totals, label_counts),
            "average_topic_uncertainty_score_by_label": self._averages_by_label(
                uncertainty_score_totals,
                label_counts,
            ),
            "feature_log_coverage_count": feature_log_coverage_count,
            "feature_log_coverage_rate": round(feature_log_coverage_count / len(examples), 2) if examples else 0.0,
            "matched_signal_counts": dict(sorted(matched_signal_counts.items())),
            "trap_feature_count": trap_feature_count,
            "scorer_version": scorer_version,
        }

    def _averages_by_label(self, totals: dict[str, int], counts: dict[str, int]) -> dict[str, int]:
        return {label: round(totals[label] / counts[label]) for label in sorted(counts)}

    def _normalize_scorer_version(self, scorer_version: str | None) -> str:
        return self._normalize_scorer_version_for_db(None, scorer_version=scorer_version)

    def _normalize_scorer_version_for_db(self, db: Session | None, *, scorer_version: str | None) -> str:
        value = (scorer_version or TOPIC_LINK_SCORER_VERSION).strip()
        if scorer_version is None and db is not None:
            value = self._active_topic_scorer_version(db)
        return value or TOPIC_LINK_SCORER_VERSION

    def _active_topic_scorer_version(self, db: Session) -> str:
        try:
            row = (
                db.query(TopicScorerVersion)
                .filter(
                    TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                    TopicScorerVersion.status == "active",
                )
                .order_by(TopicScorerVersion.activated_at.desc(), TopicScorerVersion.id.desc())
                .first()
            )
        except Exception:
            return TOPIC_LINK_SCORER_VERSION
        if isinstance(row, TopicScorerVersion) and row.version:
            return row.version
        return TOPIC_LINK_SCORER_VERSION

    def _serialize_term_candidate(self, candidate: TopicTermCandidate) -> dict[str, object]:
        status = candidate.status.value if hasattr(candidate.status, "value") else str(candidate.status)
        return {
            "id": candidate.id,
            "term": candidate.term,
            "status": status,
            "evidence": candidate.evidence_json or {},
        }

    def _candidate_terms_from_observation(self, observation: TopicLinkObservation) -> list[str]:
        anchor_text = self._normalize_candidate_term(observation.anchor_text)
        if anchor_text is None:
            return []
        return [anchor_text]

    def _normalize_candidate_term(self, text: str | None) -> str | None:
        if text is None:
            return None
        term = re.sub(r"\s+", " ", text).strip()
        if not 2 <= len(term) <= 80:
            return None
        if term.lower() in _TERM_STOPWORDS:
            return None
        if term.startswith(("http://", "https://")):
            return None
        if len(term.split()) > 6:
            return None
        return term

    def _normalize_term_key(self, term: str | None) -> str:
        return re.sub(r"\s+", " ", term or "").strip().casefold()

    def _term_example(self, observation: TopicLinkObservation) -> dict[str, object]:
        score_json = observation.score_json or {}
        return {
            "source_url": observation.source_url,
            "target_url": observation.target_url,
            "anchor_text": observation.anchor_text,
            "dom_region": observation.dom_region,
            "hit_score": score_json.get("hit_score") if isinstance(score_json, dict) else None,
        }

    def _apply_page_label_to_frontier_state(
        self,
        db: Session,
        *,
        url_id: int,
        label: TopicPageLabel,
        reviewer: str | None,
        evidence: dict | None,
    ) -> None:
        state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
        if state is None:
            return
        before = self._frontier_state_snapshot(state)

        metadata = dict(state.metadata_json or {})
        metadata["last_review_label"] = label.value
        metadata["last_reviewer"] = reviewer
        reviewed_at = datetime.now(UTC)
        metadata["last_reviewed_at"] = reviewed_at.isoformat()
        if evidence:
            metadata["last_review_evidence"] = evidence
        state.metadata_json = metadata

        if label == TopicPageLabel.IRRELEVANT:
            state.crawl_status = "suppressed"
            state.suppression_reason = "review-irrelevant"
            state.retry_after = None
            state.revisit_after = None
            state.next_eligible_at = None
            self._record_page_label_learning_event(
                db,
                state=state,
                label=label,
                reviewer=reviewer,
                reviewed_at=reviewed_at,
                evidence=evidence,
                before=before,
            )
            return

        if label == TopicPageLabel.STRONG:
            state.crawl_status = "revisit"
            state.suppression_reason = None
            state.priority_score = 100
            state.topic_score = 100
            state.uncertainty_score = 0
            state.retry_after = None
            state.revisit_after = None
            state.next_eligible_at = None
            self._record_page_label_learning_event(
                db,
                state=state,
                label=label,
                reviewer=reviewer,
                reviewed_at=reviewed_at,
                evidence=evidence,
                before=before,
            )
            return

        if label == TopicPageLabel.WEAK:
            state.crawl_status = "queued"
            state.suppression_reason = None
            state.priority_score = min(int(state.priority_score or 0), 40)
            state.topic_score = min(int(state.topic_score or 0), 40)
            state.uncertainty_score = max(int(state.uncertainty_score or 0), 60)
            state.retry_after = None
            state.revisit_after = None
            state.next_eligible_at = None
            self._record_page_label_learning_event(
                db,
                state=state,
                label=label,
                reviewer=reviewer,
                reviewed_at=reviewed_at,
                evidence=evidence,
                before=before,
            )

    def _frontier_state_snapshot(self, state: TopicFrontierState) -> dict[str, object]:
        return {
            "crawl_status": state.crawl_status,
            "suppression_reason": state.suppression_reason,
            "priority_score": int(state.priority_score or 0),
            "topic_score": int(state.topic_score or 0),
            "uncertainty_score": int(state.uncertainty_score or 0),
            "retry_after": state.retry_after.isoformat() if state.retry_after else None,
            "revisit_after": state.revisit_after.isoformat() if state.revisit_after else None,
            "next_eligible_at": state.next_eligible_at.isoformat() if state.next_eligible_at else None,
            "metadata": state.metadata_json or {},
        }

    def _record_page_label_learning_event(
        self,
        db: Session,
        *,
        state: TopicFrontierState,
        label: TopicPageLabel,
        reviewer: str | None,
        reviewed_at: datetime,
        evidence: dict | None,
        before: dict[str, object],
    ) -> None:
        db.add(
            FrontierLearningEvent(
                event_type="topic_page_label_applied",
                source="human",
                reviewed=True,
                reviewed_at=reviewed_at,
                reviewer=reviewer,
                review_status="accepted",
                url_id=state.url_id,
                topic_frontier_state_id=state.id,
                effective_at=reviewed_at,
                before_json=before,
                after_json=self._frontier_state_snapshot(state),
                evidence_json={"label": label.value, "evidence": evidence or {}},
            )
        )
