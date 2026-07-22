"""FrontierRunner: sweep-driven selection, outcome recording, fast lane."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl
from webarchiver.db.session import Base
from webarchiver.script_runtime.contracts import RateLimitDecision


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    FAST_LANE.clear()
    PENDING_TRAINING_FEATURES.clear()
    yield session
    FAST_LANE.clear()
    PENDING_TRAINING_FEATURES.clear()
    session.close()
    engine.dispose()


def _seed(db, count: int = 1) -> list[GetUrl]:
    apex = ApexDomain(apex_hostname="example.com", route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(full_domain)
    db.flush()
    rows = [
        GetUrl(
            full_domain_id=full_domain.id,
            scheme_code=1,
            path=f"/p{index}",
            original_url=f"https://example.com/p{index}",
            topic_score=50,
        )
        for index in range(count)
    ]
    db.add_all(rows)
    db.commit()
    return rows


def _capture_result(db, url_row: GetUrl, *, result: dict | None = None) -> ScriptExecutionResult:
    capture = GetCapture(url_id=url_row.id, script_id=0, artifact_id=0, http_status=200)
    db.add(capture)
    db.flush()
    return ScriptExecutionResult(
        script_path="scripts/route/0/0.py",
        script_id=0,
        capture_id=capture.id,
        capture_kind="get",
        result=result if result is not None else {"status": "ok"},
    )


def _runner(execute) -> FrontierRunner:
    return FrontierRunner(
        script_execution=SimpleNamespace(execute_url=execute),
        flush_every=1,
        min_round_interval_seconds=0.0,  # tests cross round boundaries at will
    )


def test_run_next_captures_and_stamps_success(db) -> None:
    (row,) = _seed(db)
    runner = _runner(lambda session, *, url, url_id: _capture_result(db, row))

    payload = runner.run_next(db)

    assert payload["status"] == "captured"
    assert payload["url"] == row.original_url
    assert payload["url_id"] == row.id
    db.refresh(row)
    assert row.last_success_at is not None
    assert row.last_capture_id is not None
    assert row.last_error_kind is None


def test_run_next_can_disable_discovery_for_one_capture(db) -> None:
    (row,) = _seed(db)
    observed: list[bool] = []

    def execute(session, *, url, url_id, discover):
        observed.append(discover)
        return _capture_result(db, row)

    payload = _runner(execute).run_next(db, discover=False)

    assert payload["status"] == "captured"
    assert observed == [False]


def test_run_next_skips_caller_excluded_urls(db) -> None:
    rows = _seed(db, 3)
    by_id = {int(row.id): row for row in rows}
    runner = _runner(
        lambda session, *, url, url_id: _capture_result(db, by_id[int(url_id)])
    )

    payload = runner.run_next(db, exclude_url_ids={int(rows[0].id)})

    assert payload is not None
    assert payload["url_id"] == rows[1].id


def test_content_signature_is_reserved_but_not_populated(db) -> None:
    (row,) = _seed(db)
    readable_hash = "a" * 64
    runner = _runner(
        lambda session, *, url, url_id: _capture_result(
            db,
            row,
            result={"status": "ok", "readable_text_sha256": readable_hash},
        )
    )

    runner.run_next(db)

    db.refresh(row)
    assert row.content_signature is None


def test_run_next_returns_none_at_round_boundary_when_frontier_is_empty(db) -> None:
    runner = _runner(lambda *a, **k: (_ for _ in ()).throw(AssertionError("nothing to run")))
    assert runner.run_next(db) is None


def test_run_next_records_failure_and_retries_next_round(db) -> None:
    (row,) = _seed(db)

    def boom(session, *, url, url_id):
        raise ValueError("fetch exploded")

    runner = _runner(boom)
    payload = runner.run_next(db)

    assert payload["status"] == "failed"
    assert payload["url_id"] == row.id
    db.refresh(row)
    assert row.last_error_kind is not None
    assert row.consecutive_failures == 1
    assert row.last_attempted_at is not None  # failure completes the round

    assert runner.run_next(db) is None  # round boundary
    retried = runner.run_next(db)  # new round re-attempts the failure
    assert retried is not None and retried["url_id"] == row.id


def test_trial_execution_error_rolls_back_and_records_failure(db) -> None:
    (row,) = _seed(db)

    def boom(session, *, url, url_id):
        raise TrialExecutionError(
            package_id=3,
            trial_run_id=9,
            url=url,
            error_kind="trial_capture_failed",
        )

    payload = _runner(boom).run_next(db)

    assert payload["status"] == "trial_failed"
    assert payload["package_id"] == 3
    db.refresh(row)
    assert row.last_error_kind == "trial_capture_failed"


def test_authoritative_rate_limit_race_releases_without_url_failure(db) -> None:
    (row,) = _seed(db)
    decision = RateLimitDecision(
        apex_id=1,
        allowed=False,
        reserved=False,
        retry_after_seconds=4.5,
    )

    def deferred(session, *, url, url_id):
        raise RateLimitDeferred(decision, 1)

    runner = _runner(deferred)
    payload = runner.run_next(db)

    assert payload["status"] == "rate_limited"
    assert payload["retry_after_seconds"] == pytest.approx(4.5)
    assert payload["rate_limit_cost"] == 1
    assert payload["sent_count"] == 1
    db.refresh(row)
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0
    assert runner.sweep.status()["selected_count"] == 0


def test_rate_limited_feedback_keeps_its_attempt_until_one_success(
    db,
    monkeypatch,
) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(
        row.id,
        x=(17, 19),
        served_expected_reward=0.6,
        served_confidence=0.4,
    )
    assert pending is not None
    assert FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)
    decision = RateLimitDecision(
        apex_id=1,
        allowed=False,
        reserved=False,
        retry_after_seconds=1.0,
    )
    attempts = 0
    updates: list[tuple[tuple[int, ...], float]] = []

    def execute(session, *, url, url_id):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RateLimitDeferred(decision, 1)
        return _capture_result(
            db,
            row,
            result={"page_topic_score": 90, "content_type": "text/html"},
        )

    monkeypatch.setattr(
        "webarchiver.application.frontier.update_expected_reward",
        lambda x, reward, **_kwargs: updates.append((x, reward)),
    )
    runner = _runner(execute)

    assert runner.run_next(db)["status"] == "rate_limited"
    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) == pending.attempt_id
    assert runner.run_next(db)["status"] == "captured"

    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) is None
    assert updates == [((17, 19), 1.0)]


def test_trial_blocked_result_stamps_nothing_durable(db) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(5,))
    assert pending is not None
    FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)
    result = TrialBlockedResult(package_id=1, trial_run_id=2, url="https://example.com/p0")
    payload = _runner(lambda session, *, url, url_id: result).run_next(db)

    assert payload["status"] == "blocked_trial_quota"
    db.refresh(row)
    # blocked-by-quota is not a URL outcome: no success, no failure counter
    assert row.last_success_at is None
    assert row.consecutive_failures == 0
    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) is None


def test_trial_captured_result_counts_as_success(db) -> None:
    (row,) = _seed(db)
    result = TrialCapturedResult(package_id=1, trial_run_id=2, status="captured_trial")
    payload = _runner(lambda session, *, url, url_id: result).run_next(db)

    assert payload["status"] == "captured_trial"
    db.refresh(row)
    assert row.last_success_at is not None


def test_challenge_blocked_capture_is_recorded_as_failure(db) -> None:
    (row,) = _seed(db)
    # The nested shape is the real producer contract (baseline_script_base
    # copies orchestrator metadata to result["escalation"]).
    runner = _runner(
        lambda session, *, url, url_id: _capture_result(
            db, row, result={"escalation": {"outcome": "challenge", "tier": "requests"}}
        )
    )

    payload = runner.run_next(db)

    assert payload["status"] == "blocked"
    assert payload["error_kind"] == "challenge_blocked"
    db.refresh(row)
    assert row.last_error_kind == "challenge_blocked"
    assert row.last_success_at is None


def test_fast_lane_id_is_selected_before_the_sweep(db) -> None:
    rows = _seed(db, 3)
    FAST_LANE.push(rows[2].id)
    executed: list[int] = []

    def execute(session, *, url, url_id):
        executed.append(url_id)
        return _capture_result(db, next(r for r in rows if r.id == url_id))

    runner = _runner(execute)
    runner.run_next(db)

    assert executed == [rows[2].id]


def test_ordinary_sweep_never_claims_a_pending_fast_feedback_token(db) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(3,))
    assert pending is not None

    selected = _runner(lambda *_args, **_kwargs: None).select_next(db)

    assert selected is not None
    assert selected.feedback_attempt_id is None
    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) == pending.attempt_id


def test_fast_lane_skips_suppressed_deleted_and_paused_rows(db) -> None:
    rows = _seed(db, 2)
    rows[0].suppression_reason = "operator-suppressed"
    db.commit()
    pending = PENDING_TRAINING_FEATURES.put(rows[0].id, x=(7,))
    assert pending is not None
    FAST_LANE.push(rows[0].id, prepare=lambda: pending.attempt_id)
    executed: list[int] = []

    def execute(session, *, url, url_id):
        executed.append(url_id)
        return _capture_result(db, next(r for r in rows if r.id == url_id))

    _runner(execute).run_next(db)

    assert executed == [rows[1].id]  # suppressed fast-lane id fell through to the sweep
    assert PENDING_TRAINING_FEATURES.attempt_id(rows[0].id) is None


def test_fast_lane_notification_is_requeued_when_row_is_temporarily_invisible(
    db,
    monkeypatch,
) -> None:
    (row,) = _seed(db, 1)
    # Keep the ordinary sweep from selecting the row during the simulated
    # pre-commit visibility gap. The second poll clears this stand-in gate.
    row.suppression_reason = "simulate-uncommitted"
    db.commit()
    FAST_LANE.push(row.id)

    runner = _runner(lambda session, *, url, url_id: _capture_result(db, row))
    original = runner._fast_lane_item
    observations = 0

    def temporarily_missing(session, url_id):
        nonlocal observations
        observations += 1
        if observations == 1:
            return None, True
        return original(session, url_id)

    monkeypatch.setattr(runner, "_fast_lane_item", temporarily_missing)
    first = runner.poll_next(db)
    assert first.kind != "item"
    assert FAST_LANE.size() == 1

    row.suppression_reason = None
    db.commit()
    retried = runner.poll_next(db)
    assert retried.kind == "item"
    assert retried.item is not None and retried.item.url_id == row.id


def test_fast_lane_missing_row_ghost_expires_after_bounded_retry(
    db,
    monkeypatch,
) -> None:
    _seed(db, 1)
    ghost_id = 999_999
    pending = PENDING_TRAINING_FEATURES.put(ghost_id, x=(9,))
    assert pending is not None
    FAST_LANE.push(ghost_id, prepare=lambda: pending.attempt_id)
    runner = _runner(lambda session, *, url, url_id: None)
    clock = {"now": 1000.0}
    monkeypatch.setattr("webarchiver.application.frontier.time.monotonic", lambda: clock["now"])
    monkeypatch.setattr(
        "webarchiver.application.frontier._FAST_LANE_MISSING_TTL_SECONDS",
        1.0,
    )

    runner.poll_next(db)
    assert FAST_LANE.size() == 1

    clock["now"] += 1.1
    runner.poll_next(db)
    assert FAST_LANE.size() == 0
    assert PENDING_TRAINING_FEATURES.attempt_id(ghost_id) is None


def test_fast_lane_requeue_failure_discards_its_pending_snapshot(
    db,
    monkeypatch,
) -> None:
    _seed(db)
    ghost_id = 999_998
    pending = PENDING_TRAINING_FEATURES.put(ghost_id, x=(10,))
    assert pending is not None
    FAST_LANE.push(ghost_id, prepare=lambda: pending.attempt_id)
    runner = _runner(lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runner, "_fast_lane_item", lambda *_args: (None, True))
    monkeypatch.setattr(FAST_LANE, "requeue", lambda _ticket: False)

    runner.poll_next(db)

    assert PENDING_TRAINING_FEATURES.attempt_id(ghost_id) is None


def test_excluded_fast_lane_ticket_discards_its_pending_snapshot(db) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(11,))
    assert pending is not None
    assert FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)

    poll = _runner(lambda *_args, **_kwargs: None).poll_next(
        db,
        exclude_url_ids={row.id},
    )

    assert poll.kind == "queue_cycle"
    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) is None


def test_runtime_queue_status_and_clear(db) -> None:
    _seed(db)
    runner = FrontierRunner(script_execution=SimpleNamespace(execute_url=None))
    status = runner.runtime_frontier_queue_status()
    assert status["profile"] == "sweep-frontier-status-v1"

    pending = PENDING_TRAINING_FEATURES.put(123, x=(13,))
    assert pending is not None
    FAST_LANE.push(123, prepare=lambda: pending.attempt_id)
    runner.clear_runtime_frontier_queue()
    assert FAST_LANE.pop() is None
    assert PENDING_TRAINING_FEATURES.size() == 0


def test_replay_urlkey_index_row_survives_a_session_close_without_commit(db) -> None:
    """Crawl sessions close without committing; the index upsert must ride
    its own commit or the row is rolled back and replay lookup goes blind."""
    from datetime import UTC, datetime

    from webarchiver.db.models import ReplayUrlkeyCaptureIndex

    (row,) = _seed(db)

    def execute(session, *, url, url_id):
        capture = GetCapture(
            url_id=url_id,
            script_id=0,
            artifact_id=0,
            http_status=200,
            final_url=row.original_url,
            finished_at=datetime.now(UTC),
        )
        db.add(capture)
        db.flush()
        return ScriptExecutionResult(
            script_path="scripts/route/0/0.py",
            script_id=0,
            capture_id=capture.id,
            capture_kind="get",
            result={"status": "ok"},
        )

    _runner(execute).run_next(db)
    db.rollback()  # simulate the caller closing the session without commit

    assert db.query(ReplayUrlkeyCaptureIndex).count() == 1
