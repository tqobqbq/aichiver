from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from webarchiver.scheduler.path_heuristics import LatestUrlState, PathHeuristicHints

_UNCHANGED = object()

# urls.state values that operators (or the runner) set explicitly; everything
# else (queued/retry/revisit/blocked/suppressed) is derived at projection time.
OVERRIDE_URL_STATES = ("pending_human", "post_completed", "suppressed", "retired")


def domain_policy_suppression(apex_domain: Any) -> str | None:
    status = str(getattr(apex_domain, "status", "active") or "active").strip().lower()
    if status == "banned":
        return "domain-banned"
    if status == "paused":
        return "domain-paused"
    return None


def final_projected_status(*, base_status: str, url_state: str, hints: PathHeuristicHints) -> str:
    if hints.suppression_hint is not None:
        return base_status
    if url_state in OVERRIDE_URL_STATES:
        return url_state
    return base_status


def projection_sort_key(
    item: Any,
    *,
    ranking_factors: tuple[str, ...],
) -> tuple[int, ...]:
    factor_keys: list[int] = []
    for factor in ranking_factors:
        if factor in {"domain_eligibility", "suppression"}:
            continue
        factor_keys.append(-ranking_factor_value(item, factor))
    return (
        0 if item.eligible_by_domain else 1,
        0 if item.hints.suppression_hint is None else 1,
        *factor_keys,
        item.frontier_id,
    )


def ranking_factor_value(item: Any, factor: str) -> int:
    if factor == "topic_score":
        return item.topic_hit_score
    if factor == "uncertainty":
        return item.topic_uncertainty_score
    if factor == "path_priority":
        return item.hints.priority_hint
    if factor == "render_hint":
        return int(item.hints.should_render_hint)
    return 0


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
    if hints.suppression_hint is not None:
        return "suppressed"
    if not eligible_by_domain:
        return "blocked"
    if is_retry_candidate(latest_state):
        return "retry"
    if is_revisit_candidate(latest_state):
        return "revisit"
    return "queued"
