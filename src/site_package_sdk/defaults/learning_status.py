"""Read-only learning status projections shared by default package hooks."""

from __future__ import annotations

from .. import learning
from ..learning import KeywordMatcherSnapshot, LearningLineageSnapshot


def operation_learning_snapshot() -> LearningLineageSnapshot | None:
    """Read the call-frozen learning status, failing open when unavailable."""

    try:
        return learning.status_lineage()
    except Exception:
        return None


def operation_keyword_matcher(
    snapshot: LearningLineageSnapshot | None,
) -> KeywordMatcherSnapshot | None:
    return None if snapshot is None else snapshot.keyword_matcher


def operation_predicts(snapshot: LearningLineageSnapshot | None) -> bool:
    policy = None if snapshot is None else snapshot.decision_policy
    return policy is not None and policy.predicts


__all__ = [
    "operation_keyword_matcher",
    "operation_learning_snapshot",
    "operation_predicts",
]
