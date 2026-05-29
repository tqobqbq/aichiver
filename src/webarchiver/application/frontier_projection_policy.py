from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from webarchiver.scheduler.path_heuristics import LatestUrlState, PathHeuristicHints

_UNCHANGED = object()


@dataclass(frozen=True, slots=True)
class DomainAttemptInfo:
    count_in_quota_window: int = 0
    oldest_in_quota_window: datetime | None = None
    latest_in_quota_window: datetime | None = None
    attempted_at: tuple[datetime, ...] = ()


def recent_domain_attempt_info(
    rows: list[Any],
    *,
    now: datetime,
    domain_quota_window: timedelta,
) -> dict[int, DomainAttemptInfo]:
    count_by_domain: dict[int, int] = {}
    oldest_by_domain: dict[int, datetime] = {}
    latest_by_domain: dict[int, datetime] = {}
    attempts_by_domain: dict[int, list[datetime]] = {}
    for row in rows:
        url_row = row.url
        apex_domain = row.apex_domain
        if url_row.last_attempted_at is None:
            continue
        attempts_by_domain.setdefault(apex_domain.id, []).append(url_row.last_attempted_at)
        if now - url_row.last_attempted_at > domain_quota_window:
            continue
        count_by_domain[apex_domain.id] = count_by_domain.get(apex_domain.id, 0) + 1
        oldest = oldest_by_domain.get(apex_domain.id)
        if oldest is None or url_row.last_attempted_at < oldest:
            oldest_by_domain[apex_domain.id] = url_row.last_attempted_at
        latest = latest_by_domain.get(apex_domain.id)
        if latest is None or url_row.last_attempted_at > latest:
            latest_by_domain[apex_domain.id] = url_row.last_attempted_at
    return {
        apex_domain_id: DomainAttemptInfo(
            count_in_quota_window=count_by_domain.get(apex_domain_id, 0),
            oldest_in_quota_window=oldest_by_domain.get(apex_domain_id),
            latest_in_quota_window=latest_by_domain.get(apex_domain_id),
            attempted_at=tuple(sorted(attempts, reverse=True)),
        )
        for apex_domain_id, attempts in attempts_by_domain.items()
    }


def domain_is_over_quota(
    *,
    recent_domain_attempt_count: int,
    domain_quota_limit: int,
) -> bool:
    return recent_domain_attempt_count >= domain_quota_limit


def domain_policy_suppression(apex_domain: Any) -> str | None:
    status = str(getattr(apex_domain, "status", "active") or "active").strip().lower()
    if status == "banned":
        return "domain-banned"
    if status == "paused":
        return "domain-paused"
    return None


def eligible_by_domain(
    *,
    domain_policy_suppression: str | None,
    over_quota: bool,
    cooldown_until: datetime | None,
    now: datetime,
) -> bool:
    return domain_policy_suppression is None and not over_quota and (cooldown_until is None or cooldown_until <= now)


def domain_next_eligible_at(
    *,
    cooldown_until: datetime | None,
    over_quota: bool,
    oldest_attempt_in_window: datetime | None,
    now: datetime,
    domain_quota_window: timedelta,
) -> datetime | None:
    if not over_quota and (cooldown_until is None or cooldown_until <= now):
        return None
    candidates: list[datetime] = []
    if cooldown_until is not None and cooldown_until > now:
        candidates.append(cooldown_until)
    if over_quota and oldest_attempt_in_window is not None:
        candidates.append(oldest_attempt_in_window + domain_quota_window)
    return max(candidates) if candidates else None


def frontier_next_eligible_at(
    state: Any | None,
    *,
    now: datetime,
) -> datetime | None:
    if state is None:
        return None
    compact_next_eligible = getattr(state, "next_eligible_at", None)
    if compact_next_eligible is not None and compact_next_eligible > now:
        return compact_next_eligible
    if state.crawl_status == "retry" and state.retry_after is not None and state.retry_after > now:
        return state.retry_after
    if state.crawl_status == "revisit" and state.revisit_after is not None and state.revisit_after > now:
        return state.revisit_after
    return None


def later_next_eligible_at(*candidates: datetime | None) -> datetime | None:
    concrete_candidates = tuple(candidate for candidate in candidates if candidate is not None)
    return max(concrete_candidates) if concrete_candidates else None


def hard_suppression(
    *,
    domain_policy_suppression: str | None,
    over_quota: bool,
) -> str | None:
    return domain_policy_suppression or ("domain-quota-window" if over_quota else None)


def persisted_suppression(
    *,
    frontier_state: Any | None,
    focus_suppression: str | None,
) -> str | None:
    if frontier_state is None:
        return focus_suppression
    return focus_suppression or frontier_state.suppression_reason


def topic_breakdown_with_branch_yield(
    frontier_state: Any | None,
    *,
    branch_yield_adjustment: int,
) -> dict[str, int] | None:
    topic_breakdown = dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else None
    if branch_yield_adjustment != 0:
        if topic_breakdown is None:
            topic_breakdown = {}
        topic_breakdown["branch_yield_adjustment"] = branch_yield_adjustment
    return topic_breakdown


