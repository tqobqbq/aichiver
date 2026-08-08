from __future__ import annotations

import pickle
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from webarchiver.application.platform_failures import (
    is_non_durable_platform_failure,
)
from webarchiver.capture.politeness import (
    ApexThrottle,
    RateLimitDeferred,
    _normalize_windows,
)
from webarchiver.capture.global_politeness import (
    PostgresApexThrottle,
    RateLimitUnavailable,
    _database_decision,
    canonical_apex_hostname,
)
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.capture.request_cost import (
    classify_request_kind,
    request_cost_for_url,
)
from webarchiver.capture.contracts import RateLimitDecision


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class _ExecutionFence:
    def __init__(self, *, fail_on_assertion: int | None = None) -> None:
        self.assertions = 0
        self.fail_on_assertion = fail_on_assertion
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        self.assertions += 1
        if self.assertions == self.fail_on_assertion:
            raise ConnectionError("execution gate lease was lost")

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined_by = cause


def test_fixed_windows_are_atomic_and_denial_does_not_reset_expired_state() -> None:
    clock = _Clock()
    throttle = ApexThrottle(windows=((10.0, 1), (100.0, 2)), clock=clock)

    assert throttle.reserve(7).allowed is True
    before = dict(throttle._states[7].windows)

    denied = throttle.reserve(7)

    assert denied.allowed is False
    assert denied.reserved is False
    assert denied.retry_after_seconds == pytest.approx(10.0)
    assert throttle._states[7].windows == before

    clock.value += 10.0
    assert throttle.reserve(7).allowed is True
    short_after_second = throttle._states[7].windows[10_000_000_000]
    long_after_second = throttle._states[7].windows[100_000_000_000]
    assert short_after_second.count == 1
    assert long_after_second.count == 2

    # The short window expires, but the long window still denies. The short
    # window's old end/count remain byte-for-byte unchanged until a whole
    # multi-window reservation succeeds.
    clock.value += 10.0
    before = dict(throttle._states[7].windows)
    denied = throttle.reserve(7)
    assert denied.allowed is False
    assert denied.retry_after_seconds == pytest.approx(80.0)
    assert throttle._states[7].windows == before


def test_retry_after_uses_latest_exhausted_window_end() -> None:
    clock = _Clock()
    throttle = ApexThrottle(windows=((10.0, 1), (100.0, 1)), clock=clock)
    throttle.reserve(1)

    decision = throttle.peek(1)

    assert decision.allowed is False
    assert decision.reserved is False
    assert decision.retry_after_seconds == pytest.approx(100.0)


def test_peek_is_non_consuming_and_reserve_consumes_once() -> None:
    throttle = ApexThrottle(windows=((60.0, 1),))

    first = throttle.peek(3)
    second = throttle.peek(3)
    reserved = throttle.reserve(3)
    blocked = throttle.peek(3)

    assert first.allowed and second.allowed
    assert not first.reserved and not second.reserved
    assert reserved.allowed and reserved.reserved
    assert blocked.allowed is False


def test_cost_is_checked_and_consumed_atomically_across_all_windows() -> None:
    throttle = ApexThrottle(windows=((30.0, 30), (3600.0, 50)))

    peeked = throttle.peek(3, cost=10)
    first = throttle.reserve(3, cost=10)
    second = throttle.reserve(3, cost=10)
    third = throttle.reserve(3, cost=10)
    before_denial = dict(throttle._states[3].windows)
    denied = throttle.reserve(3, cost=10)

    assert peeked.allowed is True and peeked.reserved is False
    assert peeked.cost == 10
    assert [(window.capacity, window.cost, window.count) for window in peeked.windows] == [
        (30, 10, 0),
        (50, 10, 0),
    ]
    assert first.allowed and second.allowed and third.allowed
    assert [window.count for window in third.windows] == [30, 30]
    assert denied.allowed is False and denied.cost == 10
    assert throttle._states[3].windows == before_denial


def test_same_duration_with_different_capacities_shares_the_counter() -> None:
    throttle = ApexThrottle(windows=())

    throttle.reserve(5, ((60.0, 5),))
    throttle.reserve(5, ((60.0, 5),))

    assert throttle.peek(5, ((60.0, 1),)).allowed is False
    assert throttle.peek(5, ((60.0, 3),)).allowed is True


def test_override_policy_can_only_tighten_or_add_to_default() -> None:
    throttle = ApexThrottle(windows=((60.0, 3),))

    first = throttle.reserve(
        "example.com",
        ((60.0, 99), (3600.0, 2)),
    )
    second = throttle.reserve("example.com", ())
    third = throttle.reserve("example.com", ())
    denied = throttle.reserve("example.com", ())

    assert [(window.duration_seconds, window.capacity) for window in first.windows] == [
        (60.0, 3),
        (3600.0, 2),
    ]
    assert first.allowed and second.allowed and third.allowed
    assert denied.allowed is False


