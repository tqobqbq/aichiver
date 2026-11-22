from __future__ import annotations

import threading
import time
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa
import tldextract
from sqlalchemy.orm import Session

from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.capture.politeness.postgres import PostgresApexThrottle, RateLimitUnavailable
from aichiver.db.apex_identity import ensure_apex_ids
from aichiver.db.models import ApexDomain, ApexRateLimitPolicy, ApexRateLimitWindow, GetUrl


def _used(engine: sa.Engine, hostname: str) -> dict[int, int]:
    with engine.connect() as connection:
        return dict(connection.execute(
            sa.select(ApexRateLimitWindow.duration_seconds, ApexRateLimitWindow.used_cost)
            .join(ApexDomain, ApexDomain.id == ApexRateLimitWindow.apex_domain_id)
            .where(ApexDomain.apex_hostname == hostname)
        ).all())


def test_admission_charges_every_window_and_denial_writes_nothing(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 20), (3600, 30)))

    assert throttle.reserve("example.com", cost=10) is None
    assert throttle.reserve("example.com", cost=10) is None
    retry_after = throttle.reserve("example.com", cost=10)

    assert retry_after is not None and 50 < retry_after <= 61  # window ends are whole seconds
    assert _used(postgres_database_engine, "example.com") == {60: 20, 3600: 20}
    assert throttle.reserve("other.example", cost=10) is None


@pytest.mark.parametrize("event", ["checkout", "commit"])
def test_unsettled_reservations_fail_closed(postgres_database_engine: sa.Engine, event: str) -> None:
    def fail(*_args: object) -> None:
        raise OSError("database unavailable")

    sa.event.listen(postgres_database_engine, event, fail)
    try:
        with pytest.raises(RateLimitUnavailable, match="could not be settled"):
            PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),)).reserve("example.com", cost=1)
    finally:
        sa.event.remove(postgres_database_engine, event, fail)
    assert _used(postgres_database_engine, "example.com") == {}


def test_expired_deadline_reserves_nothing(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),))

    with pytest.raises(RateLimitUnavailable, match="deadline exceeded"):
        throttle.reserve("example.com", cost=1, deadline_monotonic=time.monotonic() - 1.0)
    assert _used(postgres_database_engine, "example.com") == {}


def test_concurrent_instances_share_one_window(postgres_database_engine: sa.Engine) -> None:
    hostname = f"rate-limit-{uuid.uuid4().hex}.example"
    throttles = [PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 10),)) for _ in range(2)]
    barrier = threading.Barrier(20)
    outcomes: list[float | None] = []
    lock = threading.Lock()

    def run(index: int) -> None:
        barrier.wait(timeout=10.0)
        outcome = throttles[index % 2].reserve(hostname, cost=1)
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=run, args=(index,)) for index in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)

    assert len(outcomes) == 20
    assert outcomes.count(None) == 10
    assert _used(postgres_database_engine, hostname) == {60: 10}


@pytest.fixture
def offline_psl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "aichiver.url_identity._PSL_EXTRACTOR",
        tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None),
    )


@pytest.mark.usefixtures("offline_psl")
def test_rate_limit_view_matches_reserved_and_expired_windows(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 20), (3600, 30)))
    with Session(postgres_database_engine) as db:
        limits = DirectRateLimits(db, throttle.windows)
        empty = limits.get("news.example.com")
        assert empty == {
            "apex_hostname": "example.com", "source": "default",
            "windows": [
                {"duration_seconds": duration, "capacity": capacity, "used_cost": 0,
                 "remaining_cost": capacity, "resets_in_seconds": 0.0}
                for duration, capacity in throttle.windows
            ],
            "request_costs": {"document_or_extensionless": 10, "known_asset_extension": 1},
        }

        assert throttle.reserve("example.com", cost=10) is None
        charged = limits.get("example.com")
        for window in charged["windows"]:
            assert window["used_cost"] == 10
            assert window["remaining_cost"] == window["capacity"] - 10
            assert 0 < window["resets_in_seconds"] <= window["duration_seconds"] + 1

        expired_at = db.scalar(sa.select(sa.func.clock_timestamp())) - timedelta(seconds=2)
        db.execute(sa.update(ApexRateLimitWindow).where(
            ApexRateLimitWindow.apex_domain_id == sa.select(ApexDomain.id).where(
                ApexDomain.apex_hostname == "example.com").scalar_subquery(),
        ).values(window_ends_at=expired_at))
        db.commit()
        assert limits.get("example.com") == empty
        assert _used(postgres_database_engine, "example.com") == {60: 10, 3600: 10}

        assert throttle.reserve("example.com", cost=20) is None
        renewed = limits.get("example.com")
        for window in renewed["windows"]:
            assert window["used_cost"] == 20
            assert window["remaining_cost"] == window["capacity"] - 20
            assert 0 < window["resets_in_seconds"] <= window["duration_seconds"] + 1
        assert _used(postgres_database_engine, "example.com") == {60: 20, 3600: 20}


@pytest.mark.usefixtures("offline_psl")
def test_rate_limit_override_view_and_admission_share_the_callers_policy(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(engine=postgres_database_engine, windows=((60, 30),))
    assert throttle.reserve("example.com", cost=20) is None

    with Session(postgres_database_engine) as db:
        limits = DirectRateLimits(db, throttle.windows)
        override = limits.set("news.example.com", [(60, 10)])
        assert override["apex_hostname"] == "example.com"
        assert override["source"] == "override"
        assert override["windows"][0]["capacity"] == 10
        assert override["windows"][0]["used_cost"] == 20
        assert override["windows"][0]["remaining_cost"] == 0
        assert limits.get("example.com")["source"] == "override"
        db.commit()

        assert throttle.reserve("example.com", cost=1) is not None
        assert _used(postgres_database_engine, "example.com") == {60: 20}
        restored = limits.set("example.com", None)
        assert restored["source"] == "default"
        assert restored["windows"][0]["capacity"] == 30
        assert restored["windows"][0]["used_cost"] == 20
        assert restored["windows"][0]["remaining_cost"] == 10
        db.rollback()
        assert limits.get("example.com")["source"] == "override"

        limits.set("example.com", None)
        db.commit()
        assert throttle.reserve("example.com", cost=10) is None
        assert throttle.reserve("example.com", cost=1) is not None
        assert _used(postgres_database_engine, "example.com") == {60: 30}


def test_new_apex_identity_outlives_policy_rollback_without_blocking_quota(postgres_database_engine: sa.Engine) -> None:
    throttle = PostgresApexThrottle(
        engine=postgres_database_engine, windows=((60, 30),), lock_timeout_seconds=0.2,
    )
    with Session(postgres_database_engine) as validation:
        limits = DirectRateLimits(validation, throttle.windows)
        limits.set("new.example.com", [(60, 10)])
        apex_id = ensure_apex_ids(validation, ["example.com"])["example.com"]
        # Quotas see the committed default while prepare's policy is uncommitted.
        # This must not wait for the outer validation transaction to finish.
        assert throttle.reserve("example.com", cost=20) is None
        validation.rollback()
    with Session(postgres_database_engine) as db:
        assert db.get(ApexDomain, apex_id).apex_hostname == "example.com"
        assert db.get(ApexRateLimitPolicy, apex_id) is None
        assert db.scalar(sa.select(sa.func.count()).select_from(GetUrl)) == 0
        assert db.scalar(sa.select(ApexRateLimitWindow.used_cost)) == 20
