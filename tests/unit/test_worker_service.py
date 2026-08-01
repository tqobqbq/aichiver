from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import signal
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import Artifact, ArtifactFile, CrawlerScript, GetCapture
from webarchiver.db.session import Base, build_session_factory
from webarchiver.capture.persistence import (
    CapturePersistenceIdentity,
    CaptureIdentityMismatchError,
    capture_is_persisted,
    capture_persistence_identity,
)
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    CapturePersistenceUnitOfWork,
    CaptureSettlementReceipt,
    RecordedCapture,
    current_runtime,
)
from webarchiver.script_runtime.loader import SCRIPT_ROOT
from webarchiver.storage.shared import get_or_create_url
from webarchiver.worker.contracts import (
    ApplySchemaRequest,
    CaptureRequest,
    TrialCaptureRequest,
    WorkerExecutionOutcomeUnknown,
    WorkerResult,
)
from webarchiver.worker.runtime import _capture_payload, run_apply_schema, run_capture
from spawn_test_targets import blocking_worker


TRIAL_SCRIPT_PATH = str(SCRIPT_ROOT / "site_packages" / "10" / "capture.py")
TRIAL_ROUTER_PATH = str(SCRIPT_ROOT / "site_packages" / "10" / "router.py")


def _start_worker_session() -> None:
    if os.name == "posix":
        os.setsid()


def _successful_worker(connection, operation: str, request: object) -> None:
    from webarchiver.worker.service import _send_worker_result

    _start_worker_session()
    _send_worker_result(
        connection,
        WorkerResult(
            ok=True,
            payload={"operation": operation, "script_id": request.script_id},
        ),
    )
    connection.close()


def _commit_then_exit_worker(connection, operation: str, request: CaptureRequest) -> None:
    _start_worker_session()
    marker = os.open(
        str(request.extra["commit_path"]),
        os.O_CREAT | os.O_WRONLY | os.O_TRUNC,
        0o600,
    )
    try:
        os.write(marker, operation.encode("utf-8"))
        os.fsync(marker)
    finally:
        os.close(marker)
    connection.close()
    os._exit(23)


def _trial_capture_request(**overrides) -> TrialCaptureRequest:
    values = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
    }
    values.update(overrides)
    return TrialCaptureRequest(**values)


def test_trial_capture_request_accepts_default_package_script_id_zero() -> None:
    request = _trial_capture_request(package_script_id=0)
    assert request.package_script_id == 0


class QueryMock:
    def __init__(self, script: SimpleNamespace | None, one_exception: Exception | None):
        self._script = script
        self._one_exception = one_exception

    def filter(self, *args, **kwargs) -> "QueryMock":
        return self

    def one(self) -> SimpleNamespace:
        if self._one_exception:
            raise self._one_exception
        if self._script is None:
            raise ValueError("script not found")
        return self._script


class SessionMock:
    def __init__(self, script: SimpleNamespace | None = None, one_exception: Exception | None = None):
        self._script = script
        self._one_exception = one_exception
        self.commit = MagicMock()
        self.rollback = MagicMock()

    def query(self, model):
        return QueryMock(self._script, self._one_exception)


def _make_script(path: str = "/tmp/script.py") -> SimpleNamespace:
    return SimpleNamespace(script_path=path)


def _record_runtime_capture(capture_id: int, *, kind: str = "get") -> RecordedCapture:
    recorded = RecordedCapture(
        kind=kind,
        id=capture_id,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": kind, "capture_id": capture_id},
    )
    current_runtime().record_capture(recorded)
    return recorded