def test_canonical_apex_hostname_is_shared_by_subdomains() -> None:
    assert canonical_apex_hostname("https://news.example.co.uk/a") == "example.co.uk"
    assert canonical_apex_hostname("https://api.example.co.uk/b") == "example.co.uk"


def test_database_decision_denial_has_no_window_updates() -> None:
    now = datetime(2026, 7, 29, tzinfo=UTC)
    specs = _normalize_windows(((10.0, 1), (100.0, 2)))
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
        consume=True,
    )

    assert decision.allowed is False
    assert decision.retry_after_seconds == pytest.approx(90.0)
    assert [window.count for window in decision.windows] == [0, 2]
    assert updates == []


def test_database_decision_success_upserts_every_effective_window() -> None:
    now = datetime(2026, 7, 29, tzinfo=UTC)
    specs = _normalize_windows(((10.0, 2), (100.0, 3)))

    decision, updates = _database_decision(
        "example.com",
        specs,
        {},
        now=now,
        cost=1,
        consume=True,
    )

    assert decision.allowed and decision.reserved
    assert [window.count for window in decision.windows] == [1, 1]
    assert {int(update["duration_ns"]) for update in updates} == {
        10_000_000_000,
        100_000_000_000,
    }


def test_postgres_limiter_fails_closed_when_transaction_cannot_start() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    engine.dialect.name = "postgresql"

    @sa.event.listens_for(engine, "checkout")
    def unavailable_connection(*_args) -> None:
        raise OSError("database unavailable")

    throttle = PostgresApexThrottle(
        engine=engine,
        windows=((60.0, 10),),
    )
    fence = _ExecutionFence()
    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            throttle.reserve(
                "example.com",
                cost=10,
                execution_scope=fence,
            )
        assert fence.assertions == 2
        assert fence.quarantined_by is None
        assert throttle.status()["observed_error_count"] == 1
    finally:
        engine.dispose()


def test_postgres_limiter_requires_fence_before_session_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    throttle = PostgresApexThrottle(
        engine=engine,  # type: ignore[arg-type]
        windows=((60.0, 10),),
    )
    monkeypatch.setattr(
        "webarchiver.capture.global_politeness.ProjectSession",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("Session must not be constructed without a fence")
        ),
    )

    with pytest.raises(RateLimitUnavailable, match="requires an execution fence"):
        throttle.reserve("example.com")


def _boundary_test_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[PostgresApexThrottle, sa.Engine]:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)

    @sa.event.listens_for(engine, "connect")
    def install_postgres_functions(dbapi_connection, _record) -> None:
        dbapi_connection.create_function("set_config", 3, lambda *_args: "ok")
        dbapi_connection.create_function("hashtextextended", 2, lambda *_args: 1)
        dbapi_connection.create_function(
            "pg_advisory_xact_lock",
            1,
            lambda *_args: 1,
        )
        dbapi_connection.create_function(
            "clock_timestamp",
            0,
            lambda: "2026-08-04T00:00:00+00:00",
        )

    engine.dialect.name = "postgresql"
    monkeypatch.setattr(
        "webarchiver.db.session.acquire_sqlalchemy_data_transaction_fence",
        lambda *_args, **_kwargs: None,
    )
    throttle = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    monkeypatch.setattr(throttle, "_read_windows", lambda *_args: {})
    monkeypatch.setattr(
        "webarchiver.capture.global_politeness._database_decision",
        lambda *_args, **_kwargs: (
            RateLimitDecision(
                apex_id="example.com",
                allowed=True,
                reserved=True,
                retry_after_seconds=0.0,
            ),
            [],
        ),
    )
    return throttle, engine


def test_postgres_limiter_quarantines_when_precommit_fence_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle, engine = _boundary_test_throttle(monkeypatch)
    fence = _ExecutionFence(fail_on_assertion=2)
    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            throttle.reserve("example.com", execution_scope=fence)
        assert fence.assertions == 2
        assert isinstance(fence.quarantined_by, ConnectionError)
    finally:
        engine.dispose()


def test_postgres_limiter_quarantines_unknown_commit_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle, engine = _boundary_test_throttle(monkeypatch)
    fence = _ExecutionFence()

    @sa.event.listens_for(engine, "commit")
    def lose_commit_reply(_connection) -> None:
        raise OSError("commit reply was lost")

    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            throttle.reserve("example.com", execution_scope=fence)
        assert fence.assertions >= 2
        assert isinstance(fence.quarantined_by, OSError)
    finally:
        engine.dispose()