def final_projected_status(
    *,
    base_status: str,
    frontier_state: Any | None,
    hard_suppression: str | None,
    hints: PathHeuristicHints,
    frontier_next_eligible_at: datetime | None,
    robots_next_eligible: object | None,
) -> str:
    status = base_status
    if frontier_state is not None and hard_suppression is None and hints.suppression_hint is None:
        status = frontier_state.crawl_status
    if (
        (frontier_next_eligible_at is not None or robots_next_eligible is not None)
        and hard_suppression is None
        and hints.suppression_hint is None
    ):
        return "blocked"
    return status


def projection_sort_key(
    item: Any,
    *,
    ranking_factors: tuple[str, ...],
) -> tuple[int, ...]:
    factor_keys: list[int] = []
    for factor in ranking_factors:
        if factor in {"domain_eligibility", "suppression"}:
            continue
        factor_keys.append(-ranking_factor_value(item, factor, ranking_factors))
    return (
        0 if item.eligible_by_domain else 1,
        0 if item.hints.suppression_hint is None else 1,
        *factor_keys,
        item.frontier_id,
    )


def ranking_factor_value(
    item: Any,
    factor: str,
    ranking_factors: tuple[str, ...],
) -> int:
    if factor == "topic_score":
        score = item.topic_hit_score
        if "branch_yield_adjustment" in ranking_factors:
            score += item.branch_yield_adjustment
        return score
    if factor == "branch_yield_adjustment":
        if "topic_score" in ranking_factors:
            return 0
        return item.branch_yield_adjustment
    if factor == "uncertainty":
        return item.topic_uncertainty_score
    if factor == "path_priority":
        return item.hints.priority_hint
    if factor == "render_hint":
        return int(item.hints.should_render_hint)
    return 0


def focus_policy_suppression(
    *,
    frontier_state: Any | None,
    source_frontier_state: Any | None,
    focus_policy: dict[str, object],
) -> str | None:
    if frontier_state is None or source_frontier_state is None:
        return None
    if focus_policy.get("mode") != "hard-focus":
        return None
    if focus_policy.get("irrelevant_page_outlink_policy") != "discard":
        return None
    if source_frontier_state.topic_score <= 0:
        return "hard-focus-source-irrelevant"
    return None


def apply_rendering_policy(
    hints: PathHeuristicHints,
    *,
    rendering_policy: dict[str, object],
) -> PathHeuristicHints:
    mode = rendering_policy.get("browser_capture_mode")
    if mode == "always":
        return PathHeuristicHints(
            path_class=getattr(hints, "path_class", "other"),
            priority_hint=hints.priority_hint,
            revisit_hint=getattr(hints, "revisit_hint", "normal"),
            suppression_hint=hints.suppression_hint,
            should_render_hint=True,
            reason_tags=tuple(dict.fromkeys((*hints.reason_tags, "rendering-policy-always"))),
        )
    if mode == "never":
        return PathHeuristicHints(
            path_class=getattr(hints, "path_class", "other"),
            priority_hint=hints.priority_hint,
            revisit_hint=getattr(hints, "revisit_hint", "normal"),
            suppression_hint=hints.suppression_hint,
            should_render_hint=False,
            reason_tags=tuple(dict.fromkeys((*hints.reason_tags, "rendering-policy-never"))),
        )
    return hints


def with_hint_overrides(
    hints: PathHeuristicHints,
    *,
    priority_hint: int | None = None,
    suppression_hint: object = _UNCHANGED,
    reason_tags: tuple[str, ...] = (),
) -> PathHeuristicHints:
    resolved_suppression_hint = (
        hints.suppression_hint if suppression_hint is _UNCHANGED else cast(str | None, suppression_hint)
    )
    return PathHeuristicHints(
        path_class=getattr(hints, "path_class", "other"),
        priority_hint=hints.priority_hint if priority_hint is None else priority_hint,
        revisit_hint=getattr(hints, "revisit_hint", "normal"),
        suppression_hint=resolved_suppression_hint,
        should_render_hint=hints.should_render_hint,
        reason_tags=tuple(dict.fromkeys((*hints.reason_tags, *reason_tags))),
    )


def projected_status(
    *,
    latest_state: LatestUrlState,
    hints: PathHeuristicHints,
    eligible_by_domain: bool,
    is_retry_candidate: Callable[[LatestUrlState], bool],
    is_revisit_candidate: Callable[[LatestUrlState], bool],
) -> str:
    if hints.suppression_hint == "domain-quota-window":
        return "blocked"
    if hints.suppression_hint is not None:
        return "suppressed"
    if not eligible_by_domain:
        return "blocked"
    if is_retry_candidate(latest_state):
        return "retry"
    if is_revisit_candidate(latest_state):
        return "revisit"
    return "queued"