def _stage_real_get_capture(db, *, script_id: int, url: str) -> RecordedCapture:
    url_row = get_or_create_url(db, url)
    captured_at = datetime.now(UTC)
    artifact_file = ArtifactFile(written_bytes=1)
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=1,
        content_hash="a" * 32,
    )
    db.add(artifact)
    db.flush()
    capture = GetCapture(
        url_id=url_row.id,
        script_id=script_id,
        artifact_id=artifact.id,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        final_url=url,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    capture_persistence_identity(
        db,
        capture_kind="get",
        capture_id=capture.id,
    )
    return RecordedCapture(
        kind="get",
        id=capture.id,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )


@pytest.fixture()
def file_backed_worker_sessions(tmp_path):
    script_id = 313
    engine, factory = build_session_factory(
        f"sqlite+pysqlite:///{tmp_path / 'worker-durability.sqlite3'}"
    )
    Base.metadata.create_all(engine)
    with factory() as seed:
        seed.add(
            CrawlerScript(
                id=script_id,
                script_path="/tmp/worker-durability.py",
            )
        )
        seed.commit()
    worker_db = factory()
    parent_db = factory()
    try:
        yield worker_db, parent_db, script_id
    finally:
        parent_db.rollback()
        worker_db.rollback()
        parent_db.close()
        worker_db.close()
        engine.dispose()


def test_run_capture_ignores_authored_capture_dict(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        captured.append(kwargs)
        return {
            "capture_kind": "get",
            "capture_id": 17,
        }

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    request = CaptureRequest(url="https://example.com", script_id=3, extra={"custom": "value"})
    result = run_capture(session, request)

    assert result.ok
    assert result.payload == {"schema_version": 1, "capture": None}
    assert captured[0]["custom"] == "value"


def test_run_capture_free_form_return_yields_empty_payload(monkeypatch) -> None:
    """A script that stores nothing returns free-form data; the platform
    reads outcomes from the RecordedCapture channel, so the envelope has no capture."""

    def capture_url(**kwargs: object) -> dict[str, object]:
        return {"capture": "ok"}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    result = run_capture(session, CaptureRequest(url="https://example.com", script_id=3))

    assert result.ok
    assert result.payload == {"schema_version": 1, "capture": None}


def test_capture_payload_projects_versioned_runtime_capture(monkeypatch) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={
            "content_type": "text/html",
            "capture_kind": "post",
            "capture_id": 999,
            "html": "<html>must not cross IPC</html>",
            "raw_bytes": b"must not cross IPC",
            "saved_records": [{"body": "must not cross IPC"}],
            "saved_information_summary": {"saved_record_count": 999},
            "discovered_urls": ["https://example.com/child"],
        },
    )

    runtime = SimpleNamespace(
        primary_capture=lambda: recorded,
        persistence_uow=CapturePersistenceUnitOfWork(),
        db=object(),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    assert _capture_payload(runtime, expected_url="https://example.com") == {
        "schema_version": 1,
        "capture": {
            "kind": "get",
            "id": 19,
            "evidence": {
                "content_type": "text/html",
                "discovered_count": 1,
                "saved_information_summary": {
                    "discovered_count": 1,
                },
                "reused": True,
            },
        },
    }


def test_capture_payload_allows_reused_primary_with_new_auxiliary_stores(
    monkeypatch,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    uow = CapturePersistenceUnitOfWork()
    uow.record_platform_store(
        CaptureSettlementReceipt(
            CapturePersistenceIdentity("get", 20, "0" * 64),
            (),
        )
    )
    runtime = SimpleNamespace(
        primary_capture=lambda: recorded,
        persistence_uow=uow,
        db=object(),
    )
    persisted = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        persisted,
    )

    payload = _capture_payload(runtime, expected_url="https://example.com")

    assert payload["capture"]["id"] == 19
    assert payload["capture"]["evidence"]["reused"] is True
    assert [receipt.capture.key for receipt in uow.pending_platform_stores] == [
        ("get", 20)
    ]
    persisted.assert_called_once_with(
        runtime.db,
        capture_kind="get",
        capture_id=19,
        expected_url="https://example.com",
    )


def test_capture_payload_rejects_runtime_capture_without_platform_receipt() -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        result={"content_type": "text/html"},
    )
    runtime = SimpleNamespace(primary_capture=lambda: recorded)

    with pytest.raises(Exception, match="platform store receipt"):
        _capture_payload(runtime, expected_url="https://example.com")


def test_capture_payload_rejects_inexact_runtime_capture_id() -> None:
    recorded = RecordedCapture(
        kind="get",
        id=1.9,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    runtime = SimpleNamespace(primary_capture=lambda: recorded)

    with pytest.raises(Exception, match="invalid capture identity"):
        _capture_payload(runtime, expected_url="https://example.com")


def test_run_capture_commits_platform_recorded_return(monkeypatch) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": "get", "capture_id": 19},
    )

    def capture_url(**_kwargs):
        current_runtime().record_platform_store(recorded)
        return recorded

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.capture_is_persisted",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one.return_value = _make_script()
    db.in_transaction.return_value = True

    result = run_capture(db, CaptureRequest(url="https://example.com", script_id=3))

    assert result.ok is True
    assert result.payload == {
        "schema_version": 1,
        "capture": {
            "kind": "get",
            "id": 19,
            "evidence": {"reused": False},
        },
    }
    db.commit.assert_called_once_with()


def test_run_capture_commit_is_immediately_verifiable_by_parent_session(
    monkeypatch,
    file_backed_worker_sessions,
) -> None:
    worker_db, parent_db, script_id = file_backed_worker_sessions
    requested_url = "https://example.com/worker-durability"
    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: SimpleNamespace(matches_content_identity=lambda *_args, **_kwargs: True),
    )

    def capture_url(*, script_id: int, url: str, **_kwargs) -> RecordedCapture:
        runtime = current_runtime()
        recorded = _stage_real_get_capture(runtime.db, script_id=script_id, url=url)
        runtime.record_platform_store(recorded)
        return recorded

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda _path: SimpleNamespace(capture_url=capture_url),
    )
    assert parent_db.query(GetCapture).count() == 0

    result = run_capture(
        worker_db,
        CaptureRequest(url=requested_url, script_id=script_id),
    )

    assert result.ok is True
    identity = result.payload["capture"]
    assert capture_is_persisted(
        parent_db,
        capture_kind=identity["kind"],
        capture_id=identity["id"],
        expected_url=requested_url,
    )
    with pytest.raises(CaptureIdentityMismatchError):
        capture_is_persisted(
            parent_db,
            capture_kind=identity["kind"],
            capture_id=identity["id"],
            expected_url="https://example.com/a-different-resource",
        )


def test_parent_session_rejects_uncommitted_and_rolled_back_worker_capture(
    file_backed_worker_sessions,
) -> None:
    worker_db, parent_db, script_id = file_backed_worker_sessions
    requested_url = "https://example.com/uncommitted-worker-capture"
    recorded = _stage_real_get_capture(
        worker_db,
        script_id=script_id,
        url=requested_url,
    )

    assert capture_is_persisted(
        worker_db,
        capture_kind=recorded.kind,
        capture_id=recorded.id,
        expected_url=requested_url,
    )
    assert not capture_is_persisted(
        parent_db,
        capture_kind=recorded.kind,
        capture_id=recorded.id,
        expected_url=requested_url,
    )

    worker_db.rollback()

    assert not capture_is_persisted(
        parent_db,
        capture_kind=recorded.kind,
        capture_id=recorded.id,
        expected_url=requested_url,
    )


def test_run_capture_commits_reuse_with_auxiliary_artifact_and_orm_write(
    monkeypatch,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    runtimes = []

    def capture_url(**_kwargs):
        runtime = current_runtime()
        runtimes.append(runtime)
        runtime.db.add(SimpleNamespace(kind="custom-row"))
        runtime.record_stored_artifact_id(31)
        runtime.record_capture(recorded)
        return recorded

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda _path: SimpleNamespace(capture_url=capture_url),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one.return_value = _make_script()

    result = run_capture(
        db,
        CaptureRequest(url="https://example.com", script_id=3),
    )

    assert result.ok is True
    assert result.payload["capture"]["evidence"]["reused"] is True
    db.add.assert_called_once()
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    assert runtimes[0].stored_artifacts.returned_ids == []


def test_run_capture_projects_before_platform_commit(monkeypatch) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )

    def capture_url(**_kwargs):
        current_runtime().record_platform_store(recorded)
        return recorded

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda _path: SimpleNamespace(capture_url=capture_url),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.project_capture_result",
        MagicMock(side_effect=RuntimeError("projection failed")),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one.return_value = _make_script()

    result = run_capture(
        db,
        CaptureRequest(url="https://example.com", script_id=3),
    )

    assert result.ok is False
    assert result.error == "projection failed"
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_run_capture_rejects_unverified_platform_store_before_commit(monkeypatch) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=19,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )

    def capture_url(**_kwargs):
        current_runtime().record_platform_store(recorded)
        return recorded

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.capture_is_persisted",
        MagicMock(return_value=False),
    )
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=False),
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one.return_value = _make_script()

    result = run_capture(db, CaptureRequest(url="https://example.com", script_id=3))

    assert result.ok is False
    assert "capture graph is incomplete" in str(result.error)
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_run_capture_reserved_keys_filtered(monkeypatch) -> None:
    called_args: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        called_args.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: SimpleNamespace(capture_url=capture_url),
    )
    session = SessionMock(script=_make_script())
    request = CaptureRequest(
        url="https://example.com",
        script_id=4,
        extra={"script_id": 77, "url": "https://override", "extra": "keep"},
    )
    result = run_capture(session, request)

    assert result.ok
    assert called_args[0]["script_id"] == 4
    assert called_args[0]["url"] == "https://example.com"
    assert called_args[0]["extra"] == "keep"


