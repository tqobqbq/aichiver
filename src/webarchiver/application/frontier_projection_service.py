from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.application import frontier_projection_policy
from webarchiver.application.frontier_projection_builder import build_runtime_frontier_item
from webarchiver.application.frontier_types import FrontierRow, RuntimeFrontierItem
from webarchiver.db.models import TopicScorerVersion
from webarchiver.scheduler.path_heuristics import LatestUrlState, PathHeuristicHints
from webarchiver.scheduler.url_identity import canonical_frontier_key
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


def project_frontier_rows(
    db: Session,
    rows: list[FrontierRow],
    *,
    include_suppressed: bool,
    strategy: Any,
    evaluate_path_heuristics: Callable[[str, LatestUrlState], Any],
    is_retry_candidate: Callable[[LatestUrlState], bool],
    is_revisit_candidate: Callable[[LatestUrlState], bool],
    sort_by_strategy: bool = False,
) -> list[RuntimeFrontierItem]:
    scorer_version = active_topic_scorer_version(db)
    projected = [
        item
        for item in (
            build_runtime_frontier_item(
                url_row=row.url,
                full_domain=row.full_domain,
                apex_domain=row.apex_domain,
                scorer_version=scorer_version,
                strategy=strategy,
                evaluate_path_heuristics=evaluate_path_heuristics,
                is_retry_candidate=is_retry_candidate,
                is_revisit_candidate=is_revisit_candidate,
            )
            for row in rows
        )
        if include_suppressed or item.status != "suppressed"
    ]
    if sort_by_strategy:
        projected.sort(
            key=lambda item: frontier_projection_policy.projection_sort_key(
                item,
                ranking_factors=strategy.ranking_factors,
            )
        )
    return dedupe_projected_items(projected, include_suppressed=include_suppressed)


def normalize_frontier_row(row: object | None) -> FrontierRow | None:
    if row is None:
        return None
    try:
        values = tuple(row)
    except TypeError:
        return None
    if len(values) < 3:
        return None
    url_row, full_domain, apex_domain = values[:3]
    return FrontierRow(url=url_row, full_domain=full_domain, apex_domain=apex_domain)


def active_topic_scorer_version(db: Session) -> str:
    try:
        row = (
            db.query(TopicScorerVersion)
            .filter(TopicScorerVersion.scorer_kind == "rule_weighted_topic_link", TopicScorerVersion.status == "active")
            .order_by(TopicScorerVersion.activated_at.desc(), TopicScorerVersion.id.desc())
            .first()
        )
    except Exception:
        return TOPIC_LINK_SCORER_VERSION
    if isinstance(row, TopicScorerVersion) and row.version:
        return row.version
    return TOPIC_LINK_SCORER_VERSION


def dedupe_projected_items(
    items: list[RuntimeFrontierItem],
    *,
    include_suppressed: bool,
) -> list[RuntimeFrontierItem]:
    deduped: list[RuntimeFrontierItem] = []
    seen_keys: dict[str, int] = {}
    for item in items:
        canonical_key = canonical_frontier_key(item.url.original_url)
        item.canonical_key = canonical_key
        duplicate_of_frontier_id = seen_keys.get(canonical_key)
        if duplicate_of_frontier_id is not None:
            if include_suppressed:
                _mark_duplicate(item, duplicate_of_frontier_id=duplicate_of_frontier_id)
                deduped.append(item)
            continue
        seen_keys[canonical_key] = item.frontier_id
        deduped.append(item)
    return deduped


def _mark_duplicate(item: RuntimeFrontierItem, *, duplicate_of_frontier_id: int) -> None:
    item.status = "suppressed"
    item.eligible_by_domain = False
    item.duplicate_of_frontier_id = duplicate_of_frontier_id
    item.hints = PathHeuristicHints(
        path_class=getattr(item.hints, "path_class", "other"),
        priority_hint=item.hints.priority_hint,
        revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
        suppression_hint="duplicate-canonical-url",
        should_render_hint=item.hints.should_render_hint,
        reason_tags=tuple(dict.fromkeys((*item.hints.reason_tags, "duplicate-canonical-url"))),
    )


__all__ = [
    "active_topic_scorer_version",
    "dedupe_projected_items",
    "normalize_frontier_row",
    "project_frontier_rows",
]