def test_postgres_limiter_does_not_quarantine_known_commit_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle, engine = _boundary_test_throttle(monkeypatch)
    fence = _ExecutionFence()

    @sa.event.listens_for(engine, "commit")
    def reject_commit(_connection) -> None:
        raise IntegrityError("COMMIT", None, ValueError("known rejection"))

    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            throttle.reserve("example.com", execution_scope=fence)
        assert fence.assertions >= 2
        assert fence.quarantined_by is None
    finally:
        engine.dispose()


def test_postgres_limiter_borrows_parent_exclusive_data_fence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle, engine = _boundary_test_throttle(monkeypatch)
    fence = _ExecutionFence()
    monkeypatch.setattr(
        "webarchiver.db.session.acquire_sqlalchemy_data_transaction_fence",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("borrowed exclusive fence must not be reacquired")
        ),
    )
    try:
        decision = throttle.reserve(
            "example.com",
            execution_scope=fence,
            parent_data_transaction_fence=DataTransactionFence.validation(),
            deadline_monotonic=time.monotonic() + 1.0,
        )
        assert decision.allowed is True
        assert fence.assertions >= 3
        assert fence.quarantined_by is None
    finally:
        engine.dispose()


def test_postgres_limiter_rejects_expired_helper_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    throttle, engine = _boundary_test_throttle(monkeypatch)
    try:
        with pytest.raises(RateLimitUnavailable, match="deadline exceeded"):
            throttle.reserve(
                "example.com",
                execution_scope=_ExecutionFence(),
                parent_data_transaction_fence=DataTransactionFence.validation(),
                deadline_monotonic=time.monotonic() - 1.0,
            )
    finally:
        engine.dispose()


def test_disposable_sqlite_evaluation_uses_process_local_limiter(
    monkeypatch,
) -> None:
    from webarchiver.capture import politeness
    from webarchiver.db import session as db_session

    politeness.reset_apex_throttle()
    monkeypatch.setenv(politeness.SQLITE_RATE_LIMIT_EVALUATION_ENV, "1")
    monkeypatch.setattr(
        db_session,
        "engine",
        SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )

    throttle = politeness.apex_throttle()

    assert isinstance(throttle, ApexThrottle)
    assert throttle.reserve("example.com").allowed is True


def test_rate_limit_unavailable_is_a_non_durable_platform_failure() -> None:
    assert is_non_durable_platform_failure(
        RateLimitUnavailable("global admission could not be settled")
    )


def test_postgres_limiter_coordinates_concurrent_instances() -> None:
    import os

    database_url = os.getenv("WEBARCHIVER_TEST_POSTGRES_URL", "").strip()
    if not database_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL for global limiter concurrency")

    from webarchiver.db.model_site_ai import ApexRateLimitWindow

    engine = sa.create_engine(database_url, future=True)
    ApexRateLimitWindow.__table__.create(bind=engine, checkfirst=True)
    hostname = f"rate-limit-{uuid.uuid4().hex}.example"
    first = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    second = PostgresApexThrottle(engine=engine, windows=((60.0, 10),))
    barrier = threading.Barrier(21)
    outcomes: list[bool] = []
    errors: list[BaseException] = []
    result_lock = threading.Lock()

    def run(index: int) -> None:
        try:
            barrier.wait(timeout=10.0)
            decision = (first if index % 2 else second).reserve(
                hostname,
                execution_scope=_ExecutionFence(),
            )
            with result_lock:
                outcomes.append(decision.allowed)
        except BaseException as exc:
            with result_lock:
                errors.append(exc)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(20)]
    try:
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10.0)
        for thread in threads:
            thread.join(timeout=10.0)

        assert errors == []
        assert len(outcomes) == 20
        assert sum(outcomes) == 10
    finally:
        with engine.begin() as connection:
            connection.execute(
                sa.delete(ApexRateLimitWindow).where(
                    ApexRateLimitWindow.apex_hostname == hostname
                )
            )
        engine.dispose()


def test_denied_access_touches_lru_before_next_eviction() -> None:
    throttle = ApexThrottle(windows=((60.0, 1),), max_entries=2)
    throttle.reserve(1)
    throttle.reserve(2)

    assert throttle.reserve(1).allowed is False  # apex 1 becomes most recent
    throttle.reserve(3)

    assert list(throttle._states) == [1, 3]
    assert throttle.reserve(2).allowed is True  # evicted state starts fresh
    assert throttle.status()["eviction_count"] == 2


def test_reserve_is_atomic_across_threads() -> None:
    throttle = ApexThrottle(windows=((60.0, 25),))
    barrier = threading.Barrier(101)
    decisions: list[bool] = []
    decisions_lock = threading.Lock()

    def run() -> None:
        barrier.wait(timeout=5.0)
        allowed = throttle.reserve(11).allowed
        with decisions_lock:
            decisions.append(allowed)

    threads = [threading.Thread(target=run) for _ in range(100)]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=5.0)
    for thread in threads:
        thread.join(timeout=5.0)

    assert len(decisions) == 100
    assert sum(decisions) == 25


