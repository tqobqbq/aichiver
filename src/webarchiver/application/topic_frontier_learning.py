from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.application.topic_frontier_learning_payloads import build_topic_frontier_learning_profile


class TopicFrontierLearningService:
    def build_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        return build_topic_frontier_learning_profile(db, limit=limit)


__all__ = ["TopicFrontierLearningService"]
