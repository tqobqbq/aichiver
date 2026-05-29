from __future__ import annotations

from datetime import UTC, datetime, timedelta

from webarchiver.db.models import ApexDomain


def current_budget_score(apex_domain: ApexDomain) -> int:
    success_bonus = min(apex_domain.success_count, 20)
    failure_penalty = min(apex_domain.failure_count * 2, 30)
    return max(0, 50 + success_bonus - failure_penalty)


def item_backoff_minutes(attempt_count: int) -> int:
    return max(5, attempt_count * 5)


def compute_success_cooldown_seconds(apex_domain: ApexDomain) -> int:
    score = current_budget_score(apex_domain)
    return 30 if score < 55 else 15 if score < 65 else 5


def compute_failure_cooldown_minutes(apex_domain: ApexDomain, attempt_count: int) -> int:
    score = current_budget_score(apex_domain)
    return min(60, max(3, item_backoff_minutes(attempt_count) + max(0, 60 - score) // 10))


def record_domain_success(apex_domain: ApexDomain, *, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    apex_domain.crawl_count += 1
    apex_domain.success_count += 1
    apex_domain.cooldown_until = now + timedelta(seconds=compute_success_cooldown_seconds(apex_domain))


def record_domain_failure(apex_domain: ApexDomain, *, attempt_count: int, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    apex_domain.crawl_count += 1
    apex_domain.failure_count += 1
    apex_domain.cooldown_until = now + timedelta(minutes=compute_failure_cooldown_minutes(apex_domain, attempt_count))
