from __future__ import annotations

import pickle

from datetime import UTC, datetime, timedelta

from types import SimpleNamespace

import pytest

from aichiver.application.platform.failures import (
    is_non_durable_platform_failure,
)

from aichiver.capture.politeness.contracts import (
    DEFAULT_RATE_LIMIT_WINDOWS,
    RateLimitDeferred,
    normalize_windows,
)

from aichiver.capture.politeness.postgres import (
    PostgresApexThrottle,
    RateLimitUnavailable,
    _database_decision,
    _validate_project_second_window_horizon,
    canonical_apex_hostname,
)

from aichiver.capture.request_cost import (
    classify_request_kind,
    request_cost_for_url,
)

from aichiver.capture.contracts import RateLimitDecision

from aichiver.integer_limits import SIGNED_INT32_MAX

from aichiver.time import PROJECT_SECOND_MAX


@pytest.fixture(autouse=True)
def _isolate_default_apex_throttle() -> None:
    from aichiver.capture.politeness import factory

    with factory._THROTTLE_LOCK:
        factory._THROTTLE = None
    try:
        yield
    finally:
        with factory._THROTTLE_LOCK:
            factory._THROTTLE = None


def test_capacity_is_bounded_by_signed_int32_storage() -> None:
    specs = normalize_windows(((30.0, SIGNED_INT32_MAX),))

    assert specs[0].limit == SIGNED_INT32_MAX
    with pytest.raises(
        ValueError,
        match=r"rate-limit capacity must be an integer in 1\.\.2147483647",
    ):
        normalize_windows(((30.0, SIGNED_INT32_MAX + 1),))


@pytest.mark.parametrize("duration", [10_000_000_000.0, 1e308])
def test_rate_limit_duration_must_fit_signed_int64_nanoseconds(
    duration: float,
) -> None:
    with pytest.raises(
        ValueError,
        match="rate-limit duration exceeds signed int64 nanoseconds",
    ):
        normalize_windows(((duration, 1),))


def test_rate_limit_duration_accepts_large_signed_int64_value() -> None:
    specs = normalize_windows(((9_000_000_000.0, 1),))

    assert specs[0].duration_ns == 9_000_000_000_000_000_000


def test_canonical_apex_hostname_is_shared_by_subdomains() -> None:
    assert canonical_apex_hostname("https://news.example.co.uk/a") == "example.co.uk"
    assert canonical_apex_hostname("https://api.example.co.uk/b") == "example.co.uk"


def test_database_decision_denial_has_no_window_updates() -> None:
    now = datetime(2026, 7, 29, tzinfo=UTC)
    specs = normalize_windows(((10.0, 1), (100.0, 2)))
    rows = {
        10_000_000_000: (now - timedelta(seconds=20), now, 1),
        100_000_000_000: (
            now - timedelta(seconds=10),
            now + timedelta(seconds=90),
            2,
        ),
    }

    decision, updates = _database_decision(
        "example.com",
        specs,
        rows,
        now=now,
        cost=1,
    )

    assert decision.allowed is False
    assert decision.retry_after_seconds == pytest.approx(90.0)
    assert [window.count for window in decision.windows] == [0, 2]
    assert updates == []


def test_database_decision_success_upserts_every_effective_window() -> None:
    now = datetime(2026, 7, 29, tzinfo=UTC)
    specs = normalize_windows(((10.0, 2), (100.0, 3)))

    decision, updates = _database_decision(
        "example.com",
        specs,
        {},
        now=now,
        cost=1,
    )

    assert decision.allowed and decision.reserved
    assert [window.count for window in decision.windows] == [1, 1]
    assert {int(update["duration_ns"]) for update in updates} == {
        10_000_000_000,
        100_000_000_000,
    }


def test_database_decision_never_writes_used_cost_above_signed_int32() -> None:
    now = datetime(2026, 8, 9, tzinfo=UTC)
    duration_ns = 60_000_000_000
    specs = normalize_windows(((60.0, SIGNED_INT32_MAX),))
    active_window = (
        now - timedelta(seconds=1),
        now + timedelta(seconds=59),
        SIGNED_INT32_MAX - 1,
    )

    accepted, updates = _database_decision(
        "example.com",
        specs,
        {duration_ns: active_window},
        now=now,
        cost=1,
    )
    denied, denied_updates = _database_decision(
        "example.com",
        specs,
        {
            duration_ns: (
                active_window[0],
                active_window[1],
                SIGNED_INT32_MAX,
            )
        },
        now=now,
        cost=1,
    )

    assert accepted.allowed is True
    assert updates[0]["used_cost"] == SIGNED_INT32_MAX
    assert denied.allowed is False
    assert denied_updates == []