@pytest.mark.parametrize(
    "scenario, expected_message",
    [
        ("missing_script", "script not found"),
        ("load_fail", "load fail"),
        ("call_fail", "boom"),
    ],
)
def test_run_capture_returns_false_on_failure(monkeypatch, scenario: str, expected_message: str) -> None:
    request = CaptureRequest(url="https://example.com", script_id=8)
    session = SessionMock(script=_make_script())

    if scenario == "missing_script":
        session = SessionMock(script=None)
    if scenario == "load_fail":
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: (_ for _ in ()).throw(RuntimeError("load fail")))
    elif scenario == "call_fail":
        def capture_url(**kwargs: object) -> dict[str, object]:
            raise RuntimeError("boom")

        module = SimpleNamespace(capture_url=capture_url)
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)
    else:
        module = SimpleNamespace(capture_url=lambda **kwargs: {})
        monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)

    result = run_capture(session, request)

    assert not result.ok
    assert result.error is not None
    assert expected_message in result.error


def test_run_apply_schema_success(monkeypatch) -> None:
    def apply_schema(script_id: int) -> dict[str, object]:
        assert script_id == 13
        return {"schema": "applied"}

    module = SimpleNamespace(apply_schema=apply_schema)
    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: module)
    request = ApplySchemaRequest(script_id=13)
    session = SessionMock(script=_make_script())

    result = run_apply_schema(session, request)

    assert result.ok
    assert result.payload == {"schema": "applied"}


def test_run_apply_schema_failure(monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", lambda path: (_ for _ in ()).throw(RuntimeError("apply fail")))
    request = ApplySchemaRequest(script_id=21)
    session = SessionMock(script=_make_script())

    result = run_apply_schema(session, request)

    assert not result.ok
    assert result.error == "apply fail"


def test_run_trial_capture_routes_and_executes_script_inside_worker(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []

    def capture_url(**kwargs: object) -> dict[str, object]:
        captured.append(kwargs)
        return _record_runtime_capture(17)

    loaded_paths: list[str] = []
    router = SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return router
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(_trial_capture_request(extra={"custom": "value"}))

    assert result.ok is True
    assert result.payload == {}
    assert loaded_paths == [TRIAL_ROUTER_PATH, TRIAL_SCRIPT_PATH]
    assert captured == [
        {
            "script_id": 42,
            "url": "https://example.com/a",
            "custom": "value",
        }
    ]


def test_run_trial_capture_commits_reused_capture_before_worker_session_close(
    monkeypatch,
) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    events: list[str] = []
    db = MagicMock()
    db.commit.side_effect = lambda: events.append("commit")
    db.close.side_effect = lambda: events.append("close")

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda _url: TRIAL_SCRIPT_PATH)

        def capture_url(**_kwargs):
            runtime = current_runtime()
            runtime.db.add(SimpleNamespace(kind="custom-row"))
            return _record_runtime_capture(17)

        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.SessionLocal", lambda: db)
    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is True
    db.add.assert_called_once()
    assert events == ["commit", "close"]


def test_run_trial_capture_resolves_relative_router_script_against_package_root(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: "capture.py")
        return SimpleNamespace(capture_url=lambda **kwargs: _record_runtime_capture(19))

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert loaded_paths == [TRIAL_ROUTER_PATH, TRIAL_SCRIPT_PATH]


def test_run_trial_capture_uses_configured_script_root(monkeypatch, tmp_path) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    configured_root = tmp_path / "scripts"
    package_router_path = str(configured_root / "site_packages" / "10" / "router.py")
    package_script_path = str(configured_root / "site_packages" / "10" / "capture.py")
    loaded_paths: list[str] = []

    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.get_settings",
        lambda: SimpleNamespace(scripts_root=str(configured_root)),
    )

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == package_router_path:
            return SimpleNamespace(route_url=lambda url: package_script_path)
        return SimpleNamespace(capture_url=lambda **kwargs: _record_runtime_capture(18))

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(
        _trial_capture_request(script_id_by_path={package_script_path: 42})
    )

    assert result.ok is True
    assert loaded_paths == [package_router_path, package_script_path]


@pytest.mark.parametrize("capture_result", [None, {}, {"capture_id": 17}, {"capture_kind": "get"}])
def test_run_trial_capture_rejects_missing_capture_identity(monkeypatch, capture_result) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=lambda **kwargs: capture_result)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert result.payload is None


def test_run_trial_capture_binds_and_resets_trial_schema(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda schema: calls.append(("bind", schema)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=lambda **kwargs: _record_runtime_capture(2))

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert calls == [("bind", "trial_pkg_5_run_9"), ("reset", token)]


def test_run_trial_capture_filters_reserved_extra_keys(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    captured: list[dict[str, object]] = []

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(
            capture_url=lambda **kwargs: captured.append(kwargs)
            or _record_runtime_capture(5)
        )

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)
    monkeypatch.setattr(
        "webarchiver.worker.runtime.capture_is_persisted",
        MagicMock(return_value=True),
    )

    result = run_trial_capture(_trial_capture_request(extra={"script_id": 100, "url": "https://override", "kept": "yes"}))

    assert result.ok is True
    assert captured[0]["script_id"] == 42
    assert captured[0]["url"] == "https://example.com/a"
    assert captured[0]["kept"] == "yes"


def test_run_trial_capture_returns_failed_result_on_exception(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"


def test_run_trial_capture_rejects_unsafe_schema_name_as_worker_result(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    loaded_paths: list[str] = []
    monkeypatch.setattr(
        "webarchiver.worker.runtime.load_script_module",
        lambda path: loaded_paths.append(path) or SimpleNamespace(capture_url=lambda **kwargs: {}),
    )

    result = run_trial_capture(_trial_capture_request(trial_schema_name="trial_pkg_1_run_1;DROP"))

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == []


def test_run_trial_capture_resets_trial_schema_when_capture_raises(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    schema = "trial_pkg_5_run_9"
    calls: list[tuple[str, object]] = []
    token = object()
    monkeypatch.setattr("webarchiver.worker.runtime.bind_trial_schema", lambda value: calls.append(("bind", value)) or token)
    monkeypatch.setattr("webarchiver.worker.runtime.reset_trial_schema", lambda value: calls.append(("reset", value)))

    def capture_url(**kwargs: object) -> dict[str, object]:
        raise RuntimeError("permission denied for table urls")

    def load_script_module(path: str) -> SimpleNamespace:
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: TRIAL_SCRIPT_PATH)
        return SimpleNamespace(capture_url=capture_url)

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request(trial_schema_name=schema))

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert calls == [("bind", schema), ("reset", token)]


def test_run_trial_capture_rejects_router_selected_script_outside_parent_whitelist(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    outside_script_path = str(SCRIPT_ROOT / "10" / "evil.py")
    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: outside_script_path)
        raise AssertionError("unregistered script must not load")

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == [TRIAL_ROUTER_PATH]


def test_run_trial_capture_rejects_router_selected_script_outside_package(monkeypatch) -> None:
    from webarchiver.worker.runtime import run_trial_capture

    outside_script_path = str(SCRIPT_ROOT / "10" / ".." / "evil.py")
    loaded_paths: list[str] = []

    def load_script_module(path: str) -> SimpleNamespace:
        loaded_paths.append(path)
        if path == TRIAL_ROUTER_PATH:
            return SimpleNamespace(route_url=lambda url: outside_script_path)
        raise AssertionError("outside package script must not load")

    monkeypatch.setattr("webarchiver.worker.runtime.load_script_module", load_script_module)

    result = run_trial_capture(
        _trial_capture_request(
            script_id_by_path={str((SCRIPT_ROOT / "evil.py").resolve(strict=False)): 99},
        )
    )

    assert result.ok is False
    assert result.error == "trial capture failed"
    assert loaded_paths == [TRIAL_ROUTER_PATH]


def test_trial_subprocess_main_emits_prefixed_worker_result(monkeypatch, capsys) -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: __import__("json").dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={"capture_id": 7}))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX in captured.out
    assert '"ok": true' in captured.out
    assert '"capture_id": 7' in captured.out