def test_positive_cost_is_atomic_across_threads() -> None:
    throttle = ApexThrottle(windows=((60.0, 25),))
    barrier = threading.Barrier(11)
    decisions: list[bool] = []
    decisions_lock = threading.Lock()

    def run() -> None:
        barrier.wait(timeout=5.0)
        allowed = throttle.reserve(11, cost=5).allowed
        with decisions_lock:
            decisions.append(allowed)

    threads = [threading.Thread(target=run) for _ in range(10)]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=5.0)
    for thread in threads:
        thread.join(timeout=5.0)

    assert len(decisions) == 10
    assert sum(decisions) == 5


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


def test_rate_limit_policy_and_per_apex_duration_state_are_bounded() -> None:
    with pytest.raises(ValueError, match="at most 2 windows"):
        ApexThrottle(
            windows=((1.0, 1), (2.0, 1), (3.0, 1)),
            max_windows_per_policy=2,
        )

    throttle = ApexThrottle(
        windows=(),
        max_windows_per_policy=2,
        max_durations_per_apex=2,
    )
    assert throttle.reserve(7, ((1.0, 10),)).allowed
    assert throttle.reserve(7, ((2.0, 10),)).allowed
    with pytest.raises(ValueError, match="duration state"):
        throttle.reserve(7, ((3.0, 10),))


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
        ApexThrottle(windows=windows)


@pytest.mark.parametrize("cost", [0, -1, True, 1.5, "10"])
def test_invalid_cost_is_rejected(cost) -> None:
    throttle = ApexThrottle(windows=((30.0, 30),))
    with pytest.raises((TypeError, ValueError)):
        throttle.peek(1, cost=cost)
    with pytest.raises((TypeError, ValueError)):
        throttle.reserve(1, cost=cost)


def test_cost_larger_than_a_window_capacity_is_a_configuration_error() -> None:
    throttle = ApexThrottle(windows=((30.0, 5), (3600.0, 20)))

    with pytest.raises(ValueError, match=r"request cost 10 exceeds.*30s capacity 5"):
        throttle.peek(1, cost=10)
    with pytest.raises(ValueError, match=r"request cost 10 exceeds.*30s capacity 5"):
        throttle.reserve(1, cost=10)

    assert throttle.status()["tracked_apex_count"] == 0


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
    from webarchiver.settings import Settings

    monkeypatch.setenv(
        "WEBARCHIVER_CRAWL_APEX_RATE_LIMIT_WINDOWS",
        "[[10, 2], [60, 5]]",
    )

    settings = Settings()

    assert settings.crawl_apex_rate_limit_windows == ((10.0, 2), (60.0, 5))


def test_default_rate_limit_policy_uses_cost_capacities() -> None:
    from webarchiver.capture.politeness import DEFAULT_RATE_LIMIT_WINDOWS
    from webarchiver.settings import Settings

    expected = ((30.0, 30), (3600.0, 500), (86400.0, 1500))
    assert DEFAULT_RATE_LIMIT_WINDOWS == expected
    assert Settings().crawl_apex_rate_limit_windows == expected


def test_frontier_pool_uses_settings_backed_singleton_without_legacy_intervals(
    monkeypatch,
    capsys,
) -> None:
    from webarchiver.ai import online_model
    from webarchiver.application import crawl_pool as crawl_pool_module
    from webarchiver.cli import workflow_commands

    observed: dict[str, object] = {}

    class FakePool:
        def __init__(self, runner, **kwargs) -> None:
            observed["runner"] = runner
            observed["kwargs"] = kwargs

        def crawl(self, **kwargs):
            observed["crawl"] = kwargs
            return {"profile": "test"}

    runner = object()
    monkeypatch.setattr(crawl_pool_module, "CrawlPool", FakePool)
    monkeypatch.setattr(online_model, "save_model", lambda: None)
    monkeypatch.setattr(
        workflow_commands,
        "get_settings",
        lambda: SimpleNamespace(plan_workers=3),
    )
    plan_runner = object()
    session_factory = object()

    workflow_commands._run_frontier_pool(
        SimpleNamespace(max_iterations=7),
        runtime=SimpleNamespace(
            archive_service=SimpleNamespace(frontier_runner=runner),
            plan_runner=plan_runner,
        ),
        session_factory=session_factory,
        workers=4,
    )

    kwargs = observed["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["workers"] == 4
    assert kwargs["plan_workers"] == 3
    assert kwargs["plan_runner"] is plan_runner
    assert kwargs["session_factory"] is session_factory
    assert "min_interval_seconds" not in kwargs
    assert "jitter_seconds" not in kwargs
    assert observed["crawl"] == {"max_iterations": 7}
    assert '"profile": "test"' in capsys.readouterr().out