@pytest.mark.parametrize("duration", [0.000_001, 0.5, 0.999_999_999])
def test_postgres_rate_limit_duration_is_at_least_one_second(
    duration: float,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    with pytest.raises(ValueError, match="at least one second"):
        PostgresApexThrottle(
            engine=engine,  # type: ignore[arg-type]
            windows=((duration, 1),),
        )


@pytest.mark.parametrize("duration", [1.000_000_001, 1.5, 60.000_001])
def test_postgres_rate_limit_duration_is_a_whole_second_multiple(
    duration: float,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    with pytest.raises(ValueError, match="whole-second multiple"):
        PostgresApexThrottle(
            engine=engine,  # type: ignore[arg-type]
            windows=((duration, 1),),
        )


@pytest.mark.parametrize("duration", [1, 1.0, 60.0, 86_400.0])
def test_postgres_rate_limit_accepts_positive_whole_seconds(
    duration: float,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=((duration, 1),),
    )

    assert throttle.default_windows[0].duration_seconds == float(duration)


def test_postgres_rate_limit_override_uses_the_same_second_precision() -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=(),
    )

    with pytest.raises(ValueError, match="whole-second multiple"):
        throttle.reserve("example.com", ((1.5, 1),))


def test_postgres_rate_limit_horizon_addition_is_checked_without_wrap() -> None:
    one_second = normalize_windows(((1.0, 1),))

    _validate_project_second_window_horizon(PROJECT_SECOND_MAX - 1, one_second)
    with pytest.raises(ValueError, match="ProjectSecond horizon"):
        _validate_project_second_window_horizon(PROJECT_SECOND_MAX, one_second)


def test_postgres_limiter_requires_fence_before_session_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=((60.0, 10),),
    )
    monkeypatch.setattr(
        "aichiver.capture.politeness.postgres.ProjectSession",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("Session must not be constructed without a fence")
        ),
    )

    with pytest.raises(RateLimitUnavailable, match="requires an execution fence"):
        throttle.reserve("example.com")


def test_default_apex_throttle_uses_postgres_backend(monkeypatch) -> None:
    from aichiver.capture.politeness import factory
    from aichiver.db import session as db_session

    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    monkeypatch.setattr(factory, "_THROTTLE", None)
    monkeypatch.setattr(db_session, "engine", engine)

    throttle = factory.apex_throttle()

    assert isinstance(throttle, PostgresApexThrottle)
    assert throttle.engine is engine


def test_rate_limit_unavailable_is_a_non_durable_platform_failure() -> None:
    assert is_non_durable_platform_failure(
        RateLimitUnavailable("global admission could not be settled")
    )


def test_rate_limit_deferred_round_trips_through_pickle_with_sent_count() -> None:
    decision = RateLimitDecision(
        apex_id=11,
        allowed=False,
        reserved=False,
        retry_after_seconds=3.5,
    )

    restored = pickle.loads(pickle.dumps(RateLimitDeferred(decision, 2)))

    assert restored.decision == decision
    assert restored.sent_count == 2
    assert "2 started transport attempt" in str(restored)


def test_rate_limit_policy_is_bounded() -> None:
    with pytest.raises(ValueError, match="at most 2 windows"):
        normalize_windows(
            ((1.0, 1), (2.0, 1), (3.0, 1)),
            max_windows=2,
        )


@pytest.mark.parametrize(
    "windows",
    [
        ((0.0, 1),),
        ((1.0, 0),),
        ((1.0, 1), (1.0, 2)),
        ((float("inf"), 1),),
    ],
)
def test_invalid_window_configuration_is_rejected(windows) -> None:
    with pytest.raises((TypeError, ValueError)):
        normalize_windows(windows)


@pytest.mark.parametrize("cost", [0, -1, True, 1.5, "10"])
def test_invalid_cost_is_rejected(cost) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=((30.0, 30),),
    )
    with pytest.raises((TypeError, ValueError)):
        throttle.reserve("example.com", cost=cost)


def test_cost_larger_than_a_window_capacity_is_a_configuration_error() -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=((30.0, 5), (3600.0, 20)),
    )

    with pytest.raises(ValueError, match=r"request cost 10 exceeds.*30s capacity 5"):
        throttle.reserve("example.com", cost=10)


@pytest.mark.parametrize(
    "path",
    [
        "api/data.json",
        "feed.xml",
        "export.csv",
        "readme.txt",
        "archive.zip",
        "backup.tar.gz",
        "bundle.wasm",
        "report.docx",
    ],
)
def test_known_non_html_extensions_use_other_cost(path: str) -> None:
    url = f"https://example.com/{path}?download=1"

    assert classify_request_kind(url) == "other"
    assert request_cost_for_url(url) == 1


@pytest.mark.parametrize(
    "path",
    ["", "articles/7", "data.unknown", "index.html", "index.php", "default.asp"],
)
def test_html_dynamic_and_unknown_routes_remain_document_cost(path: str) -> None:
    url = f"https://example.com/{path}"

    assert classify_request_kind(url) == "document"
    assert request_cost_for_url(url) == 10


def test_settings_accept_rate_limit_windows_as_env_json(monkeypatch) -> None:
    from aichiver.settings import Settings

    monkeypatch.setenv(
        "AICHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS",
        "[[10, 2], [60, 5]]",
    )

    settings = Settings()

    assert settings.crawl_apex_rate_limit_windows == ((10.0, 2), (60.0, 5))


def test_default_rate_limit_policy_uses_cost_capacities() -> None:
    from aichiver.settings import Settings

    expected = ((30.0, 30), (3600.0, 500), (86400.0, 1500))
    assert DEFAULT_RATE_LIMIT_WINDOWS == expected
    assert Settings().crawl_apex_rate_limit_windows == expected