def test_trial_subprocess_main_returns_failed_result_for_invalid_request(monkeypatch, capsys) -> None:
    from webarchiver.worker import trial_subprocess

    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: "{"))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX in captured.out
    assert '"ok": false' in captured.out
    assert "Expecting property name" in captured.out


def test_trial_subprocess_main_writes_result_file_when_env_path_is_set(monkeypatch, capsys, tmp_path) -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    result_path = tmp_path / "trial-result.jsonl"
    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setenv(trial_subprocess.RESULT_PATH_ENV, str(result_path))
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: __import__("json").dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={"capture_id": 7}))

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    assert exit_code == 0
    assert trial_subprocess.RESULT_PREFIX not in captured.out
    contents = result_path.read_text()
    assert trial_subprocess.RESULT_PREFIX in contents
    assert '"ok": true' in contents
    assert '"capture_id": 7' in contents


def test_trial_subprocess_main_records_memory_budget_log(monkeypatch, capsys) -> None:
    import json
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    request_payload = {
        "url": "https://example.com/a",
        "package_script_id": 10,
        "script_id_by_path": {TRIAL_SCRIPT_PATH: 42},
        "trial_schema_name": "trial_pkg_5_run_9",
        "trial_database_url": "postgresql+psycopg://trial@localhost/db",
        "extra": {},
    }
    monkeypatch.setenv("WEBARCHIVER_WORKER_MEMORY_LIMIT_MB", "256")
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: json.dumps(request_payload)))
    monkeypatch.setattr("webarchiver.worker.runtime.run_trial_capture", lambda request: WorkerResult(ok=True, payload={}))
    monkeypatch.setattr(
        trial_subprocess,
        "worker_memory_limit_log",
        lambda stage, worker, memory_limit_mb: {
            "stage": stage,
            "event": "memory_limit_configured",
            "worker": worker,
            "memory_limit_mb": memory_limit_mb,
            "enforced": True,
        },
        raising=False,
    )

    exit_code = trial_subprocess.main()

    captured = capsys.readouterr()
    result_payload = json.loads(captured.out.strip().split("\t", 1)[1])
    assert exit_code == 0
    assert result_payload["logs"] == [
        {
            "stage": "trial_capture",
            "event": "memory_limit_configured",
            "worker": "subprocess",
            "memory_limit_mb": 256,
            "enforced": True,
        }
    ]


def test_trial_subprocess_result_line_bounds_large_payload() -> None:
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    huge_blob = "x" * (trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS + 100)

    result_line = trial_subprocess._result_line(WorkerResult(ok=True, payload={"blob": huge_blob}))

    assert "trial worker result exceeded output limit" in result_line
    assert huge_blob not in result_line
    assert len(result_line) <= trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS


def test_trial_subprocess_result_line_rejects_payload_over_full_line_limit() -> None:
    import json
    from webarchiver.worker.contracts import WorkerResult
    from webarchiver.worker import trial_subprocess

    body_limit_payload = {"ok": True, "payload": {"blob": ""}, "error": None}
    empty_body = json.dumps(body_limit_payload, sort_keys=True)
    blob_size = trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS - len(empty_body)
    body_limit_payload["payload"]["blob"] = "x" * blob_size

    result_line = trial_subprocess._result_line(WorkerResult(ok=True, payload=body_limit_payload["payload"]))

    assert len(json.dumps(body_limit_payload, sort_keys=True)) == trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS
    assert len(trial_subprocess.RESULT_PREFIX + json.dumps(body_limit_payload, sort_keys=True)) > (
        trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS
    )
    assert "trial worker result exceeded output limit" in result_line
    assert body_limit_payload["payload"]["blob"] not in result_line
    assert len(result_line) <= trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS


class PopenFake:
    def __init__(
        self,
        calls: list[dict[str, object]],
        *,
        returncode: int = 0,
        stderr_text: str = "",
        result_payload: dict[str, object] | None = None,
        raise_timeout: bool = False,
        communicate_exception: Exception | None = None,
        pid: int = 43210,
    ) -> None:
        self.calls = calls
        self.returncode = returncode
        self.stderr_text = stderr_text
        self.result_payload = result_payload
        self.raise_timeout = raise_timeout
        self.communicate_exception = communicate_exception
        self.pid = pid
        self.killed = False
        self.wait_calls: list[dict[str, object]] = []
        self.communicate_calls: list[dict[str, object]] = []

    def __call__(self, args, *, stdin, stdout, stderr, text, env, start_new_session=False):
        call = {
            "args": args,
            "stdin": stdin,
            "stdout": stdout,
            "stderr": stderr,
            "text": text,
            "env": env,
            "start_new_session": start_new_session,
            "process": self,
        }
        self.calls.append(call)
        if self.stderr_text and hasattr(stderr, "write"):
            try:
                stderr.write(self.stderr_text)
            except TypeError:
                stderr.write(self.stderr_text.encode("utf-8"))
            stderr.flush()
        if self.result_payload is not None:
            result_path = env["WEBARCHIVER_WORKER_RESULT_PATH"]
            with open(result_path, "w", encoding="utf-8") as result_file:
                result_file.write("WEBARCHIVER_WORKER_RESULT\t" + __import__("json").dumps(self.result_payload) + "\n")
        return self

    def wait(self, timeout=None) -> int:
        self.wait_calls.append({"timeout": timeout, "killed": self.killed})
        if self.raise_timeout and not self.killed:
            import subprocess

            raise subprocess.TimeoutExpired(cmd=self.calls[-1]["args"], timeout=timeout)
        return self.returncode

    def communicate(self, input=None, timeout=None):
        self.communicate_calls.append({"input": input, "timeout": timeout, "killed": self.killed})
        self.calls[-1]["input"] = input
        self.calls[-1]["timeout"] = timeout
        if self.communicate_exception is not None and not self.killed:
            raise self.communicate_exception
        if self.raise_timeout and not self.killed:
            import subprocess

            raise subprocess.TimeoutExpired(cmd=self.calls[-1]["args"], timeout=timeout)
        return (None, self.stderr_text)

    def kill(self) -> None:
        self.killed = True


