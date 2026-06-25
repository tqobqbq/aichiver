from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from webarchiver.application import frontier_projection_policy
from webarchiver.application import frontier_robots_policy
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url
from webarchiver.scheduler.path_heuristics import LatestUrlState


def build_runtime_frontier_item(
    *,
    url_row: Url,
    full_domain: FullDomain,
    apex_domain: ApexDomain,
    frontier_state: TopicFrontierState | None,
    source_frontier_state: TopicFrontierState | None,
    now: datetime,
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
    domain_policy_suppression = frontier_projection_policy.domain_policy_suppression(apex_domain)
    focus_suppression = frontier_projection_policy.focus_policy_suppression(
        frontier_state=frontier_state,
        source_frontier_state=source_frontier_state,
        focus_policy=strategy.focus_policy,
    )
    persisted_suppression = frontier_projection_policy.persisted_suppression(
        frontier_state=frontier_state,
        focus_suppression=focus_suppression,
    )
    if frontier_state is not None:
        hints = frontier_projection_policy.with_hint_overrides(
            hints,
            priority_hint=frontier_state.priority_score,
            suppression_hint=domain_policy_suppression or persisted_suppression,
            reason_tags=tuple(reason for reason in (domain_policy_suppression, persisted_suppression) if reason),
        )
    elif domain_policy_suppression is not None:
        hints = frontier_projection_policy.with_hint_overrides(
            hints,
            suppression_hint=domain_policy_suppression,
            reason_tags=(domain_policy_suppression,),
        )
    robots_policy_evidence = frontier_robots_policy.evidence_for_item(
        target_url=url_row.original_url,
        apex_domain=apex_domain,
        robots_policy=strategy.robots_policy,
    )
    robots_next_eligible = frontier_robots_policy.next_eligible_at(
        robots_policy_evidence,
        latest_attempt_in_window=url_row.last_attempted_at,
        domain_attempted_at=tuple(t for t in (url_row.last_attempted_at,) if t is not None),
        now=now,
        robots_policy=strategy.robots_policy,
    )
    next_eligible = None
    if robots_next_eligible is not None:
        next_eligible, robots_reason_tags = robots_next_eligible
        if hints.suppression_hint is None:
            hints = frontier_projection_policy.with_hint_overrides(hints, reason_tags=robots_reason_tags)
    if strategy.robots_policy.get("respect_allow_disallow") is True and robots_policy_evidence.get("status") == "disallowed":
        hints = frontier_projection_policy.with_hint_overrides(
            hints,
            suppression_hint=hints.suppression_hint or "robots-disallowed",
            reason_tags=("robots-disallowed",),
        )
    eligible_by_domain = domain_policy_suppression is None
    base_status = frontier_projection_policy.projected_status(
        latest_state=latest_state,
        hints=hints,
        eligible_by_domain=eligible_by_domain,
        is_retry_candidate=is_retry_candidate,
        is_revisit_candidate=is_revisit_candidate,
    )
    status = frontier_projection_policy.final_projected_status(
        base_status=base_status,
        frontier_state=frontier_state,
        hard_suppression=domain_policy_suppression,
        hints=hints,
        frontier_wait_until=None,
        robots_next_eligible=robots_next_eligible,
    )
    topic_breakdown = dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else None
    return RuntimeFrontierItem(
        frontier_id=url_row.id,
        url=url_row,
        full_domain=full_domain,
        apex_domain=apex_domain,
        hints=hints,
        status=status,
        eligible_by_domain=eligible_by_domain,
        next_eligible_at=next_eligible,
        attempt_count=url_row.consecutive_failures,
        topic_hit_score=frontier_state.topic_score if frontier_state is not None else 0,
        topic_uncertainty_score=frontier_state.uncertainty_score if frontier_state is not None else 100,
        topic_breakdown=topic_breakdown,
        scorer_version=scorer_version,
        frontier_state=frontier_state,
        robots_policy_evidence=robots_policy_evidence,
    )


__all__ = ["build_runtime_frontier_item"]
