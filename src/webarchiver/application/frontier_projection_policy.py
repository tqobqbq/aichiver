from __future__ import annotations

from collections.abc import Callable
from typing import Any

from webarchiver.scheduler.path_heuristics import LatestUrlState, PathHeuristicHints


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
