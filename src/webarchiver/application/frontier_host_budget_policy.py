from __future__ import annotations

from datetime import datetime
from typing import Any


def pacing_policy_value(pacing_policy: dict[str, object], key: str) -> int:
    value = pacing_policy.get(key)
    if value is None:
        return 0
    return int(value)


def effective_concurrency(*, state: Any, pacing_policy: dict[str, object]) -> int:
    allowed = max(1, state.allowed_concurrency or 1)
    rolling_yield = getattr(state, "rolling_yield_score", None)
    if rolling_yield is not None and rolling_yield <= pacing_policy_value(
        pacing_policy,
        "low_yield_single_concurrency_threshold",
    ):
        return 1
    rolling_latency = getattr(state, "rolling_latency_ms", None)
    if rolling_latency is not None and rolling_latency >= pacing_policy_value(
        pacing_policy,
        "high_latency_single_concurrency_ms",
    ):
        return 1
    return allowed


def has_capacity(*, state: Any, pacing_policy: dict[str, object]) -> bool:
    return (state.in_flight_count or 0) < effective_concurrency(state=state, pacing_policy=pacing_policy)


def updated_rolling_latency(current_latency_ms: int | None, execution_latency_ms: int) -> int:
    if current_latency_ms is None:
        return execution_latency_ms
    return round((current_latency_ms * 0.7) + (execution_latency_ms * 0.3))


def policy_allows(*, state: Any, now: datetime) -> bool:
    status = str(getattr(state, "status", "active") or "active").strip().lower()
    if status != "active":
        return False
    cooldown_until = getattr(state, "cooldown_until", None)
    return cooldown_until is None or cooldown_until <= now


def attempt_snapshot(
    *,
    item: Any,
    host_budget_state: Any,
    pacing_policy: dict[str, object],
) -> dict[str, object]:
    cooldown_until = item.apex_domain.cooldown_until
    return {
        "host_budget_state_id": host_budget_state.id,
        "apex_domain_id": item.apex_domain.id,
        "apex_hostname": item.apex_domain.apex_hostname,
        "status": str(getattr(item.apex_domain, "status", "active") or "active"),
        "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
        "eligible_by_domain": item.eligible_by_domain,
        "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at is not None else None,
        "in_flight_count": host_budget_state.in_flight_count,
        "allowed_concurrency": host_budget_state.allowed_concurrency,
        "effective_allowed_concurrency": effective_concurrency(
            state=host_budget_state,
            pacing_policy=pacing_policy,
        ),
        "rolling_yield_score": host_budget_state.rolling_yield_score,
    }


def state_snapshot(state: Any) -> dict[str, object]:
    cooldown_until = state.cooldown_until
    return {
        "host_budget_state_id": state.id,
        "apex_domain_id": state.apex_domain_id,
        "host_key": state.host_key,
        "status": state.status,
        "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
        "crawl_count": state.crawl_count,
        "recent_success_count": state.recent_success_count,
        "recent_failure_count": state.recent_failure_count,
        "in_flight_count": state.in_flight_count,
        "allowed_concurrency": state.allowed_concurrency,
        "last_policy_update_source": state.last_policy_update_source,
    }
