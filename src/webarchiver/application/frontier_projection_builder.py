from __future__ import annotations

from collections.abc import Callable
from typing import Any

from webarchiver.application import frontier_projection_policy
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.db.models import ApexDomain, FullDomain, Url
from webarchiver.scheduler.path_heuristics import LatestUrlState


def build_runtime_frontier_item(
    *,
    url_row: Url,
    full_domain: FullDomain,
    apex_domain: ApexDomain,
    scorer_version: str,
    strategy: object,
    evaluate_path_heuristics: Callable[..., Any],
    is_retry_candidate: Callable[[LatestUrlState], bool],
    is_revisit_candidate: Callable[[LatestUrlState], bool],
) -> RuntimeFrontierItem:
    latest_state = LatestUrlState(
        last_attempted_at=url_row.last_attempted_at,
        last_success_at=url_row.last_success_at,
        last_capture_id=url_row.last_capture_id,
        last_http_status=url_row.last_http_status,
        last_error_kind=url_row.last_error_kind,
        consecutive_failures=url_row.consecutive_failures,
    )
    hints = evaluate_path_heuristics(url_row.original_url, latest_state=latest_state)
    hints = frontier_projection_policy.apply_rendering_policy(
        hints,
        rendering_policy=strategy.rendering_policy,
    )
    domain_suppression = frontier_projection_policy.domain_policy_suppression(apex_domain)
    operator_suppression = url_row.suppression_reason if url_row.state == "suppressed" else None
    suppression = domain_suppression or operator_suppression
    hints = frontier_projection_policy.with_hint_overrides(
        hints,
        priority_hint=url_row.score if url_row.score > 0 else None,
        suppression_hint=suppression or hints.suppression_hint,
        reason_tags=tuple(reason for reason in (domain_suppression, operator_suppression) if reason),
    )
    eligible_by_domain = domain_suppression is None
    base_status = frontier_projection_policy.projected_status(
        latest_state=latest_state,
        hints=hints,
        eligible_by_domain=eligible_by_domain,
        is_retry_candidate=is_retry_candidate,
        is_revisit_candidate=is_revisit_candidate,
    )
    status = frontier_projection_policy.final_projected_status(
        base_status=base_status,
        url_state=url_row.state,
        hints=hints,
    )
    return RuntimeFrontierItem(
        frontier_id=url_row.id,
        url=url_row,
        full_domain=full_domain,
        apex_domain=apex_domain,
        hints=hints,
        status=status,
        eligible_by_domain=eligible_by_domain,
        topic_hit_score=url_row.topic_score,
        topic_uncertainty_score=url_row.uncertainty,
        scorer_version=scorer_version,
    )


__all__ = ["build_runtime_frontier_item"]
