from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, TopicScorerVersion, TopicTermCandidate, Url
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION
from webarchiver.application.topic_review_payloads import (
    LABEL_STUDIO_IMPORT_PROFILE,
    REVIEWABLE_FRONTIER_STATUSES,
    candidate_terms_from_frontier,
    frontier_state_snapshot,
    is_reviewable_frontier_candidate,
    label_studio_agreement_status,
    label_studio_choice,
    label_studio_reviewer,
    label_studio_review_reason,
    label_studio_selected_annotation,
    label_studio_selected_prediction,
    label_studio_task,
    label_studio_url_id,
    normalize_term_key,
    serialize_review_candidate,
    serialize_term_candidate,
    serialize_training_example,
    term_example,
    training_dataset_evaluation_report,
)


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
                TopicFrontierState.crawl_status.in_(tuple(REVIEWABLE_FRONTIER_STATUSES)),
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
            serialize_review_candidate(state, url)
            for state, url, label in rows
            if label is None and is_reviewable_frontier_candidate(state, url)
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
        tasks = [label_studio_task(item, scorer_version=scorer_version) for item in items]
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

    def mine_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicFrontierState, Url, TopicPageLabelRecord)
            .join(Url, Url.id == TopicFrontierState.url_id)
            .join(TopicPageLabelRecord, TopicPageLabelRecord.url_id == Url.id)
            .filter(TopicPageLabelRecord.label.in_((TopicPageLabel.STRONG, TopicPageLabel.IRRELEVANT)))
            .limit(max(limit * 20, limit))
            .all()
        )
        existing_by_term = {normalize_term_key(row.term): row for row in db.query(TopicTermCandidate).all()}
        mined: dict[str, dict[str, object]] = {}
        terms_by_key: dict[str, str] = {}
        for state, url, label in rows:
            for term in candidate_terms_from_frontier(state, url):
                key = normalize_term_key(term)
                if not key:
                    continue
                terms_by_key.setdefault(key, term)
                evidence = mined.setdefault(key, {"strong_count": 0, "irrelevant_count": 0, "examples": []})
                if label.label == TopicPageLabel.STRONG:
                    evidence["strong_count"] = int(evidence["strong_count"]) + 1
                    examples = evidence["examples"]
                    if isinstance(examples, list) and len(examples) < 5:
                        examples.append(term_example(state, url))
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
                    status=TopicTermStatus.PENDING,
                )
                db.add(candidate)
            else:
                candidate.evidence_json = evidence
            candidates.append(candidate)
            if len(candidates) >= limit:
                break
        db.commit()
        return [serialize_term_candidate(candidate) for candidate in candidates]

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
            serialize_training_example(label, url, state, scorer_version=scorer_version)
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
        evaluation_report = training_dataset_evaluation_report(
            examples,
            scorer_version=scorer_version,
        )
        return {
            "scorer_version": scorer_version,
            "evaluation_report": evaluation_report,
            "examples": examples,
        }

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
        before = frontier_state_snapshot(state)

        metadata = dict(state.metadata_json or {})
        metadata["last_review_label"] = label.value
        metadata["last_reviewer"] = reviewer
        reviewed_at = datetime.now(UTC)
        metadata["last_reviewed_at"] = reviewed_at.isoformat()
        if evidence:
            metadata["last_review_evidence"] = evidence
        metadata["last_review_before"] = before
        state.metadata_json = metadata

        if label == TopicPageLabel.IRRELEVANT:
            state.crawl_status = "suppressed"
            state.suppression_reason = "review-irrelevant"
            return

        if label == TopicPageLabel.STRONG:
            state.crawl_status = "revisit"
            state.suppression_reason = None
            state.priority_score = 100
            state.topic_score = 100
            state.uncertainty_score = 0
            return

        if label == TopicPageLabel.WEAK:
            state.crawl_status = "queued"
            state.suppression_reason = None
            state.priority_score = min(int(state.priority_score or 0), 40)
            state.topic_score = min(int(state.topic_score or 0), 40)
            state.uncertainty_score = max(int(state.uncertainty_score or 0), 60)
