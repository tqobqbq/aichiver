from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.application.learning.term_mining import mine_topic_terms_from_content
from aichiver.db.enums import TopicPageLabel, TopicTermStatus
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.application.learning.review_payloads import (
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
from aichiver.learning.topic.term_mining import TermMiningParameters
from aichiver.time import unix_microseconds, unix_seconds
from aichiver.url_identity import reconstruct_persisted_url


class TopicReviewService:
    def review_queue(
        self,
        db: Session,
        *,
        limit: int = 25,
        after: tuple[int, int, int, int] | None = None,
    ) -> dict[str, object]:
        query = (
            db.query(
                GetUrl,
                GetUrlState,
                FullDomain,
                ApexDomain,
            )
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicPageLabelRecord, TopicPageLabelRecord.url_id == GetUrl.id)
            .filter(
                TopicPageLabelRecord.id.is_(None),
                GetUrlState.suppression_reason.is_(None),
            )
        )
        if after is not None:
            topic_score, uncertainty, priority, url_id = after
            query = query.filter(
                sa.or_(
                    GetUrlState.topic_score < topic_score,
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty < uncertainty,
                    ),
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty == uncertainty,
                        GetUrlState.score < priority,
                    ),
                    sa.and_(
                        GetUrlState.topic_score == topic_score,
                        GetUrlState.uncertainty == uncertainty,
                        GetUrlState.score == priority,
                        GetUrl.id > url_id,
                    ),
                )
            )
        rows = (
            query.order_by(
                GetUrlState.topic_score.desc(),
                GetUrlState.uncertainty.desc(),
                GetUrlState.score.desc(),
                GetUrl.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        page = rows[:limit]
        items = [
            serialize_review_candidate(
                url,
                state,
                original_url=_original_url(url, full_domain, apex),
            )
            for url, state, full_domain, apex in page
            if is_reviewable_url(state)
        ]
        next_cursor = None
        if len(rows) > limit and page:
            last_url, last_state = page[-1][:2]
            next_cursor = {
                "topic_score": int(last_state.topic_score),
                "uncertainty": int(last_state.uncertainty),
                "priority": int(last_state.score),
                "url_id": int(last_url.id),
            }
        return {
            "items": items,
            "has_more": len(rows) > limit,
            "next_cursor": next_cursor,
        }

    def export_label_studio_tasks(
        self, db: Session, *, limit: int = 25
    ) -> dict[str, object]:
        page = self.review_queue(db, limit=limit)
        items = page["items"]
        tasks = [label_studio_task(item) for item in items]
        return {
            "profile": "label-studio-inspired-topic-review-task-export-v1",
            "source": "urls_review_queue",
            "task_count": len(tasks),
            "task_limit": limit,
            "task_truncated": bool(page["has_more"]),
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

    def import_label_studio_annotation(
        self, db: Session, *, task: dict[str, object]
    ) -> dict[str, object]:
        annotation = label_studio_selected_annotation(task)
        label = TopicPageLabel(label_studio_choice(annotation))
        url_id = label_studio_url_id(task)
        reviewer = label_studio_reviewer(annotation)
        annotation_id = str(annotation.get("id") or "")
        prediction = label_studio_selected_prediction(task)
        model_label = (
            label_studio_choice(prediction) if prediction is not None else None
        )
        agreement_status = label_studio_agreement_status(label.value, model_label)
        evidence = {
            "profile": LABEL_STUDIO_IMPORT_PROFILE,
            "source": "label_studio_annotation_import",
            "task_id": str(task.get("id") or f"topic-review-url-{url_id}"),
            "annotation_id": annotation_id,
            "model_version": (
                str(prediction.get("model_version") or "")
                if prediction is not None
                else None
            ),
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

    def list_term_candidates(
        self, db: Session, *, limit: int = 50
    ) -> list[dict[str, object]]:
        rows = (
            db.query(TopicTermCandidate)
            .order_by(
                TopicTermCandidate.created_at.desc(), TopicTermCandidate.id.desc()
            )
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
        candidate = (
            db.query(TopicTermCandidate)
            .filter(TopicTermCandidate.id == candidate_id)
            .one_or_none()
        )
        if candidate is None:
            return None
        candidate.is_approved = {
            TopicTermStatus.PENDING: None,
            TopicTermStatus.APPROVED: True,
            TopicTermStatus.REJECTED: False,
        }[status]
        evidence = dict(candidate.evidence_json or {})
        reviews = evidence.get("reviews")
        if not isinstance(reviews, list):
            reviews = []
        reviewed_at = unix_seconds(datetime.now(UTC))
        review = {
            "status": status.value,
            "reviewer": reviewer,
            "reviewed_at": reviewed_at,
        }
        evidence["last_review"] = review
        evidence["reviews"] = [*reviews[-9:], review]
        candidate.evidence_json = evidence
        db.commit()
        return candidate

    def mine_content_term_candidates(
        self, db: Session, *, limit: int = 50
    ) -> dict[str, object]:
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
        row = TopicPageLabelRecord(
            url_id=url_id, label=label, reviewer=reviewer, evidence_json=evidence
        )
        self._apply_page_label_to_url(db, url_id=url_id, label=label)
        db.add(row)
        db.commit()
        return row

    def page_label_history(
        self,
        db: Session,
        *,
        url_id: int,
        before: tuple[datetime, int] | None,
        limit: int,
    ) -> dict[str, object]:
        identity = (
            db.query(GetUrl, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(GetUrl.id == url_id)
            .one_or_none()
        )
        if identity is None:
            raise LookupError("Topic review URL not found.")
        url, full_domain, apex = identity
        query = db.query(TopicPageLabelRecord).filter(
            TopicPageLabelRecord.url_id == url_id
        )
        latest = query.order_by(
            TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
        ).first()
        if before is not None:
            created_at, label_id = before
            query = query.filter(
                sa.or_(
                    TopicPageLabelRecord.created_at < created_at,
                    sa.and_(
                        TopicPageLabelRecord.created_at == created_at,
                        TopicPageLabelRecord.id < label_id,
                    ),
                )
            )
        rows = (
            query.order_by(
                TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
            )
            .limit(limit + 1)
            .all()
        )
        page = rows[:limit]
        next_cursor = None
        if len(rows) > limit and page:
            next_cursor = {
                "created_us": unix_microseconds(page[-1].created_at),
                "id": int(page[-1].id),
            }
        return {
            "subject": {
                "url_id": url.id,
                "url": _original_url(url, full_domain, apex),
            },
            "items": [self._page_label(row) for row in page],
            "latest": self._page_label(latest) if latest is not None else None,
            "has_more": len(rows) > limit,
            "next_cursor": next_cursor,
        }

    def export_training_examples(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        rows = (
            db.query(
                TopicPageLabelRecord,
                GetUrl,
                GetUrlState,
                FullDomain,
                ApexDomain,
            )
            .join(GetUrl, GetUrl.id == TopicPageLabelRecord.url_id)
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .order_by(
                TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc()
            )
            .limit(limit)
            .all()
        )
        return [
            serialize_training_example(
                label,
                url,
                state,
                original_url=_original_url(url, full_domain, apex),
            )
            for label, url, state, full_domain, apex in rows
        ]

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

    def _apply_page_label_to_url(
        self, db: Session, *, url_id: int, label: TopicPageLabel
    ) -> None:
        state = (
            db.query(GetUrlState)
            .filter(GetUrlState.url_id == url_id)
            .populate_existing()
            .with_for_update()
            .one_or_none()
        )
        if state is None:
            raise RuntimeError("persisted GET URL is missing its 1:1 state row")
        if label == TopicPageLabel.IRRELEVANT:
            state.suppression_reason = "review-irrelevant"
            return
        if state.score_version >= SIGNED_INT32_MAX:
            raise RuntimeError("persisted GET URL exhausted score_version")
        state.suppression_reason = None
        if label == TopicPageLabel.STRONG:
            state.score = 100
            state.topic_score = 100
            state.uncertainty = 0
        elif label == TopicPageLabel.WEAK:
            state.score = min(int(state.score or 0), 40)
            state.topic_score = min(int(state.topic_score or 0), 40)
            state.uncertainty = max(int(state.uncertainty or 0), 60)
        state.score_version += 1

    @staticmethod
    def _page_label(row: TopicPageLabelRecord) -> dict[str, object]:
        return {
            "id": row.id,
            "url_id": row.url_id,
            "label": row.label.value,
            "reviewer": row.reviewer,
            "evidence": row.evidence_json,
            "created_at": unix_seconds(row.created_at),
        }


def _original_url(url: GetUrl, full_domain: FullDomain, apex: ApexDomain) -> str:
    return reconstruct_persisted_url(
        apex_hostname=str(apex.apex_hostname),
        subdomain=full_domain.subdomain,
        is_https=bool(url.is_https),
        path=str(url.path),
    )
