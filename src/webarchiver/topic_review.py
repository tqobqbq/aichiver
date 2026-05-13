from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicPageLabelRecord, TopicTrainingExample


class TopicReviewService:
    def review_queue(self, db: Session, *, limit: int = 25) -> list[dict[str, object]]:
        return []

    def list_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        return []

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
        db.commit()
        return row

    def export_training_examples(self, db: Session, *, limit: int = 100) -> list[dict[str, object]]:
        return []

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
