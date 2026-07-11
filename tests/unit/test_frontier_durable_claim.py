from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application import frontier_repository
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
)
from webarchiver.db.models import (
    Artifact,
    ArtifactFile,
    Base,
    ContentTypeCode,
    RequestBody,
    Url,
)
from scripts.system.site_script_base import SiteScript
from webarchiver.storage.shared import get_or_create_url


def _database(tmp_path):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'frontier-claim.sqlite'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as db:
        row = get_or_create_url(db, "https://example.com/article")
        row.score = 80
        row.topic_score = 80
        db.commit()
        url_id = row.id
    return engine, Session, url_id


def _trial_capture() -> ScriptExecutionResult:
    return ScriptExecutionResult(
        script_path="/tmp/0.py",
        capture_id=1,
        capture_kind="get",
        script_id=0,
        result={"content_type": "text/html"},
        is_trial=True,
    )


def test_two_runners_only_one_durable_claims_before_network(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    first_db = Session()
    second_db = Session()
    observed: dict[str, object] = {}
    second_runner = FrontierRunner(
        script_execution=type(
            "MustNotExecute",
            (),
            {
                "execute_url": lambda *args, **kwargs: (_ for _ in ()).throw(
                    AssertionError("fresh inflight URL must not execute")
                )
            },
        )(),
        claim_ttl_seconds=60,
    )

    class FirstExecution:
        def execute_url(self, db, *, url, url_id):
            second_db.expire_all()
            claimed = second_db.get(Url, url_id)
            observed["state_during_network"] = claimed.state
            observed["attempted_at_during_network"] = claimed.last_attempted_at
            observed["second_result"] = second_runner.run_next(second_db)
            return _trial_capture()

    first_runner = FrontierRunner(
        script_execution=FirstExecution(),
        claim_ttl_seconds=60,
    )
    try:
        first_result = first_runner.run_next(first_db)

        assert first_result is not None
        assert first_result["status"] == "trial_captured"
        assert observed["state_during_network"] == "inflight"
        assert observed["attempted_at_during_network"] is not None
        assert observed["second_result"] is None
        second_db.expire_all()
        assert second_db.get(Url, url_id).state == "fetched"
    finally:
        first_db.close()
        second_db.close()
        engine.dispose()


def test_projection_excludes_fresh_inflight_and_recovers_expired_claim(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    with Session() as db:
        row = db.get(Url, url_id)
        row.state = "inflight"
        row.last_attempted_at = datetime.now(UTC)
        db.commit()

        runner = FrontierRunner(claim_ttl_seconds=60)
        assert runner.project_frontier(db) == []

        row = db.get(Url, url_id)
        row.last_attempted_at = datetime.now(UTC) - timedelta(seconds=61)
        db.commit()
        projected = runner.project_frontier(db)

        assert [item.frontier_id for item in projected] == [url_id]
    engine.dispose()


def test_expired_inflight_claim_is_recovered_and_released_on_success(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    with Session() as db:
        row = db.get(Url, url_id)
        row.state = "inflight"
        row.last_attempted_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

        runner = FrontierRunner(
            script_execution=type(
                "Execution",
                (),
                {"execute_url": lambda *args, **kwargs: _trial_capture()},
            )(),
            claim_ttl_seconds=30,
        )
        result = runner.run_next(db)

        assert result is not None
        assert result["status"] == "trial_captured"
        db.expire_all()
        assert db.get(Url, url_id).state == "fetched"
    engine.dispose()


def test_trial_blocked_releases_durable_claim_back_to_queue(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    with Session() as db:
        runner = FrontierRunner(
            script_execution=type(
                "BlockedExecution",
                (),
                {
                    "execute_url": lambda *args, **kwargs: TrialBlockedResult(
                        package_id=5,
                        trial_run_id=9,
                        url="https://example.com/article",
                    )
                },
            )(),
            claim_ttl_seconds=60,
        )
        result = runner.run_next(db)

        assert result is not None
        assert result["status"] == "blocked_trial_quota"
        db.expire_all()
        assert db.get(Url, url_id).state == "queued"
    engine.dispose()


def test_unexpected_result_releases_durable_claim_as_failure(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    with Session() as db:
        runner = FrontierRunner(
            script_execution=type(
                "InvalidExecution",
                (),
                {"execute_url": lambda *args, **kwargs: object()},
            )(),
            claim_ttl_seconds=60,
        )
        result = runner.run_next(db)

        assert result is not None
        assert result["status"] == "failed"
        db.expire_all()
        row = db.get(Url, url_id)
        assert row.state == "failed"
        assert row.last_error_kind == "runtime_error"
    engine.dispose()


def _post_database(
    tmp_path,
    *,
    retry_safe: bool = False,
    idempotency_key: str | None = None,
):
    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'post-frontier.sqlite'}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    with Session() as db:
        artifact_file = ArtifactFile(written_bytes=2)
        content_type = ContentTypeCode(name="application/json")
        db.add_all([artifact_file, content_type])
        db.flush()
        artifact = Artifact(
            file_id=artifact_file.id,
            offset=0,
            size_bytes=2,
            content_hash="0" * 32,
        )
        db.add(artifact)
        db.flush()
        request_body = RequestBody(
            artifact_id=artifact.id,
            request_content_type_code=content_type.id,
        )
        db.add(request_body)
        db.flush()
        row = get_or_create_url(
            db,
            "https://example.com/commit",
            "post",
            request_body_id=request_body.id,
            request_retry_safe=retry_safe,
            idempotency_key=idempotency_key,
        )
        row.score = 80
        row.topic_score = 80
        db.commit()
        url_id = row.id
    return engine, Session, url_id


def test_unsafe_post_transport_failure_is_one_shot_across_runner_calls(tmp_path) -> None:
    engine, Session, url_id = _post_database(tmp_path)
    calls: list[int] = []

    class FailingExecution:
        def execute_url(self, db, *, url, url_id):
            calls.append(url_id)
            raise RuntimeError("outcome unknown")

    with Session() as db:
        runner = FrontierRunner(
            script_execution=FailingExecution(),
            claim_ttl_seconds=60,
        )

        first = runner.run_next(db)
        second = runner.run_next(db)

        assert first is not None
        assert first["status"] == "pending_human"
        assert first["error_kind"] == "unsafe_post_outcome_unknown"
        assert second is None
        assert calls == [url_id]
        db.expire_all()
        row = db.get(Url, url_id)
        assert row.state == "pending_human"
        assert row.last_error_kind == "unsafe_post_outcome_unknown"
    engine.dispose()


def test_unsafe_post_success_is_terminal_and_not_revisited(tmp_path) -> None:
    engine, Session, url_id = _post_database(tmp_path)
    calls: list[int] = []

    class SuccessfulExecution:
        def execute_url(self, db, *, url, url_id):
            calls.append(url_id)
            return _trial_capture()

    with Session() as db:
        runner = FrontierRunner(
            script_execution=SuccessfulExecution(),
            claim_ttl_seconds=60,
        )

        first = runner.run_next(db)
        second = runner.run_next(db)

        assert first is not None
        assert first["status"] == "trial_captured"
        assert second is None
        assert calls == [url_id]
        db.expire_all()
        assert db.get(Url, url_id).state == "post_completed"
    engine.dispose()


def test_expired_unsafe_post_claim_is_parked_instead_of_recovered(tmp_path) -> None:
    engine, Session, url_id = _post_database(tmp_path)
    with Session() as db:
        row = db.get(Url, url_id)
        row.state = "inflight"
        row.last_attempted_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

        runner = FrontierRunner(claim_ttl_seconds=30)
        assert runner.project_frontier(db) == []

        db.expire_all()
        parked = db.get(Url, url_id)
        assert parked.state == "pending_human"
        assert parked.last_error_kind == "unsafe_post_outcome_unknown"
    engine.dispose()


def test_expired_idempotent_post_claim_recovers_with_same_key(
    tmp_path,
    monkeypatch,
) -> None:
    engine, Session, url_id = _post_database(
        tmp_path,
        idempotency_key="operation-123",
    )
    calls: list[int] = []
    sent_requests: list[dict[str, object]] = []

    class FakeResponse:
        url = "https://example.com/commit"
        status_code = 200
        headers = {"content-type": "application/json"}
        content = b"{}"
        text = "{}"

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False
            self.cookies = httpx.Cookies()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return None

        def request(self, method, url, **kwargs):
            sent_requests.append(
                {"method": method, "url": url, **kwargs}
            )
            return FakeResponse()

    from webarchiver.capture import requests_capture

    monkeypatch.setattr(
        requests_capture,
        "get_settings",
        lambda: SimpleNamespace(default_request_timeout_seconds=5),
    )
    monkeypatch.setattr(requests_capture.httpx, "Client", FakeClient)

    restoring_service = ScriptExecutionService(
        artifact_storage_factory=lambda: SimpleNamespace(
            get_bytes=lambda path: b"{}",
        )
    )

    class SuccessfulExecution:
        def execute_url(self, db, *, url, url_id):
            calls.append(url_id)
            restored = restoring_service._restore_frontier_request_identity(
                db,
                url=url,
                url_id=url_id,
                capture_kwargs={},
            )
            spec = SiteScript().request_spec(url, **restored)
            SiteScript().request_transport(spec)
            return _trial_capture()

    with Session() as db:
        row = db.get(Url, url_id)
        row.state = "inflight"
        row.last_attempted_at = datetime.now(UTC) - timedelta(minutes=5)
        db.commit()

        runner = FrontierRunner(
            script_execution=SuccessfulExecution(),
            claim_ttl_seconds=30,
        )
        result = runner.run_next(db)

        assert result is not None
        assert calls == [url_id]
        assert len(sent_requests) == 1
        assert sent_requests[0]["headers"]["Idempotency-Key"] == "operation-123"
        assert sent_requests[0]["content"] == b"{}"
        db.expire_all()
        row = db.get(Url, url_id)
        assert row.state == "fetched"
        assert row.request_retry_safe is True
        assert row.idempotency_key == "operation-123"
    engine.dispose()


def test_claim_compare_and_swap_rejects_stale_projection_after_completion(tmp_path) -> None:
    engine, Session, url_id = _database(tmp_path)
    first_db = Session()
    stale_db = Session()
    try:
        stale_item = FrontierRunner(claim_ttl_seconds=60).project_frontier(stale_db)[0]
        expected_state = stale_item.url.state
        expected_last_attempted_at = stale_item.url.last_attempted_at

        first = FrontierRunner(
            script_execution=type(
                "Execution",
                (),
                {"execute_url": lambda *args, **kwargs: _trial_capture()},
            )(),
            claim_ttl_seconds=60,
        )
        assert first.run_next(first_db) is not None

        claimed = frontier_repository.claim_url(
            stale_db,
            url_id=url_id,
            claimed_at=datetime.now(UTC),
            claim_expired_before=datetime.now(UTC) - timedelta(seconds=60),
            expected_state=expected_state,
            expected_last_attempted_at=expected_last_attempted_at,
        )

        assert claimed is False
        stale_db.expire_all()
        assert stale_db.get(Url, url_id).state == "fetched"
    finally:
        first_db.close()
        stale_db.close()
        engine.dispose()
