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
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl
from webarchiver.db.session import Base


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True, expire_on_commit=False)()
    FAST_LANE.clear()
    yield session
    FAST_LANE.clear()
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


def test_content_signature_comes_from_the_script_result(db) -> None:
    """content_hash lives at the script result's top level, below the payload wrapper."""
    (row,) = _seed(db)
    runner = _runner(
        lambda session, *, url, url_id: _capture_result(
            db, row, result={"status": "ok", "content_hash": "hash-of-body"}
        )
    )

    runner.run_next(db)

    db.refresh(row)
    assert row.content_signature == "hash-of-body"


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


def test_trial_blocked_result_stamps_nothing_durable(db) -> None:
    (row,) = _seed(db)
    result = TrialBlockedResult(package_id=1, trial_run_id=2, url="https://example.com/p0")
    payload = _runner(lambda session, *, url, url_id: result).run_next(db)

    assert payload["status"] == "blocked_trial_quota"
    db.refresh(row)
    # blocked-by-quota is not a URL outcome: no success, no failure counter
    assert row.last_success_at is None
    assert row.consecutive_failures == 0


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


def test_fast_lane_skips_suppressed_deleted_and_paused_rows(db) -> None:
    rows = _seed(db, 2)
    rows[0].suppression_reason = "operator-suppressed"
    db.commit()
    FAST_LANE.push(rows[0].id)
    executed: list[int] = []

    def execute(session, *, url, url_id):
        executed.append(url_id)
        return _capture_result(db, next(r for r in rows if r.id == url_id))

    _runner(execute).run_next(db)

    assert executed == [rows[1].id]  # suppressed fast-lane id fell through to the sweep


def test_runtime_queue_status_and_clear(db) -> None:
    _seed(db)
    runner = FrontierRunner(script_execution=SimpleNamespace(execute_url=None))
    status = runner.runtime_frontier_queue_status()
    assert status["profile"] == "sweep-frontier-status-v1"

    FAST_LANE.push(123)
    runner.clear_runtime_frontier_queue()
    assert FAST_LANE.pop() is None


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
