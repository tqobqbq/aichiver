from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.application.topic_term_mining import mine_topic_terms_from_content
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import TopicPageLabelRecord, TopicTermCandidate, GetUrl
from webarchiver.application.topic_review_payloads import (
    LABEL_STUDIO_IMPORT_PROFILE,
    is_reviewable_url,
    label_studio_agreement_status,
    label_studio_choice,
    label_studio_reviewer,
    label_studio_review_reason,
    label_studio_selected_annotation,
    label_studio_selected_prediction,
    label_studio_task,
    label_studio_url_id,
    serialize_review_candidate,
    serialize_term_candidate,
    serialize_training_example,
    training_dataset_evaluation_report,
)
from webarchiver.scoring.term_mining import TermMiningParameters


class TopicReviewService:
    def review_queue(self, db: Session, *, limit: int = 25) -> list[dict[str, object]]:
        rows = (
            db.query(GetUrl, TopicPageLabelRecord)
            .outerjoin(TopicPageLabelRecord, TopicPageLabelRecord.url_id == GetUrl.id)
            .filter(
                GetUrl.is_deleted.is_(False),
                TopicPageLabelRecord.id.is_(None),
                GetUrl.suppression_reason.is_(None),
            )
            .order_by(
                GetUrl.topic_score.desc(),
                GetUrl.uncertainty.desc(),
                GetUrl.score.desc(),
                GetUrl.id.asc(),
            )
            .limit(max(limit * 5, limit))
            .all()
        )
        candidates = [
            serialize_review_candidate(url)
            for url, label in rows
            if label is None and is_reviewable_url(url)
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
        items_probe = self.review_queue(db, limit=limit + 1)
        items = items_probe[:limit]
        tasks = [label_studio_task(item) for item in items]
        return {
            "profile": "label-studio-inspired-topic-review-task-export-v1",
            "source": "urls_review_queue",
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
        annotation = label_studio_selected_annotation(task)
        label = TopicPageLabel(label_studio_choice(annotation))
        url_id = label_studio_url_id(task)
        reviewer = label_studio_reviewer(annotation)
        annotation_id = str(annotation.get("id") or "")
        prediction = label_studio_selected_prediction(task)
        model_label = label_studio_choice(prediction) if prediction is not None else None
        agreement_status = label_studio_agreement_status(label.value, model_label)
        evidence = {
            "profile": LABEL_STUDIO_IMPORT_PROFILE,
            "source": "label_studio_annotation_import",
            "task_id": str(task.get("id") or f"topic-review-url-{url_id}"),
            "annotation_id": annotation_id,
            "model_version": str(prediction.get("model_version") or "") if prediction is not None else None,
            "model_score": prediction.get("score") if prediction is not None else None,
            "model_label": model_label,
            "agreement_status": agreement_status,
            "review_reason": label_studio_review_reason(task),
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
            "profile": LABEL_STUDIO_IMPORT_PROFILE,
            "task_id": evidence["task_id"],
            "annotation_id": annotation_id,
            "url_id": row.url_id,
            "label": row_label,
            "reviewer": row.reviewer,
            "model_label": model_label,
            "agreement_status": agreement_status,
        }

    def list_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicTermCandidate)
            .order_by(TopicTermCandidate.created_at.desc(), TopicTermCandidate.id.desc())
            .limit(limit)
            .all()
        )
        return [serialize_term_candidate(row) for row in rows]

    def record_term_candidate_decision(
        self,
        db: Session,
        *,
        candidate_id: int,
        status: TopicTermStatus,
        reviewer: str | None,
    ) -> TopicTermCandidate | None:
        candidate = db.query(TopicTermCandidate).filter(TopicTermCandidate.id == candidate_id).one_or_none()
        if candidate is None:
            return None
        candidate.status = status
        evidence = dict(candidate.evidence_json or {})
        reviews = evidence.get("reviews")
        if not isinstance(reviews, list):
            reviews = []
        reviewed_at = datetime.now(UTC).isoformat()
        review = {"status": status.value, "reviewer": reviewer, "reviewed_at": reviewed_at}
        evidence["last_review"] = review
        evidence["reviews"] = [*reviews[-9:], review]
        candidate.evidence_json = evidence
        db.commit()
        return candidate

    def mine_content_term_candidates(self, db: Session, *, limit: int = 50) -> dict[str, object]:
        """Mine candidates from captured readable text, never from URL identity.

        The content miner owns corpus construction, contrastive scoring, and
        candidate upserts. This service only adapts its run result to the
        review API, so there is one authoritative vocabulary source.
        """
        limit = max(1, int(limit))
        run = mine_topic_terms_from_content(
            db,
            parameters=TermMiningParameters(top_k=limit),
        )
        return {
            "run": run,
            "items": self.list_term_candidates(db, limit=limit),
        }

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
        self._apply_page_label_to_url(db, url_id=url_id, label=label)
        db.commit()
        return row

    def export_training_examples(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        rows = (
            db.query(TopicPageLabelRecord, GetUrl)
            .join(GetUrl, GetUrl.id == TopicPageLabelRecord.url_id)
            .filter(GetUrl.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )
        return [serialize_training_example(label, url) for label, url in rows]

    def create_training_dataset_snapshot(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        examples = self.export_training_examples(db, limit=limit)
        return {
            "evaluation_report": training_dataset_evaluation_report(examples),
            "examples": examples,
        }

    def _apply_page_label_to_url(self, db: Session, *, url_id: int, label: TopicPageLabel) -> None:
        url = db.query(GetUrl).filter(GetUrl.id == url_id).one_or_none()
        if url is None:
            return
        if label == TopicPageLabel.IRRELEVANT:
            url.suppression_reason = "review-irrelevant"
            return
        url.suppression_reason = None
        if label == TopicPageLabel.STRONG:
            url.score = 100
            url.topic_score = 100
            url.uncertainty = 0
        elif label == TopicPageLabel.WEAK:
            url.score = min(int(url.score or 0), 40)
            url.topic_score = min(int(url.topic_score or 0), 40)
            url.uncertainty = max(int(url.uncertainty or 0), 60)
