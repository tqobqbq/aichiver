"""Host learning functions and the immutable snapshots they return."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.policy import FrontierPolicy

from .rpc import expose


@dataclass(frozen=True, slots=True)
class LearningLineageSnapshot:
    """Immutable frontier-policy and vocabulary snapshot.

    ``frontier`` is None while topic learning is disabled; discovery then
    admits every target-accepted page link.
    """

    frontier: FrontierPolicy | None = None
    keyword_matcher: KeywordMatcherSnapshot | None = None


predict_page = expose(
    "learning.predict_page",
    doc="Score one HTML document with the page model; read-only and fail-open to unavailable.",
)
status_lineage = expose(
    "learning.status_lineage",
    doc="Read the lineage once per call; later reads in the same call reuse it.",
)


__all__ = [
    "FrontierPolicy",
    "KeywordMatcherSnapshot",
    "LearningLineageSnapshot",
    "predict_page",
    "status_lineage",
]
