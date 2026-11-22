from __future__ import annotations

import pickle
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from aichiver.capture.politeness import postgres
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.capture.request_cost import classify_request_kind, request_cost_for_url
from aichiver.config import Settings


def test_rate_limit_deferred_round_trips_through_pickle() -> None:
    restored = pickle.loads(pickle.dumps(RateLimitDeferred("example.com", 3.5, 10)))

    assert (restored.apex_hostname, restored.retry_after_seconds, restored.cost) == (
        "example.com", 3.5, 10,
    )
    assert "at cost 10" in str(restored)


def test_settings_accept_rate_limit_windows_as_env_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AICHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS", "[[60, 50], [10, 20]]")

    assert Settings(_env_file=None).crawl_apex_rate_limit_windows == ((10, 20), (60, 50))


def test_default_rate_limit_policy_uses_cost_capacities() -> None:
    assert Settings(_env_file=None).crawl_apex_rate_limit_windows == ((30, 30), (3600, 500), (86400, 1500))


@pytest.mark.parametrize("windows", [
    (),
    ((0, 30),),
    ((30, 9),),  # cannot admit one document request
    ((30, 30), (30, 40)),
    ((2**31, 30),),
])
def test_invalid_rate_limit_windows_fail_at_startup(windows) -> None:
    with pytest.raises(ValidationError, match="rate-limit windows"):
        Settings(_env_file=None, crawl_apex_rate_limit_windows=windows)


@pytest.mark.parametrize(
    "path",
    ["api/data.json", "feed.xml", "export.csv", "readme.txt", "archive.zip", "backup.tar.gz", "bundle.wasm", "report.docx"],
)
def test_known_non_html_extensions_use_other_cost(path: str) -> None:
    url = f"https://example.com/{path}?download=1"

    assert classify_request_kind(url) == "other"
    assert request_cost_for_url(url) == 1


@pytest.mark.parametrize("path", ["", "articles/7", "data.unknown", "index.html", "index.php", "default.asp"])
def test_html_dynamic_and_unknown_routes_remain_document_cost(path: str) -> None:
    url = f"https://example.com/{path}"

    assert classify_request_kind(url) == "document"
    assert request_cost_for_url(url) == 10


@pytest.mark.parametrize("overridden", [False, True])
def test_window_usage_normalizes_missing_and_expired_windows(overridden: bool) -> None:
    now = datetime(2026, 11, 3, tzinfo=UTC)
    defaults = ((10, 10), (20, 20), (30, 30), (40, 40))
    override = [[duration, capacity + 10] for duration, capacity in defaults] if overridden else None
    db = MagicMock(spec=Session)
    db.execute.return_value.all.return_value = [
        (now, override, 10, now - timedelta(seconds=1), 1),
        (now, override, 20, now, 2),
        (now, override, 30, now + timedelta(seconds=1), 3),
    ]

    assert postgres.window_usage(db, 7, defaults) == (
        now, overridden, [
            (duration, capacity, now + timedelta(seconds=1), 3)
            if duration == 30 else (duration, capacity, None, 0)
            for duration, capacity in (defaults if override is None else override)
        ],
    )
    db.execute.assert_called_once()
    db.scalar.assert_not_called()


def test_reservation_reads_database_time_under_lock_and_wraps_reader_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    db = MagicMock(spec=Session)
    db.__enter__.return_value = db
    monkeypatch.setattr(postgres, "Session", lambda **_kwargs: db)
    monkeypatch.setattr(postgres, "intern_apex_ids", lambda _db, _names: {"example.com": 7})
    failure = OSError("database clock unavailable")

    def execute(statement, _parameters=None):
        if "statement_timestamp()" not in str(statement):
            return MagicMock()
        setup, lock, _snapshot = db.execute.call_args_list
        assert "set_config('lock_timeout'" in str(setup.args[0])
        assert "set_config('statement_timeout'" in str(setup.args[0])
        assert "pg_advisory_xact_lock" in str(lock.args[0])
        assert lock.args[1] == {"namespace": postgres._QUOTA_LOCK_NAMESPACE, "apex_id": 7}
        raise failure

    db.execute.side_effect = execute
    throttle = postgres.PostgresApexThrottle(engine=MagicMock(), windows=((60, 10),))

    with pytest.raises(postgres.RateLimitUnavailable, match="could not be settled") as caught:
        throttle.reserve("example.com", cost=1)

    assert caught.value.__cause__ is failure
    db.commit.assert_not_called()


@pytest.mark.parametrize("method", ["get", "set"])
def test_rate_limit_policy_without_backend_fails_before_database_access(method: str) -> None:
    db = MagicMock(spec=Session)
    limits = DirectRateLimits(db, None)

    with pytest.raises(RuntimeError, match="HTTP quota backend is unavailable"):
        if method == "get":
            limits.get("example.com")
        else:
            limits.set("example.com", None)

    db.flush.assert_not_called()
    db.execute.assert_not_called()
    db.scalar.assert_not_called()
