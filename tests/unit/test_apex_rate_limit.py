from __future__ import annotations

import pickle
import threading
from types import SimpleNamespace

import pytest

from webarchiver.capture.politeness import (
    ApexThrottle,
    RateLimitDeferred,
)
from webarchiver.capture.request_cost import (
    classify_request_kind,
    request_cost_for_url,
)
from webarchiver.script_runtime.contracts import RateLimitDecision


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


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
    monkeypatch.setattr(workflow_commands, "_active_plan_runner", lambda args: "plan-runner")

    workflow_commands._run_frontier_pool(
        SimpleNamespace(max_iterations=7),
        archive_service=SimpleNamespace(frontier_runner=runner),
        workers=4,
    )

    kwargs = observed["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["workers"] == 4
    assert kwargs["plan_workers"] == 3
    assert "min_interval_seconds" not in kwargs
    assert "jitter_seconds" not in kwargs
    assert observed["crawl"] == {"max_iterations": 7}
    assert '"profile": "test"' in capsys.readouterr().out
