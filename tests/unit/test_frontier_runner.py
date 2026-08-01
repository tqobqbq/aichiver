"""FrontierRunner: sweep-driven selection, outcome recording, fast lane."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.application.sweep_frontier import SweepOutcome
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    SchemeCode,
    SweepState,
)
from webarchiver.db.session import Base, SavepointSettlementError, ScriptSessionCommitError
from webarchiver.capture.persistence import (
    CaptureIdentityMismatchError,
    CapturePersistenceError,
    capture_is_persisted,
    capture_persistence_identity as persist_capture_identity,
)
from webarchiver.script_runtime.binding import (
    RecordPersistenceIdentity,
    ScriptRecordPersistenceError,
    capture_settlement_receipt,
    verify_record_persistence_identities,
)
from webarchiver.script_runtime.contracts import CaptureDeferred, RateLimitDecision
from webarchiver.site_ai.errors import (
    SiteAiArtifactIntegrityError,
    SiteAiPlatformPersistenceError,
)
from webarchiver.site_ai.governance_locks import SiteAiGovernanceConflict
from webarchiver.site_ai.records import RecordViewPersistenceError
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage.shared import ArtifactReuseIntegrityError
from webarchiver.worker.contracts import WorkerExecutionOutcomeUnknown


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


@pytest.fixture(autouse=True)
def _accept_fixture_artifact_bytes(monkeypatch):
    """The frontier fixtures model pack metadata without writing packfiles."""

    storage = SimpleNamespace(matches_content_identity=lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: storage,
    )


def _seed(db, count: int = 1) -> list[GetUrl]:
    if db.get(SchemeCode, 1) is None:
        db.add(SchemeCode(id=1, name="https"))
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


def _capture_result(
    db,
    url_row: GetUrl,
    *,
    result: dict | None = None,
    saved_record_count: int | None = None,
    http_status: int = 200,
    status: CaptureStatus | None = None,
) -> ScriptExecutionResult:
    ordinal = db.query(Artifact).count() + 1
    artifact_file = ArtifactFile(written_bytes=1)
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=1,
        content_hash=f"{url_row.id:016x}{ordinal:016x}",
    )
    db.add(artifact)
    content_type = (
        db.query(ContentTypeCode)
        .filter(ContentTypeCode.name == "text/html")
        .one_or_none()
    )
    if content_type is None:
        content_type = ContentTypeCode(name="text/html")
        db.add(content_type)
    db.flush()
    escalation = (result or {}).get("escalation")
    escalation_outcome = (
        escalation.get("outcome") if isinstance(escalation, dict) else None
    )
    effective_status = status or (
        CaptureStatus.CHALLENGED
        if escalation_outcome in {"challenge", "blocked"}
        else CaptureStatus.COMPLETED
    )
    captured_at = datetime.now(UTC)
    capture = GetCapture(
        url_id=url_row.id,
        script_id=0,
        artifact_id=artifact.id,
        content_type_code=content_type.id,
        status=effective_status,
        http_status=http_status,
        final_url=url_row.original_url,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    persist_capture_identity(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    receipt = capture_settlement_receipt(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    url_row.last_attempted_at = captured_at
    url_row.last_http_status = http_status
    if effective_status == CaptureStatus.COMPLETED and 200 <= http_status < 300:
        url_row.last_success_at = captured_at
        url_row.last_capture_id = capture.id
        url_row.last_error_kind = None
        url_row.consecutive_failures = 0
    else:
        url_row.last_error_kind = (
            "challenge_blocked"
            if effective_status in {CaptureStatus.CHALLENGED, CaptureStatus.BLOCKED}
            else f"http_{http_status}"
        )
        url_row.consecutive_failures = int(url_row.consecutive_failures or 0) + 1
    # ScriptExecutionService settles the complete capture graph before
    # returning to Frontier; this fake executor must preserve that boundary.
    db.commit()
    return ScriptExecutionResult(
        script_path="scripts/route/0/0.py",
        script_id=0,
        capture_id=capture.id,
        capture_kind="get",
        result=result if result is not None else {"status": "ok"},
        saved_record_count=saved_record_count,
        settlement_receipt=receipt,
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


@pytest.mark.parametrize("entrypoint", ("run_next", "run_selected"))
def test_frontier_rolls_back_and_requeues_interrupted_execution(
    db,
    entrypoint: str,
) -> None:
    (row,) = _seed(db)
    original_path = row.path

    def interrupt(session, **_kwargs):
        row.path = "/uncommitted"
        session.flush()
        raise KeyboardInterrupt("capture interrupted")

    runner = _runner(interrupt)
    with pytest.raises(KeyboardInterrupt, match="capture interrupted"):
        if entrypoint == "run_next":
            runner.run_next(db)
        else:
            selected = runner.select_next(db)
            assert selected is not None
            runner.run_selected(db, selected)

    db.expire_all()
    assert db.get(GetUrl, row.id).path == original_path
    assert db.get(SweepState, 1).cursor == 0
    status = runner.sweep.status()
    assert status["queue_size"] == 1
    assert status["selected_count"] == 0


def test_frontier_returns_only_bounded_capture_evidence(db) -> None:
    (row,) = _seed(db)
    result = _capture_result(
        db,
        row,
        result={
            "page_topic_score": 73,
            "is_html_capture": True,
            "html": "<html>must not reach frontier</html>",
            "raw_bytes": b"must not reach frontier",
            "dom": object(),
            "saved_records": [{"body": "must not reach frontier"}],
            "saved_information_summary": {"saved_record_count": 999},
            "discovered_urls": ["https://example.com/child"],
        },
    )

    payload = _runner(lambda *_args, **_kwargs: result).run_next(db)

    assert "result" not in payload
    assert payload["page_topic_score"] == 73
    assert payload["is_html_capture"] is True
    assert payload["discovered_count"] == 1
    assert "saved_record_count" not in payload["saved_information_summary"]
    serialized = repr(payload)
    assert "must not reach frontier" not in serialized


def test_frontier_propagates_only_typed_saved_record_count(db) -> None:
    (row,) = _seed(db)
    result = _capture_result(
        db,
        row,
        result={
            "saved_information_summary": {"saved_record_count": 999},
        },
        saved_record_count=4,
    )

    payload = _runner(lambda *_args, **_kwargs: result).run_next(db)

    assert payload["saved_information_summary"] == {"saved_record_count": 4}


def test_frontier_has_no_outer_capture_persistence_write(db) -> None:
    (row,) = _seed(db)
    result = _capture_result(db, row)

    payload = _runner(lambda *_args, **_kwargs: result).run_next(db)

    assert payload["status"] == "captured"
    import webarchiver.application.frontier as frontier_module

    assert not hasattr(frontier_module, "capture_persistence_identity")


def test_platform_store_capture_verification_error_is_non_durable(db) -> None:
    (row,) = _seed(db)
    runner = _runner(
        MagicMock(
            side_effect=CapturePersistenceError(
                "platform store capture graph is incomplete"
            )
        )
    )

    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "capture_persistence_failed"
    assert payload["error_kind"] == "capture_persistence_failed"
    assert row.last_success_at is None
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert state is not None and state.cursor == 0
    assert runner.sweep.status()["queue_size"] == 1


def test_missing_record_row_proof_keeps_cursor_pending(db) -> None:
    (row,) = _seed(db)
    missing = RecordPersistenceIdentity(
        row_id=9_999_999,
        content_hash="0" * 32,
    )

    def execute(session, **_kwargs):
        verify_record_persistence_identities(session, (missing,))
        raise AssertionError("a missing record row cannot pass its proof")

    runner = _runner(execute)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert "missing an active database row" in payload["reason"]
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


def test_site_ai_worker_boundary_rejection_keeps_cursor_pending(db) -> None:
    from webarchiver.site_ai.execution import SiteAiExecutionService
    from webarchiver.site_ai.records import PRODUCTION_STAGE

    (row,) = _seed(db)
    package = SimpleNamespace(id=7)
    site_ai = SiteAiExecutionService(
        load_script_module_fn=lambda _path: None,
        execute_with_script=lambda *_args, **_kwargs: None,
    )

    def execute(session, *, url, **_kwargs):
        return site_ai.execute_package(
            session,
            url=url,
            package=package,
            stage=PRODUCTION_STAGE,
            use_worker=True,
        )

    runner = _runner(execute)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert "cannot cross the worker process boundary" in payload["reason"]
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


def test_isolated_artifact_promotion_failure_keeps_cursor_pending(db) -> None:
    from webarchiver.site_ai import execution as execution_module

    class UnavailableTrialStorage:
        @staticmethod
        def get_bytes(_storage_path):
            raise OSError("trial Artifact pack is unavailable")

    (row,) = _seed(db)
    snapshot = execution_module.TrialArtifactSnapshot(
        artifact_id=37,
        storage_path="artifact-pack://trial/missing",
        size_bytes=1,
        content_hash="0" * 32,
        storage=UnavailableTrialStorage(),
    )

    def execute(session, **_kwargs):
        execution_module._promote_trial_output_to_public(
            session,
            snapshots=(snapshot,),
            records=[],
            payload={},
        )
        raise AssertionError("an unavailable trial Artifact cannot be promoted")

    runner = _runner(execute)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert "unavailable during promotion" in payload["reason"]
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


@pytest.mark.parametrize(
    "failure",
    [
        RecordViewPersistenceError("record bulk settlement was not proved"),
        SiteAiPlatformPersistenceError("isolated public settlement failed"),
        ArtifactReuseIntegrityError("Artifact identity row is inconsistent"),
        SavepointSettlementError("public settlement SAVEPOINT is uncertain"),
        SQLAlchemyError("database commit failed"),
        OSError("Artifact pack append failed"),
        SiteAiGovernanceConflict("governance row changed during settlement"),
    ],
    ids=[
        "record-bulk-proof",
        "isolated-public-settlement",
        "artifact-reuse",
        "savepoint-settlement",
        "sqlalchemy",
        "storage-oserror",
        "governance-conflict",
    ],
)
def test_platform_persistence_failure_keeps_url_and_cursor_pending(
    db,
    failure: Exception,
) -> None:
    (row,) = _seed(db)

    def fail(*_args, **_kwargs):
        raise failure

    runner = _runner(fail)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert payload["error_kind"] == "platform_persistence_failed"
    assert row.last_attempted_at is None
    assert row.last_success_at is None
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


def test_worker_outcome_unknown_keeps_url_and_cursor_pending(db) -> None:
    (row,) = _seed(db)
    runner = _runner(
        MagicMock(
            side_effect=WorkerExecutionOutcomeUnknown(
                "capture",
                "child exited after a possible commit but before returning its result",
            )
        )
    )

    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert payload["error_kind"] == "platform_persistence_failed"
    assert row.last_attempted_at is None
    assert row.last_success_at is None
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


@pytest.mark.parametrize(
    ("relation", "wrapped_failure", "platform_failure"),
    [
        (
            "cause",
            RuntimeError("record settlement wrapper"),
            ScriptRecordPersistenceError("persisted record row is missing"),
        ),
        (
            "context",
            RuntimeError("artifact promotion wrapper"),
            SiteAiArtifactIntegrityError("trial Artifact changed before promotion"),
        ),
        (
            "group",
            ExceptionGroup(
                "isolated public settlement",
                [
                    ValueError("unrelated authored failure"),
                    SiteAiPlatformPersistenceError("public settlement failed"),
                ],
            ),
            None,
        ),
    ],
    ids=["cause", "context", "exception-group"],
)
def test_wrapped_platform_failure_keeps_cursor_pending(
    db,
    relation: str,
    wrapped_failure: Exception,
    platform_failure: Exception | None,
) -> None:
    if relation == "cause":
        wrapped_failure.__cause__ = platform_failure
    elif relation == "context":
        wrapped_failure.__context__ = platform_failure
    (row,) = _seed(db)

    def fail(*_args, **_kwargs):
        raise wrapped_failure

    runner = _runner(fail)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "platform_persistence_failed"
    assert row.last_attempted_at is None
    assert row.last_error_kind is None
    assert state is not None and state.cursor == row.id - 1
    assert runner.sweep.status()["queue_size"] == 1


@pytest.mark.parametrize(
    "authored_failure",
    [
        SiteAiAssertionError(
            "authored record content failed validation",
            failure_kind="record_assert_fail",
        ),
        ScriptSessionCommitError("authored render attempted commit"),
    ],
    ids=["content-assertion", "script-commit"],
)
def test_authored_failures_are_not_misclassified_as_platform_persistence(
    db,
    authored_failure: Exception,
) -> None:
    (row,) = _seed(db)

    def fail(*_args, **_kwargs):
        raise authored_failure

    runner = _runner(fail)
    payload = runner.run_next(db)

    db.refresh(row)
    state = db.get(SweepState, 1)
    assert payload["status"] == "failed"
    assert payload["error_kind"] != "platform_persistence_failed"
    assert row.last_attempted_at is not None
    assert row.last_error_kind is not None
    assert state is not None and state.cursor == row.id
    assert runner.sweep.status()["queue_size"] == 0


def test_capture_for_another_url_is_rejected_without_advancing_watermark(db) -> None:
    selected, _other = _seed(db, 2)
    runner = _runner(
        MagicMock(
            side_effect=CaptureIdentityMismatchError(
                "capture belongs to another requested URL"
            )
        )
    )

    payload = runner.run_next(db)

    db.refresh(selected)
    state = db.get(SweepState, 1)
    assert payload["status"] == "invalid_capture_identity"
    assert payload["error_kind"] == "capture_identity_mismatch"
    assert selected.last_attempted_at is None
    assert selected.last_success_at is None
    assert state is not None and state.cursor == 0
    assert runner.sweep.status()["queue_size"] == 2


def test_frontier_rejects_post_capture_even_when_url_ids_collide(db) -> None:
    (selected,) = _seed(db)
    post_url = PostUrl(
        id=selected.id,
        full_domain_id=selected.full_domain_id,
        scheme_code=selected.scheme_code,
        path=selected.path,
        request_content_type_code=1,
        original_url=selected.original_url,
    )
    post_capture = PostCapture(
        id=selected.id,
        url_id=post_url.id,
        script_id=0,
        request_body_id=1,
        response_artifact_id=0,
        http_status=200,
        final_url=selected.original_url,
        finished_at=datetime.now(UTC),
    )
    db.add_all([post_url, post_capture])
    db.flush()
    result = ScriptExecutionResult(
        script_path="scripts/route/0/0.py",
        script_id=0,
        capture_id=post_capture.id,
        capture_kind="post",
        result={"status": "ok"},
    )
    runner = _runner(lambda *_args, **_kwargs: result)

    payload = runner.run_next(db)

    db.refresh(selected)
    state = db.get(SweepState, 1)
    assert payload["status"] == "invalid_capture_identity"
    assert selected.last_attempted_at is None
    assert selected.last_capture_id is None
    assert state is not None and state.cursor == 0
    assert runner.sweep.status()["queue_size"] == 1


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


def test_durable_http_failure_never_advances_success_watermark(db) -> None:
    (row,) = _seed(db)
    runner = _runner(
        lambda session, *, url, url_id: _capture_result(
            db,
            row,
            http_status=500,
        )
    )

    payload = runner.run_next(db)

    assert payload["status"] == "failed"
    assert payload["error_kind"] == "http_500"
    db.refresh(row)
    assert row.last_attempted_at is not None
    assert row.last_success_at is None
    assert row.last_capture_id is None
    assert row.last_error_kind == "http_500"
    assert row.consecutive_failures == 1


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


def test_capture_policy_backoff_requeues_without_url_success_or_failure(db) -> None:
    (row,) = _seed(db)
    not_before = datetime.now(UTC) + timedelta(seconds=4.5)

    def deferred(session, *, url, url_id):
        raise CaptureDeferred(
            reason="recent_failure_backoff",
            not_before=not_before,
        )

    payload = _runner(deferred).run_next(db)

    assert payload["status"] == "capture_deferred"
    assert payload["reason"] == "recent_failure_backoff"
    assert payload["retry_after_seconds"] == pytest.approx(4.5, abs=0.1)
    db.refresh(row)
    assert row.last_attempted_at is None
    assert row.last_success_at is None
    assert row.last_error_kind is None
    assert row.consecutive_failures == 0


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


def test_headerless_html_capture_trains_from_platform_html_evidence(
    db,
    monkeypatch,
) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(23, 29))
    assert pending is not None
    assert FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)
    updates: list[tuple[tuple[int, ...], float]] = []
    monkeypatch.setattr(
        "webarchiver.application.frontier.update_expected_reward",
        lambda x, reward, **_kwargs: updates.append((x, reward)),
    )

    payload = _runner(
        lambda *_args, **_kwargs: _capture_result(
            db,
            row,
            result={"page_topic_score": 90, "is_html_capture": True},
        )
    ).run_next(db)

    assert payload["candidate_learning"]["trained"] is True
    assert updates == [((23, 29), 1.0)]


def test_non_html_capture_does_not_train_from_page_score_alone(db, monkeypatch) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(31,))
    assert pending is not None
    assert FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)
    update = MagicMock()
    monkeypatch.setattr("webarchiver.application.frontier.update_expected_reward", update)

    payload = _runner(
        lambda *_args, **_kwargs: _capture_result(
            db,
            row,
            result={"page_topic_score": 90, "is_html_capture": False},
        )
    ).run_next(db)

    assert "candidate_learning" not in payload
    update.assert_not_called()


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


def test_trial_captured_result_does_not_advance_public_success_watermark(db) -> None:
    (row,) = _seed(db)
    pending = PENDING_TRAINING_FEATURES.put(row.id, x=(5,))
    assert pending is not None
    assert FAST_LANE.push(row.id, prepare=lambda: pending.attempt_id)
    result = TrialCapturedResult(package_id=1, trial_run_id=2, status="captured_trial")
    payload = _runner(lambda session, *, url, url_id: result).run_next(db)

    assert payload["status"] == "captured_trial"
    db.refresh(row)
    assert row.last_attempted_at is None
    assert row.last_success_at is None
    assert row.last_capture_id is None
    assert row.consecutive_failures == 0
    assert PENDING_TRAINING_FEATURES.attempt_id(row.id) is None


@pytest.mark.parametrize(
    ("trial_result", "expected_status"),
    [
        (
            TrialBlockedResult(
                package_id=1,
                trial_run_id=2,
                url="https://example.com/p0",
            ),
            "blocked_trial_quota",
        ),
        (
            TrialCapturedResult(
                package_id=1,
                trial_run_id=2,
                status="captured_trial",
            ),
            "captured_trial",
        ),
    ],
)
def test_trial_only_results_remain_fifo_pending_across_flush_and_restart(
    db,
    trial_result,
    expected_status,
) -> None:
    rows = _seed(db, 2)
    runner = FrontierRunner(
        script_execution=SimpleNamespace(
            execute_url=lambda *_args, **_kwargs: trial_result
        ),
        batch_size=2,
        flush_every=100,
        min_round_interval_seconds=0.0,
    )

    payload = runner.run_next(db)

    assert payload["status"] == expected_status
    # The first URL was appended behind the already queued second URL.
    second = runner.select_next(db)
    assert second is not None and second.url_id == rows[1].id
    runner.sweep.defer_selected_to_back(
        db,
        second,
        SweepOutcome(
            url_id=second.url_id,
            attempted_at=datetime.now(UTC),
            durable=False,
        ),
    )

    runner.flush(db)
    state = db.get(SweepState, 1)
    assert state is not None and state.cursor == rows[0].id - 1
    assert all(row.last_attempted_at is None for row in rows)

    restarted = FrontierRunner(
        script_execution=SimpleNamespace(execute_url=lambda *_args, **_kwargs: None),
        batch_size=2,
        flush_every=100,
        min_round_interval_seconds=0.0,
    )
    recovered = restarted.select_next(db)
    assert recovered is not None and recovered.url_id == rows[0].id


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


def test_capture_graph_survives_frontier_success_commit(db) -> None:
    """The script store's capture graph rides the frontier root commit."""
    from datetime import UTC, datetime

    (row,) = _seed(db)

    def execute(session, *, url, url_id):
        ordinal = db.query(Artifact).count() + 1
        artifact_file = ArtifactFile(written_bytes=1)
        db.add(artifact_file)
        db.flush()
        artifact = Artifact(
            file_id=artifact_file.id,
            offset=0,
            size_bytes=1,
            content_hash=f"{url_id:016x}{ordinal:016x}",
        )
        content_type = ContentTypeCode(name="text/html")
        db.add_all([artifact, content_type])
        db.flush()
        capture = GetCapture(
            url_id=url_id,
            script_id=0,
            artifact_id=artifact.id,
            content_type_code=content_type.id,
            status=CaptureStatus.COMPLETED,
            http_status=200,
            final_url=row.original_url,
            finished_at=datetime.now(UTC),
        )
        db.add(capture)
        db.flush()
        persist_capture_identity(
            db,
            capture_kind="get",
            capture_id=capture.id,
        )
        receipt = capture_settlement_receipt(
            db,
            capture_kind="get",
            capture_id=capture.id,
        )
        db.commit()
        return ScriptExecutionResult(
            script_path="scripts/route/0/0.py",
            script_id=0,
            capture_id=capture.id,
            capture_kind="get",
            result={"status": "ok"},
            settlement_receipt=receipt,
        )

    _runner(execute).run_next(db)
    db.rollback()  # simulate the caller closing the session without commit

    capture = db.query(GetCapture).one()
    assert capture_is_persisted(db, capture_kind="get", capture_id=capture.id)
