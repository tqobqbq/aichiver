"""Read-only learning status projections shared by default package hooks."""

from __future__ import annotations

from ..learning import KeywordMatcherSnapshot, LearningLineageSnapshot


def operation_learning_snapshot(
    learning: object,
) -> LearningLineageSnapshot | None:
    """Read the operation-frozen learning status, failing open when unavailable."""

    status = getattr(learning, "status_lineage", None)
    if not callable(status):
        return None
    try:
        snapshot = status()
    except Exception:
        return None
    return snapshot if type(snapshot) is LearningLineageSnapshot else None


def operation_keyword_matcher(
    snapshot: LearningLineageSnapshot | None,
) -> KeywordMatcherSnapshot | None:
    matcher = None if snapshot is None else snapshot.keyword_matcher
    return matcher if type(matcher) is KeywordMatcherSnapshot else None


def operation_predicts(snapshot: LearningLineageSnapshot | None) -> bool:
    policy = None if snapshot is None else snapshot.decision_policy
    return policy is not None and policy.predicts


__all__ = [
    "operation_keyword_matcher",
    "operation_learning_snapshot",
    "operation_predicts",
]
