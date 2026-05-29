from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


PROFILE = "scrapy-autothrottle-inspired-host-pacing-profile-v1"


def pacing_profile(
    *,
    projected: list[Any],
    host_budgets: list[Any],
    limit: int,
    projection_truncated: bool,
    host_budget_truncated: bool,
    now: datetime,
) -> dict[str, object]:
    wait_reason_counts: dict[str, int] = {}
    for item in projected:
        if _is_executable_projection(item) or getattr(item, "status", None) != "blocked":
            continue
        for reason in _wait_reasons(item, now=now):
            wait_reason_counts[reason] = wait_reason_counts.get(reason, 0) + 1

    host_budget_status_counts: dict[str, int] = {}
    saturated_host_budget_count = 0
    cooldown_host_budget_count = 0
    observed_latency_count = 0
    target_latency_configured_count = 0
    over_target_latency_count = 0
    adaptive_delay_configured_count = 0
    for state in host_budgets:
        status = str(getattr(state, "status", "unknown") or "unknown")
        host_budget_status_counts[status] = host_budget_status_counts.get(status, 0) + 1
        if _effective_host_budget_concurrency(state) <= int(getattr(state, "in_flight_count", 0) or 0):
            saturated_host_budget_count += 1
        cooldown_until = getattr(state, "cooldown_until", None)
        if isinstance(cooldown_until, datetime) and _aware_datetime(cooldown_until) > _aware_datetime(now):
            cooldown_host_budget_count += 1
        latency = getattr(state, "rolling_latency_ms", None)
        target_latency = getattr(state, "target_latency_ms", None)
        if isinstance(latency, int):
            observed_latency_count += 1
        if isinstance(target_latency, int):
            target_latency_configured_count += 1
        if isinstance(latency, int) and isinstance(target_latency, int) and latency > target_latency:
            over_target_latency_count += 1
        if isinstance(getattr(state, "adaptive_delay_ms", None), int):
            adaptive_delay_configured_count += 1

    projected_hosts = {
        str(getattr(getattr(item, "apex_domain", None), "apex_hostname", "") or "unknown")
        for item in projected
    }
    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection_and_host_budget_states",
        "projected_url_count": len(projected),
        "projected_host_count": len(projected_hosts),
        "scheduler_selectable_count": sum(1 for item in projected if _is_executable_projection(item)),
        "waiting_count": sum(1 for item in projected if getattr(item, "status", None) == "blocked"),
        "suppressed_count": sum(1 for item in projected if getattr(item, "status", None) == "suppressed"),
        "wait_reason_counts": dict(sorted(wait_reason_counts.items())),
        "host_budget_count": len(host_budgets),
        "host_budget_status_counts": dict(sorted(host_budget_status_counts.items())),
        "saturated_host_budget_count": saturated_host_budget_count,
        "cooldown_host_budget_count": cooldown_host_budget_count,
        "latency_profile": {
            "observed_host_budget_count": observed_latency_count,
            "target_latency_configured_count": target_latency_configured_count,
            "over_target_latency_count": over_target_latency_count,
            "adaptive_delay_configured_count": adaptive_delay_configured_count,
        },
        "sample_coverage": {
            "projection_limit": limit,
            "projected_url_count": len(projected),
            "projection_truncated": projection_truncated,
            "host_budget_limit": limit,
            "host_budget_count": len(host_budgets),
            "host_budget_truncated": host_budget_truncated,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_full_frontier_queue",
            "not_runtime_autothrottle_controller",
            "raw_urls_not_returned",
            "not_worker_lease",
        ],
    }


def _wait_reasons(item: Any, *, now: datetime) -> tuple[str, ...]:
    reasons: list[str] = []
    hints = getattr(item, "hints", None)
    reason_tags = tuple(getattr(hints, "reason_tags", ()) or ())
    if "robots-crawl-delay" in reason_tags:
        reasons.append("robots_crawl_delay")
    if "robots-request-rate" in reason_tags:
        reasons.append("robots_request_rate")
    state = getattr(item, "frontier_state", None)
    next_eligible_at = getattr(state, "next_eligible_at", None) if state is not None else None
    if isinstance(next_eligible_at, datetime) and _aware_datetime(next_eligible_at) > _aware_datetime(now):
        reasons.append("frontier_next_eligible")
    cooldown_until = getattr(getattr(item, "apex_domain", None), "cooldown_until", None)
    if isinstance(cooldown_until, datetime) and _aware_datetime(cooldown_until) > _aware_datetime(now):
        reasons.append("domain_cooldown")
    if "domain-quota-window" in reason_tags:
        reasons.append("domain_quota_window")
    if not reasons and getattr(item, "next_eligible_at", None) is not None:
        reasons.append("next_eligible")
    return tuple(dict.fromkeys(reasons))


def _is_executable_projection(item: Any) -> bool:
    status = str(getattr(item, "status", None) or "unknown")
    hints = getattr(item, "hints", None)
    return (
        status in {"queued", "retry", "revisit"}
        and bool(getattr(item, "eligible_by_domain", False))
        and getattr(item, "next_eligible_at", None) is None
        and getattr(hints, "suppression_hint", None) is None
    )


def _effective_host_budget_concurrency(state: Any) -> int:
    allowed = getattr(state, "allowed_concurrency", None)
    if isinstance(allowed, bool) or not isinstance(allowed, int) or allowed < 1:
        return 1
    return min(allowed, 100)


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