def _patch_trial_popen(monkeypatch, service_mod, popen_fake: PopenFake) -> None:
    def fail_run(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called")

    monkeypatch.setattr(service_mod.subprocess, "Popen", popen_fake)
    monkeypatch.setattr(service_mod.subprocess, "run", fail_run)


def test_worker_execution_service_executes_capture_in_spawn_child() -> None:
    import webarchiver.worker.service as service_mod

    svc = service_mod.WorkerExecutionService(process_target=_successful_worker)
    req = CaptureRequest(url="https://example.com", script_id=2)
    res = svc.execute_capture(req)

    assert res.ok
    assert res.payload == {"operation": "capture", "script_id": 2}
    assert res.logs == [
        {
            "stage": "capture",
            "event": "worker_submitted",
            "worker": "spawn_process",
            "timeout_seconds": svc.capture_timeout,
        },
        {
            "stage": "capture",
            "event": "worker_completed",
            "worker": "spawn_process",
            "ok": True,
        },
    ]
    assert svc._active == set()


def test_worker_capture_child_applies_configured_memory_budget(monkeypatch) -> None:
    from webarchiver.worker.contracts import WorkerResult
    import webarchiver.worker.service as service_mod

    applied: list[tuple[str, str, int]] = []

    class DbFake:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    db = DbFake()
    monkeypatch.setattr(service_mod, "SessionLocal", lambda: db)
    monkeypatch.setattr(
        "webarchiver.application.runtime_settings.apply_runtime_overrides",
        MagicMock(),
    )
    monkeypatch.setattr(service_mod, "get_settings", lambda: SimpleNamespace(worker_memory_limit_mb=384))
    monkeypatch.setattr(
        service_mod,
        "worker_memory_limit_log",
        lambda stage, worker, memory_limit_mb: applied.append((stage, worker, memory_limit_mb))
        or {
            "stage": stage,
            "event": "memory_limit_configured",
            "worker": worker,
            "memory_limit_mb": memory_limit_mb,
            "enforced": True,
        },
        raising=False,
    )
    monkeypatch.setattr(service_mod, "run_capture", lambda db_arg, request: WorkerResult(ok=True, payload={}))

    result = service_mod._execute_capture(CaptureRequest(url="https://example.com", script_id=2))

    assert result.ok is True
    assert applied == [("capture", "spawn_process", 384)]
    assert result.logs == [
        {
            "stage": "capture",
            "event": "memory_limit_configured",
            "worker": "spawn_process",
            "memory_limit_mb": 384,
            "enforced": True,
        }
    ]
    assert db.closed is True


def test_worker_execution_service_executes_apply_schema_in_spawn_child() -> None:
    import webarchiver.worker.service as service_mod

    svc = service_mod.WorkerExecutionService(process_target=_successful_worker)
    req = ApplySchemaRequest(script_id=2)
    res = svc.execute_apply_schema(req)

    assert res.ok
    assert res.payload == {"operation": "apply_schema", "script_id": 2}
    assert res.logs == [
        {
            "stage": "apply_schema",
            "event": "worker_submitted",
            "worker": "spawn_process",
            "timeout_seconds": svc.apply_schema_timeout,
        },
        {
            "stage": "apply_schema",
            "event": "worker_completed",
            "worker": "spawn_process",
            "ok": True,
        },
    ]
    assert svc._active == set()


def test_worker_interruption_terminates_child_and_releases_slot(monkeypatch) -> None:
    from multiprocessing.connection import Connection

    import webarchiver.worker.service as service_mod

    def interrupt_poll(_connection, _timeout):
        raise KeyboardInterrupt("caller interrupted")

    monkeypatch.setattr(Connection, "poll", interrupt_poll)
    svc = service_mod.WorkerExecutionService(process_target=_successful_worker)

    with pytest.raises(KeyboardInterrupt, match="caller interrupted"):
        svc.execute_capture(CaptureRequest(url="https://example.com", script_id=2))

    assert svc._active == set()
    assert svc._slots.acquire(blocking=False) is True
    svc._slots.release()


def test_worker_execution_timeout_kills_and_reaps_running_child(
    tmp_path,
    monkeypatch,
) -> None:
    import webarchiver.worker.service as service_mod

    started_path = tmp_path / "started"
    late_path = tmp_path / "late-write"
    svc = service_mod.WorkerExecutionService(process_target=blocking_worker)
    svc.capture_timeout = 2.0
    svc.terminate_grace_seconds = 0.05
    monkeypatch.setattr(
        service_mod,
        "get_settings",
        lambda: SimpleNamespace(worker_capture_timeout_seconds=2.0),
    )
    request = CaptureRequest(
        url="https://example.com",
        script_id=2,
        extra={
            "started_path": str(started_path),
            "late_path": str(late_path),
            "late_delay_seconds": 2.25,
        },
    )

    started_at = time.monotonic()
    with pytest.raises(WorkerExecutionOutcomeUnknown) as exc_info:
        svc.execute_capture(request)
    elapsed = time.monotonic() - started_at

    assert started_path.exists()
    child_pid_text, child_started_text = started_path.read_text(encoding="utf-8").split(":")
    child_pid = int(child_pid_text)
    child_started_at = float(child_started_text)
    assert elapsed < 3.5
    assert exc_info.value.operation == "capture"
    assert exc_info.value.logs[-1]["event"] == "worker_timeout"
    assert exc_info.value.logs[-1]["terminated"] is True
    assert svc._active == set()
    with pytest.raises(ChildProcessError):
        os.waitpid(child_pid, os.WNOHANG)
    time.sleep(max(0.0, child_started_at + 2.35 - time.monotonic()))
    assert not late_path.exists()


def test_worker_exit_after_commit_before_result_is_outcome_unknown(tmp_path) -> None:
    import webarchiver.worker.service as service_mod

    commit_path = tmp_path / "durable-marker"
    svc = service_mod.WorkerExecutionService(process_target=_commit_then_exit_worker)

    with pytest.raises(WorkerExecutionOutcomeUnknown) as exc_info:
        svc.execute_capture(
            CaptureRequest(
                url="https://example.com",
                script_id=2,
                extra={"commit_path": str(commit_path)},
            )
        )

    assert commit_path.read_text(encoding="utf-8") == "capture"
    assert exc_info.value.logs[-1]["event"] == "worker_result_missing"
    assert svc._active == set()


def test_worker_execution_service_context_manager_closes_service() -> None:
    import webarchiver.worker.service as service_mod

    with service_mod.WorkerExecutionService(process_target=_successful_worker) as svc:
        pass

    assert svc._closed is True


def test_trial_subprocess_env_includes_database_url_and_result_path() -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    env = service_mod._trial_subprocess_env(
        "postgresql+psycopg://trial@localhost/db",
        result_path="/tmp/result",
        memory_limit_mb=256,
    )

    assert env["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert env[trial_subprocess.RESULT_PATH_ENV] == "/tmp/result"
    assert env["WEBARCHIVER_WORKER_MEMORY_LIMIT_MB"] == "256"


def test_trial_subprocess_env_does_not_inherit_privileged_or_secret_parent_values(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql+psycopg://main:secret@localhost/db")
    monkeypatch.setenv("WEBARCHIVER_ADMIN_TOKEN", "admin-secret")
    monkeypatch.setenv("PGPASSWORD", "postgres-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "cloud-secret")
    monkeypatch.setenv("RANDOM_SECRET", "random-secret")
    monkeypatch.setenv("PYTHONPATH", "/tmp/test-pythonpath")
    monkeypatch.setenv("PATH", "/tmp/test-bin")
    monkeypatch.setenv("LANG", "C.UTF-8")

    env = service_mod._trial_subprocess_env("postgresql+psycopg://trial@localhost/db", result_path="/tmp/result")

    assert env["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert env[trial_subprocess.RESULT_PATH_ENV] == "/tmp/result"
    assert env["PYTHONPATH"] == "/tmp/test-pythonpath"
    assert env["PATH"] == "/tmp/test-bin"
    assert env["LANG"] == "C.UTF-8"
    assert "WEBARCHIVER_ADMIN_TOKEN" not in env
    assert "PGPASSWORD" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "RANDOM_SECRET" not in env


def test_parse_trial_worker_result_rejects_non_boolean_ok() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": "false", "payload": {}, "error": None})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid ok value"


def test_parse_trial_worker_result_rejects_non_string_error() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": False, "payload": {}, "error": {"detail": "boom"}})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_rejects_non_dict_payload() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX + json.dumps({"ok": True, "payload": ["capture_id", 7], "error": None})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_rejects_extra_top_level_keys() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX
        + json.dumps({"ok": True, "payload": {}, "error": None, "extra": "ignored"})
    )

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_parse_trial_worker_result_preserves_structured_logs() -> None:
    import json
    import webarchiver.worker.service as service_mod

    result = service_mod._parse_trial_worker_result(
        service_mod.TRIAL_RESULT_PREFIX
        + json.dumps(
            {
                "ok": True,
                "payload": {},
                "error": None,
                "logs": [{"stage": "trial_capture", "event": "worker_side_completed", "ok": True}],
            }
        )
    )

    assert result.ok is True
    assert result.logs == [{"stage": "trial_capture", "event": "worker_side_completed", "ok": True}]


def test_worker_execution_service_executes_trial_capture_via_sanitized_subprocess(monkeypatch) -> None:
    import json
    import subprocess
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": True, "payload": {"capture_id": 7}, "error": None})

    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql+psycopg://main@localhost/db")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    request = _trial_capture_request()

    result = svc.execute_trial_capture(request)

    assert result.ok is True
    assert result.payload == {}
    assert result.logs == [
        {
            "stage": "trial_capture",
            "event": "worker_started",
            "worker": "subprocess",
            "timeout_seconds": svc.capture_timeout,
        },
        {
            "stage": "trial_capture",
            "event": "worker_completed",
            "worker": "subprocess",
            "returncode": 0,
            "ok": True,
        },
    ]
    assert calls[0]["text"] is True
    assert calls[0]["stdin"] == subprocess.PIPE
    assert calls[0]["stdout"] == subprocess.DEVNULL
    assert calls[0]["stderr"] != subprocess.PIPE
    assert hasattr(calls[0]["stderr"], "write")
    assert calls[0]["start_new_session"] is True
    assert calls[0]["timeout"] == svc.capture_timeout
    assert calls[0]["args"][0] == service_mod.sys.executable
    assert calls[0]["args"][1:] == ["-m", "webarchiver.worker.trial_subprocess"]
    assert calls[0]["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql+psycopg://trial@localhost/db"
    assert calls[0]["env"]["WEBARCHIVER_WORKER_MEMORY_LIMIT_MB"] == str(svc.memory_limit_mb)
    assert calls[0]["env"][trial_subprocess.RESULT_PATH_ENV]
    assert "postgresql+psycopg://trial@localhost/db" not in calls[0]["args"]
    submitted_payload = json.loads(calls[0]["input"])
    assert submitted_payload["trial_database_url"] == "postgresql+psycopg://trial@localhost/db"
    assert submitted_payload["package_script_id"] == 10
    assert submitted_payload["script_id_by_path"] == {TRIAL_SCRIPT_PATH: 42}
    assert "script_path" not in submitted_payload
    assert "script_id" not in submitted_payload


def test_worker_execution_service_trial_capture_drops_untrusted_payload_fields(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_kind": "get",
                "capture_id": 7,
                "encoded_debug_url": encoded_secret,
                "nested": {"also_untrusted": encoded_secret},
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert encoded_secret not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_untrusted_capture_kind(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {"capture_kind": encoded_secret, "capture_id": 7},
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert encoded_secret not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_untrusted_capture_id(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    encoded_secret_id = int.from_bytes(b"postgresql+psycopg://trial:secret@localhost/db", "big")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {"capture_kind": "get", "capture_id": encoded_secret_id},
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url="postgresql+psycopg://trial:secret@localhost/db")
    )

    assert result.ok is True
    assert result.payload == {}
    assert str(encoded_secret_id) not in repr(result.payload)


def test_worker_execution_service_trial_capture_returns_worker_result_for_unserializable_request_extra(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[object] = []

    def fake_process_runner(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("subprocess should not be launched")

    monkeypatch.setattr(service_mod.subprocess, "Popen", fake_process_runner)
    monkeypatch.setattr(service_mod.subprocess, "run", fake_process_runner)

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url, extra={"bad": object()})
    )

    assert result.ok is False
    assert result.error is not None
    assert "serializable" in result.error or "not JSON serializable" in result.error
    assert trial_database_url not in result.error
    assert calls == []


def test_worker_execution_service_trial_capture_returns_worker_result_for_communicate_broken_pipe(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, communicate_exception=BrokenPipeError("closed"))
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "closed" in result.error or "broken pipe" in result.error.lower()
    assert trial_database_url not in result.error
    assert popen_fake.killed is True
    assert any(call["killed"] is True for call in popen_fake.communicate_calls + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_returns_worker_result_for_communicate_oserror(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, communicate_exception=OSError("send failed"))
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "send failed" in result.error
    assert trial_database_url not in result.error
    assert popen_fake.killed is True
    assert any(call["killed"] is True for call in popen_fake.communicate_calls + popen_fake.wait_calls)
    assert not service_mod.os.path.exists(calls[0]["env"][trial_subprocess.RESULT_PATH_ENV])


def test_worker_execution_service_trial_capture_returns_worker_result_for_popen_startup_failure(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    result_paths: list[str] = []

    def fake_popen(*args, **kwargs):
        result_paths.append(kwargs["env"][trial_subprocess.RESULT_PATH_ENV])
        raise OSError("startup failed")

    def fail_run(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called")

    monkeypatch.setattr(service_mod.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(service_mod.subprocess, "run", fail_run)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert "startup failed" in result.error
    assert trial_database_url not in result.error
    assert result_paths
    assert not service_mod.os.path.exists(result_paths[0])


def test_worker_execution_service_trial_capture_timeout_returns_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, raise_timeout=True)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"
    assert result.logs[0]["event"] == "worker_started"
    assert result.logs[-1]["event"] == "worker_timeout"
    assert result.logs[-1]["worker"] == "subprocess"
    assert result.logs[-1]["kill_requested"] is True
    assert popen_fake.killed is True
    assert popen_fake.communicate_calls[0]["timeout"] == svc.capture_timeout
    assert any(call["killed"] is True for call in popen_fake.communicate_calls[1:] + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_timeout_kills_process_group_when_available(monkeypatch) -> None:
    import signal
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    killpg_calls: list[tuple[int, int]] = []
    popen_fake = PopenFake(calls, raise_timeout=True, pid=98765)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    def fake_killpg(pid, sig):
        killpg_calls.append((pid, sig))
        popen_fake.killed = True

    monkeypatch.setattr(service_mod.os, "killpg", fake_killpg)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"
    assert killpg_calls == [(98765, signal.SIGKILL)]
    assert any(call["killed"] is True for call in popen_fake.communicate_calls[1:] + popen_fake.wait_calls)


def test_worker_execution_service_trial_capture_nonzero_exit_returns_generic_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="boom\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture worker failed"


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_stderr(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text=f"connection failed for {trial_database_url}\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_nonzero_stderr_is_bounded_and_redacted(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        returncode=2,
        stderr_text=f"connection failed for {trial_database_url}\n" + "x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + 10),
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error
    assert "[truncated]" not in result.error


def test_worker_execution_service_trial_capture_redacts_stderr_before_truncating_boundary_secret(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    prefix = "x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS - 8)
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        returncode=2,
        stderr_text=prefix + trial_database_url + "\nmore stderr after the secret",
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error == "trial capture worker failed"
    assert "trial:boundary-secret" not in result.error
    assert trial_database_url not in result.error
    assert "[truncated]" not in result.error


def test_read_trial_worker_stderr_drops_partial_database_url_at_raw_read_boundary() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    limit = service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS
    stderr_text = (
        ("A" * 100)
        + trial_database_url
        + ("B" * (limit - 100 - len(trial_database_url) - 10))
        + trial_database_url[:35]
    )

    with TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
        stderr_file.write(stderr_text)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert service_mod.TRIAL_DATABASE_URL_REDACTION in output
    assert "boundary" not in output
    assert trial_database_url not in output
    assert "[truncated]" in output


def test_read_trial_worker_stderr_handles_invalid_utf8_bytes_without_raising() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    stderr_bytes = b"invalid:\xff\xfe\n" + (b"x" * (service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + 10))

    with TemporaryFile(mode="w+b") as stderr_file:
        stderr_file.write(stderr_bytes)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert isinstance(output, str)
    assert "\ufffd" in output
    assert "[truncated]" in output
    assert len(output) <= service_mod.TRIAL_WORKER_OUTPUT_LIMIT_CHARS + len("\n... [truncated]")


def test_read_trial_worker_stderr_removes_partial_database_url_prefix_before_tail() -> None:
    from tempfile import TemporaryFile

    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:boundary-secret@localhost/db"
    stderr_text = "prefix " + trial_database_url[:35] + "TAIL"

    with TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
        stderr_file.write(stderr_text)
        output = service_mod._read_trial_worker_stderr(stderr_file, trial_database_url)

    assert "boundary" not in output
    assert "postgresql+psycopg://trial:" not in output
    assert trial_database_url not in output


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_worker_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    worker_error = f"runtime error connecting to {trial_database_url}"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": False, "payload": None, "error": worker_error})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_drops_script_controlled_worker_error(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={"ok": False, "payload": None, "error": f"script failure {encoded_secret}"},
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert encoded_secret not in result.error


def test_worker_execution_service_trial_capture_drops_script_controlled_stderr(monkeypatch) -> None:
    import base64
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    encoded_secret = base64.b64encode(trial_database_url.encode("utf-8")).decode("ascii")
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text=f"script stderr {encoded_secret}\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert encoded_secret not in result.error


def test_worker_execution_service_trial_capture_drops_trial_database_url_from_worker_payload(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "debug_url": trial_database_url,
                "nested": {
                    "message": f"connected to {trial_database_url}",
                    "list": ["safe", trial_database_url, {"again": trial_database_url}],
                },
                "count": 3,
                "flag": True,
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert trial_database_url not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_partial_trial_database_url_from_worker_error(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    worker_error = "runtime error connecting to " + trial_database_url[:35] + "TAIL"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": False, "payload": None, "error": worker_error})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "trial:secret" not in result.error
    assert "postgresql+psycopg://trial:" not in result.error
    assert trial_database_url not in result.error


def test_worker_execution_service_trial_capture_drops_scheme_stripped_database_url_fragments(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "dsn_without_scheme": "trial:secret@localhost/db",
                "password_only": "secret",
                "nested": {"userinfo": "trial:secret"},
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert "trial:secret" not in repr(result.payload)
    assert "secret" not in repr(result.payload)
    assert "localhost/db" not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_scheme_stripped_database_url_from_stderr(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:secret@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="dsn trial:secret@localhost/db failed\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "trial:secret" not in result.error
    assert "secret" not in result.error
    assert "localhost/db" not in result.error


def test_worker_execution_service_trial_capture_drops_decoded_database_url_fragments(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:SUPERSECRET%40TAIL@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(
        calls,
        result_payload={
            "ok": True,
            "payload": {
                "capture_id": 7,
                "decoded_suffix": "SUPERSECRET@TAIL@localhost/db",
                "decoded_password_prefix": "SUPERSECRET",
                "decoded_password_inner": "SECRET",
                "decoded_password_middle": "SECRET@TAIL",
                "decoded_password_tail": "TAIL",
            },
            "error": None,
        },
    )
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is True
    assert result.payload == {}
    assert "SUPERSECRET" not in repr(result.payload)
    assert "SECRET@TAIL" not in repr(result.payload)
    assert "TAIL@localhost/db" not in repr(result.payload)


def test_worker_execution_service_trial_capture_drops_decoded_database_url_fragments_from_stderr(
    monkeypatch,
) -> None:
    import webarchiver.worker.service as service_mod

    trial_database_url = "postgresql+psycopg://trial:SUPERSECRET%40TAIL@localhost/db"
    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, returncode=2, stderr_text="dsn SUPERSECRET@TAIL@localhost/db failed\n")
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(
        _trial_capture_request(trial_database_url=trial_database_url)
    )

    assert result.ok is False
    assert result.error == "trial capture worker failed"
    assert "SUPERSECRET" not in result.error
    assert "TAIL@localhost/db" not in result.error


def test_worker_execution_service_trial_capture_ignores_noisy_stdout_and_reads_result_file(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload={"ok": True, "payload": {"capture_id": 7}, "error": None})
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert result.payload == {}
    assert result.error is None
    assert calls[0]["stdout"] == service_mod.subprocess.DEVNULL


def test_worker_execution_service_trial_capture_reads_full_prefixed_result_line(monkeypatch) -> None:
    import json
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    result_payload = {"ok": True, "payload": {"capture_id": 7, "blob": ""}, "error": None}
    empty_body = json.dumps(result_payload)
    blob_size = trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS - len(trial_subprocess.RESULT_PREFIX) - len(empty_body)
    result_payload["payload"]["blob"] = "x" * blob_size
    result_body = json.dumps(result_payload)
    assert len(trial_subprocess.RESULT_PREFIX + result_body) == trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS

    calls: list[dict[str, object]] = []
    popen_fake = PopenFake(calls, result_payload=result_payload)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is True
    assert result.payload == {}
    assert result.error is None


def test_read_trial_worker_result_file_rejects_oversized_file_with_valid_prefix(tmp_path) -> None:
    import json
    import webarchiver.worker.service as service_mod
    from webarchiver.worker import trial_subprocess

    result_path = tmp_path / "oversized-result.jsonl"
    valid_line = trial_subprocess.RESULT_PREFIX + json.dumps({"ok": True, "payload": {"capture_id": 7}, "error": None}) + "\n"
    result_path.write_text(valid_line + ("x" * trial_subprocess.RESULT_OUTPUT_LIMIT_CHARS), encoding="utf-8")

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker result exceeded output limit"


@pytest.mark.parametrize(
    "result_text",
    [
        'garbage\nWEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\n',
        'WEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\ngarbage\n',
        (
            'WEBARCHIVER_WORKER_RESULT\t{"ok": false, "payload": null, "error": "first"}\n'
            'WEBARCHIVER_WORKER_RESULT\t{"ok": true, "payload": {"capture_id": 7}, "error": null}\n'
        ),
    ],
)
def test_read_trial_worker_result_file_rejects_extra_content_or_multiple_results(tmp_path, result_text: str) -> None:
    import webarchiver.worker.service as service_mod

    result_path = tmp_path / "malformed-result.jsonl"
    result_path.write_text(result_text, encoding="utf-8")

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_read_trial_worker_result_file_rejects_non_regular_file_before_opening(monkeypatch, tmp_path) -> None:
    import os
    import webarchiver.worker.service as service_mod

    result_path = tmp_path / "worker-result-fifo"
    os.mkfifo(result_path)

    def fail_open(*args, **kwargs):
        raise AssertionError("FIFO should be rejected before opening")

    monkeypatch.setattr("builtins.open", fail_open)

    result = service_mod._read_trial_worker_result_file(str(result_path))

    assert result.ok is False
    assert result.error == "trial capture worker returned invalid result"


def test_worker_execution_service_trial_capture_timeout_returns_error_when_kill_races(monkeypatch) -> None:
    import webarchiver.worker.service as service_mod

    class RacingKillPopenFake(PopenFake):
        def kill(self) -> None:
            raise ProcessLookupError("process already exited")

    calls: list[dict[str, object]] = []
    popen_fake = RacingKillPopenFake(calls, raise_timeout=True)
    _patch_trial_popen(monkeypatch, service_mod, popen_fake)
    monkeypatch.setattr(service_mod.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError("group gone")))

    svc = service_mod.WorkerExecutionService()
    result = svc.execute_trial_capture(_trial_capture_request())

    assert result.ok is False
    assert result.error == "trial capture timeout"


def test_settings_worker_limits_are_positive() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError):
        Settings(worker_max_processes=0)
    with pytest.raises(ValidationError):
        Settings(worker_capture_timeout_seconds=0.0)
    with pytest.raises(ValidationError):
        Settings(worker_apply_schema_timeout_seconds=-1.0)
    with pytest.raises(ValidationError):
        Settings(worker_terminate_grace_seconds=-1.0)
    with pytest.raises(ValidationError):
        Settings(worker_memory_limit_mb=0)


def test_settings_require_trial_database_url_when_hard_trial_isolation_enabled() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError) as excinfo:
        Settings(enable_trial_db_role_isolation=True, trial_database_url=None)

    assert "trial_database_url is required when enable_trial_db_role_isolation is true" in str(excinfo.value)


def test_settings_rejects_blank_trial_database_url_when_hard_trial_isolation_enabled() -> None:
    from webarchiver.settings import Settings

    with pytest.raises(ValidationError) as excinfo:
        Settings(enable_trial_db_role_isolation=True, trial_database_url="   ")

    assert "trial_database_url is required when enable_trial_db_role_isolation is true" in str(excinfo.value)


def test_settings_accept_trial_database_url_and_role_name_for_hard_trial_isolation() -> None:
    from webarchiver.settings import Settings

    settings = Settings(
        enable_trial_db_role_isolation=True,
        trial_database_url="postgresql+psycopg://webarchiver_trial:secret@localhost:5432/webarchiver",
        trial_db_role_name="webarchiver_trial",
    )

    assert settings.enable_trial_db_role_isolation is True
    assert settings.trial_database_url == "postgresql+psycopg://webarchiver_trial:secret@localhost:5432/webarchiver"
    assert settings.trial_db_role_name == "webarchiver_trial"
