from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from aichiver.execution_gates.context import ExecutionFence
from aichiver.site_ai.authoring.generation.validation import ValidationResult
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.authoring.review.snapshots import ApprovedKnowledgeSnapshot
from aichiver.site_ai.authoring.tools.live_fetch_provenance import LiveFetchProvenance
from aichiver.site_ai.package.contract import PackageContract

ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]
CandidateValidator = Callable[[PackageContract], ValidationResult]


@dataclass(slots=True)
class SiteAiToolContext:
    db: Session
    apex_domain_id: int
    apex_hostname: str
    execution_scope: ExecutionFence | None = None
    storage: Any | None = None
    archive_service: Any | None = None
    package_path: str | None = None
    reference_root: str | None = None
    reference_sha256: str | None = None
    script_table_names: tuple[str, ...] = ()
    review_events: list[dict[str, object]] = field(default_factory=list)
    artifact_read_ranges: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    live_response_cache: dict[str, object] = field(default_factory=dict)
    live_fetch_provenance: LiveFetchProvenance | None = None
    candidate_knowledge_scope_id: str | None = None
    candidate_knowledge_baseline: dict[str, str] | None = None
    approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None
    authoring_topic_context: AuthoringTopicContext | None = None
    phase: str | None = None
    candidate_validator: CandidateValidator | None = None
    _close_callback: Callable[[], None] | None = field(default=None, repr=False)

    def close(self) -> None:
        callback, self._close_callback = self._close_callback, None
        if callback is not None:
            callback()


def prepare_tool_context(context: object) -> None:
    if (
        getattr(context, "candidate_knowledge_baseline", None) is None
        and getattr(context, "candidate_knowledge_scope_id", None) is not None
        and hasattr(context, "apex_domain_id")
    ):
        from aichiver.site_ai.authoring.review.snapshots import (
            candidate_knowledge_snapshot,
        )

        setattr(
            context,
            "candidate_knowledge_baseline",
            candidate_knowledge_snapshot(
                apex_domain_id=int(getattr(context, "apex_domain_id")),
                candidate_scope_id=str(
                    getattr(context, "candidate_knowledge_scope_id")
                ),
            ),
        )
    if getattr(context, "approved_knowledge_snapshot", None) is None and hasattr(
        context, "apex_domain_id"
    ):
        from aichiver.site_ai.authoring.review.assets import ensure_global_knowledge
        from aichiver.site_ai.authoring.review.snapshots import (
            capture_approved_knowledge_snapshot,
        )

        ensure_global_knowledge()
        setattr(
            context,
            "approved_knowledge_snapshot",
            capture_approved_knowledge_snapshot(),
        )


__all__ = [
    "CandidateValidator",
    "SiteAiToolContext",
    "ToolExecutor",
    "prepare_tool_context",
]
