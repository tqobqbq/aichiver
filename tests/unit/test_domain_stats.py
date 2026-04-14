from datetime import UTC, datetime

from types import SimpleNamespace

from webarchiver.domain_stats import compute_failure_cooldown_minutes, compute_success_cooldown_seconds, current_budget_score


def test_budget_score_responds_to_success_and_failure() -> None:
    domain = SimpleNamespace(success_count=5, failure_count=1)
    assert current_budget_score(domain) > 0


def test_success_cooldown_is_positive() -> None:
    domain = SimpleNamespace(success_count=0, failure_count=0)
    assert compute_success_cooldown_seconds(domain) > 0


def test_failure_cooldown_is_positive() -> None:
    domain = SimpleNamespace(success_count=0, failure_count=3)
    assert compute_failure_cooldown_minutes(domain, attempt_count=2) > 0
