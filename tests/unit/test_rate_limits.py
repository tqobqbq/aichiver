from datetime import UTC, datetime, timedelta

from webarchiver.scheduler.rate_limits import RateLimitWindow


def test_rate_limit_window_enforces_limit() -> None:
    now = datetime.now(UTC)
    window = RateLimitWindow(limit=2, interval_seconds=60)
    assert window.allow(now)
    assert window.allow(now)
    assert not window.allow(now)


def test_rate_limit_window_resets_after_interval() -> None:
    now = datetime.now(UTC)
    window = RateLimitWindow(limit=1, interval_seconds=60)
    assert window.allow(now)
    assert not window.allow(now)
    assert window.allow(now + timedelta(seconds=61))
