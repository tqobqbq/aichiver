from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    ReplayUrlkeyIndexPersistenceError,
)
from webarchiver.script_runtime.binding import (
    CaptureRecordWriteReceipt,
    CaptureRecordWriteRequest,
    PLATFORM_STORE_RECEIPT,
    RecordedCapture,
    RecordPersistenceIdentity,
    ScriptRecordPersistenceError,
    ScriptRuntime,
    current_runtime,
    record_persistence_identity,
)
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.script_runtime.result_envelope import project_capture_result


def _worker_capture_payload(
    capture_id: object = 77,
    *,
    capture_kind: object = "get",
    evidence: object = None,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "capture": {
            "kind": capture_kind,
            "id": capture_id,
            "evidence": {} if evidence is None else evidence,
        },
    }


def _empty_script_runtime(
    db: object,
    *,
    discovery_enabled: bool = True,
) -> ScriptRuntime:
    return ScriptRuntime(
        db=db,  # type: ignore[arg-type]
        script_id=7,
        script_path="/tmp/generated.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
        discovery_enabled=discovery_enabled,
    )


def _record_row(row_id: int, *, title: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=row_id,
        apex_domain_id=1,
        site_package_id=2,
        script_id=7,
        source_url=f"https://example.com/{row_id}",
        record_key=f"row:{row_id}",
        record_type="test",
        stage="production",
        staging_run_id="",
        record_json={"title": title or f"row {row_id}"},
        artifact_refs_json=None,
        is_deleted=False,
        deleted_at=None,
    )


def test_script_execution_service_exists() -> None:
    service = ScriptExecutionService()
    assert service is not None


def test_execute_url_method_exists() -> None:
    service = ScriptExecutionService()
    assert callable(service.execute_url)


def test_route_resolver_rechecks_apex_folder_without_ttl_cache() -> None:
    from webarchiver.script_runtime.routing import RouteResolver

    db = MagicMock()
    db.query.return_value.filter.return_value.scalar.side_effect = [7, 9]
    resolver = RouteResolver("/scripts")

    assert resolver._folder_id(db, "https://example.com/first", None) == 7
    assert resolver._folder_id(db, "https://example.com/second", None) == 9
    assert db.query.call_count == 2


def test_execute_url_routes_through_default_zero_folder() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=5, apex_hostname="example.com", route_script_id=0)
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=0, script_path="/scripts/site_packages/0/0.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    router = SimpleNamespace(route_url=lambda url: "0.py")
    service = ScriptExecutionService(
        get_script_root_fn=lambda: Path("/scripts"),
        load_script_module_fn=MagicMock(return_value=router),
    )
    service._site_ai_execution = lambda: SimpleNamespace(
        execute_controlled_apex=lambda *a, **k: None,
        try_execute_route_script=lambda *a, **k: None,
    )
    expected = object()
    execute_with_script_calls: list[tuple[object, str, int, str]] = []

    def execute_with_script(db_arg, *, url, script_id, script_path=None, **kwargs):
        execute_with_script_calls.append((db_arg, url, script_id, script_path))
        return expected

    service.execute_with_script = execute_with_script

    result = service.execute_url(db, "https://example.com")

    assert result is expected
    assert execute_with_script_calls == [(db, "https://example.com", 0, "/scripts/site_packages/0/0.py")]
    script_filter = script_query.filter.call_args.args[0]
    assert getattr(script_filter.left, "key", None) == "script_path"
    assert script_filter.right.value == "/scripts/site_packages/0/0.py"


def test_default_route_rejects_unregistered_noncanonical_script(monkeypatch) -> None:
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    ensure_default = MagicMock(return_value=SimpleNamespace(id=0, script_path="/scripts/site_packages/0/0.py"))
    monkeypatch.setattr(
        "webarchiver.application.script_execution.ensure_default_route_script_registration",
        ensure_default,
    )
    service = ScriptExecutionService(
        get_script_root_fn=lambda: Path("/scripts"),
        load_script_module_fn=MagicMock(return_value=SimpleNamespace(route_url=lambda url: "5.py")),
    )
    service.execute_with_script = MagicMock()

    with pytest.raises(ScriptNotFoundError, match="Script not registered for routed path"):
        service.execute_route_folder(db, url="https://example.com", route_script_id=0)

    ensure_default.assert_not_called()
    service.execute_with_script.assert_not_called()


def test_default_render_rejects_unregistered_noncanonical_script(monkeypatch) -> None:
    apex = SimpleNamespace(id=5, apex_hostname="example.com", route_script_id=0)
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = None
    db = MagicMock()
    db.query.side_effect = [apex_query, script_query]
    ensure_default = MagicMock()
    monkeypatch.setattr(
        "webarchiver.application.script_execution.ensure_default_route_script_registration",
        ensure_default,
    )
    load_module = MagicMock(return_value=SimpleNamespace(route_url=lambda url: "5.py"))
    service = ScriptExecutionService(
        extract_apex_domain_fn=lambda url: "example.com",
        get_script_root_fn=lambda: Path("/scripts"),
        load_script_module_fn=load_module,
    )

    with pytest.raises(ScriptNotFoundError, match="Script not registered for routed path"):
        service._render_no_script(db, url="https://example.com")

    ensure_default.assert_not_called()
    load_module.assert_called_once_with("/scripts/site_packages/0/router.py")


def test_execute_with_script_can_run_versioned_capture_in_worker_boundary(
    monkeypatch,
) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload=_worker_capture_payload(
            evidence={
                "saved_information_summary": {"saved_record_count": 999},
            }
        ),
        logs=[{"stage": "capture", "event": "worker_completed"}],
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    load_script_module = MagicMock(side_effect=AssertionError("generated trial capture must not load in parent"))
    service = ScriptExecutionService(worker_execution=worker, load_script_module_fn=load_script_module)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=True),
    )

    result = service.execute_with_script(db, url="https://example.com", script_id=7, use_worker=True)

    assert result.capture_id == 77
    assert result.capture_kind == "get"
    assert result.script_id == 7
    assert result.script_path == "/tmp/generated.py"
    assert result.saved_record_count is None
    assert "saved_information_summary" not in result.result
    assert result.worker_logs == [{"stage": "capture", "event": "worker_completed"}]
    load_script_module.assert_not_called()
    worker.execute_capture.assert_called_once()
    request = worker.execute_capture.call_args.args[0]
    assert request.url == "https://example.com"
    assert request.script_id == 7


def test_worker_boundary_rejects_inexact_capture_id() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload=_worker_capture_payload(1.9),
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    service = ScriptExecutionService(worker_execution=worker)

    with pytest.raises(
        ReplayCaptureIdentityMismatchError,
        match="invalid capture identity",
    ):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            use_worker=True,
        )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"capture_id": 77, "capture_kind": "get"}, "protocol envelope"),
        ({"schema_version": 2, "capture": None}, "schema_version"),
        ({"schema_version": True, "capture": None}, "schema_version"),
        (
            {"schema_version": 1, "capture": None, "extra": True},
            "protocol envelope",
        ),
        (
            {
                "schema_version": 1,
                "capture": {"kind": "get", "id": 77},
            },
            "capture envelope",
        ),
        (
            {
                "schema_version": 1,
                "capture": {
                    "kind": "get",
                    "id": 77,
                    "evidence": {"capture_id": 77},
                },
            },
            "duplicated control identity",
        ),
        (
            {
                "schema_version": 1,
                "capture": {"kind": "get", "id": "77", "evidence": {}},
            },
            "invalid capture identity",
        ),
    ],
)
def test_worker_boundary_rejects_noncanonical_envelopes(payload, message) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(ok=True, payload=payload)
    service = ScriptExecutionService(worker_execution=worker)

    with pytest.raises(RuntimeError, match=message):
        service.execute_with_script(
            MagicMock(),
            url="https://example.com",
            script_id=7,
            script_path="/tmp/generated.py",
            use_worker=True,
        )


def test_worker_boundary_accepts_canonical_no_capture_envelope() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload={"schema_version": 1, "capture": None},
    )
    service = ScriptExecutionService(worker_execution=worker)

    result = service.execute_with_script(
        MagicMock(),
        url="https://example.com",
        script_id=7,
        script_path="/tmp/generated.py",
        use_worker=True,
    )

    assert result.capture_kind is None
    assert result.capture_id is None
    assert result.result == {}


@pytest.mark.parametrize(
    ("worker_error", "error_type", "message"),
    [
        (
            "replay_persistence_failed:commit failed",
            ReplayUrlkeyIndexPersistenceError,
            "commit failed",
        ),
        (
            "capture_identity_mismatch:wrong URL",
            ReplayCaptureIdentityMismatchError,
            "wrong URL",
        ),
    ],
)
def test_worker_boundary_preserves_non_durable_error_classification(
    worker_error,
    error_type,
    message,
) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(ok=False, error=worker_error)
    service = ScriptExecutionService(worker_execution=worker)

    with pytest.raises(error_type, match=message):
        service.execute_with_script(
            MagicMock(),
            url="https://example.com",
            script_id=7,
            script_path="/tmp/generated.py",
            use_worker=True,
        )


def test_worker_boundary_propagates_outcome_unknown_without_downgrade() -> None:
    from webarchiver.worker.contracts import WorkerExecutionOutcomeUnknown

    unknown = WorkerExecutionOutcomeUnknown(
        "capture",
        "child exited after a possible commit",
    )
    worker = MagicMock()
    worker.execute_capture.side_effect = unknown
    service = ScriptExecutionService(worker_execution=worker)

    with pytest.raises(WorkerExecutionOutcomeUnknown) as exc_info:
        service.execute_with_script(
            MagicMock(),
            url="https://example.com",
            script_id=7,
            script_path="/tmp/generated.py",
            use_worker=True,
        )

    assert exc_info.value is unknown


def test_execute_with_script_worker_keeps_discovery_policy_out_of_extra(
    monkeypatch,
) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload=_worker_capture_payload(),
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    service = ScriptExecutionService(worker_execution=worker)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=True),
    )

    service.execute_with_script(
        db,
        url="https://example.com",
        script_id=7,
        use_worker=True,
        discover=False,
    )

    request = worker.execute_capture.call_args.args[0]
    assert request.discover is False
    assert "discover" not in request.extra


def test_execute_with_script_ignores_explicit_child_recorded_capture_return(monkeypatch) -> None:
    persisted = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": "get", "capture_id": 77, "artifact_id": 12},
    )
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/generated.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )

    def capture_url(**_kwargs):
        child = runtime.child(
            script_id=8,
            script_path="/tmp/child.py",
            action="capture",
            url="https://example.com",
        )
        child.record_platform_store(recorded)
        return recorded

    fake_module = SimpleNamespace(
        __file__="/tmp/generated.py",
        capture_url=MagicMock(side_effect=capture_url),
    )
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(return_value=fake_module),
    )
    service._runtime = MagicMock(return_value=runtime)

    result = service.execute_with_script(
        db,
        url="https://example.com",
        script_id=7,
        script_path="/tmp/generated.py",
        is_trial=True,
        trial_run_id=11,
    )

    assert result.capture_id is None
    assert result.capture_kind is None
    assert result.result == {}
    assert result.is_trial is True
    assert result.trial_run_id == 11
    db.commit.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False
    persisted.assert_called_once_with(db, capture_kind="get", capture_id=77)
    fake_module.capture_url.assert_called_once_with(script_id=7, url="https://example.com")


def test_execute_with_script_commits_platform_store_from_ignored_child(monkeypatch) -> None:
    persisted = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": "get", "capture_id": 77},
    )
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/parent.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )

    def capture_url(**_kwargs):
        child = runtime.child(
            script_id=8,
            script_path="/tmp/child.py",
            action="capture",
            url="https://example.com/child",
        )
        child.record_platform_store(recorded)
        return None

    fake_module = SimpleNamespace(
        __file__="/tmp/parent.py",
        capture_url=MagicMock(side_effect=capture_url),
    )
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))
    service._runtime = MagicMock(return_value=runtime)

    result = service.execute_with_script(
        db,
        url="https://example.com",
        script_id=7,
        script_path="/tmp/parent.py",
    )

    assert result.capture_id is None
    db.commit.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False
    persisted.assert_called_once_with(db, capture_kind="get", capture_id=77)


def test_execute_with_script_rolls_back_forged_pending_platform_store(monkeypatch) -> None:
    persisted = MagicMock(return_value=False)
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    forged = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": "get", "capture_id": 77},
    )
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/forged-store.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )

    def capture_url(**_kwargs):
        runtime.record_platform_store(forged)
        return forged

    fake_module = SimpleNamespace(
        __file__="/tmp/forged-store.py",
        capture_url=MagicMock(side_effect=capture_url),
    )
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))
    service._runtime = MagicMock(return_value=runtime)

    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match=r"Capture\+Replay proof"):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/forged-store.py",
        )

    persisted.assert_called_once_with(
        db,
        capture_kind="get",
        capture_id=77,
        expected_url="https://example.com",
        lock_for_settlement=False,
    )
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False


@pytest.mark.parametrize(
    "failure_type",
    (RuntimeError, KeyboardInterrupt),
    ids=("exception", "base_exception"),
)
def test_execute_with_script_projects_before_platform_commit(
    monkeypatch,
    failure_type,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/project-before-commit.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
    )

    def capture_url(**_kwargs):
        runtime.record_platform_store(recorded)
        return recorded

    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/project-before-commit.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "webarchiver.application.script_execution.project_capture_result",
        MagicMock(side_effect=failure_type("projection failed")),
    )

    with pytest.raises(failure_type, match="projection failed"):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/project-before-commit.py",
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False


def test_execute_with_script_uses_typed_record_receipt_before_projection_and_commit(
    monkeypatch,
) -> None:
    events: list[str] = []
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={
            "page_topic_score": 3,
            "saved_information_summary": {"saved_record_count": 999},
        },
    )
    db = MagicMock()
    persisted_rows = [_record_row(41), _record_row(42)]
    db.scalars.return_value.all.return_value = persisted_rows
    db.commit.side_effect = lambda: events.append("commit")

    receipt = CaptureRecordWriteReceipt(
        evidence={"page_topic_score": 3},
        record_count=2,
        saved_record_count=2,
        record_identities=tuple(
            record_persistence_identity(row) for row in persisted_rows
        ),
    )

    def write_record(request: CaptureRecordWriteRequest) -> CaptureRecordWriteReceipt:
        events.append("writer")
        assert isinstance(request, CaptureRecordWriteRequest)
        assert request.capture_kind == "get"
        assert request.capture_id == 77
        assert request.record_view == {"body": "internal"}
        assert request.stored_artifact_ids == (12,)
        assert request.evidence["saved_information_summary"] == {
            "saved_record_count": 999
        }
        return receipt

    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/capture-record-writer.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
        capture_record_writer=write_record,
    )

    def capture_url(**_kwargs):
        events.append("capture")
        bound_runtime = current_runtime()
        assert bound_runtime is runtime
        bound_runtime.record_stored_artifact_id(12)
        bound_runtime.record_platform_store(recorded)
        stored = bound_runtime.write_capture_record(
            recorded,
            {"body": "internal"},
        )
        assert stored.result == {"page_topic_score": 3}

    def proof(*_args, **_kwargs):
        events.append("proof")
        return True

    def root_proof(*_args, **_kwargs):
        events.append("root-proof")
        return True

    def project(evidence, **kwargs):
        events.append("project")
        assert "record_view" not in evidence
        assert "saved_records" not in evidence
        assert kwargs["trusted_saved_record_count"] == 2
        return project_capture_result(evidence, **kwargs)

    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/capture-record-writer.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        proof,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        root_proof,
    )
    monkeypatch.setattr(
        "webarchiver.application.script_execution.project_capture_result",
        project,
    )

    result = service.execute_with_script(
        db,
        url="https://example.com",
        script_id=7,
        script_path="/tmp/capture-record-writer.py",
        capture_record_writer=write_record,
    )

    assert result.saved_record_count == 2
    assert result.result == {
        "capture_kind": "get",
        "capture_id": 77,
        "page_topic_score": 3,
        "reused": False,
        "saved_information_summary": {"saved_record_count": 2},
    }
    assert events == [
        "capture",
        "writer",
        "proof",
        "project",
        "root-proof",
        "commit",
    ]
    assert not hasattr(receipt, "record_view")
    assert not hasattr(receipt, "records")
    assert receipt.saved_record_count == len(receipt.record_identities)
    assert runtime.record_uow.pending_records == []
    service._runtime.assert_called_once_with(
        db,
        script_id=7,
        script_path="/tmp/capture-record-writer.py",
        discovery_enabled=True,
        capture_record_writer=write_record,
    )


def test_execute_with_script_record_writer_failure_rolls_back_before_projection_and_commit(
    monkeypatch,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/capture-record-writer-failure.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
    )

    writer = MagicMock(side_effect=RuntimeError("record writer failed"))
    runtime.capture_record_writer = writer

    def capture_url(**_kwargs):
        bound_runtime = current_runtime()
        assert bound_runtime is runtime
        bound_runtime.record_platform_store(recorded)
        bound_runtime.write_capture_record(recorded, {"body": "private"})

    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/capture-record-writer-failure.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    capture_proof = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        capture_proof,
    )
    projector = MagicMock()
    monkeypatch.setattr(
        "webarchiver.application.script_execution.project_capture_result",
        projector,
    )

    with pytest.raises(RuntimeError, match="record writer failed"):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/capture-record-writer-failure.py",
            capture_record_writer=writer,
        )

    writer.assert_called_once()
    capture_proof.assert_not_called()
    projector.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False
    assert runtime.record_uow.pending_records == []


@pytest.mark.parametrize("private_key", ["record_view", "saved_records"])
def test_runtime_record_writer_rejects_private_payload_in_receipt(
    private_key: str,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    runtime = _empty_script_runtime(MagicMock())
    runtime.capture_record_writer = lambda _request: CaptureRecordWriteReceipt(
        evidence={private_key: {"body": "must stay private"}},
        record_count=1,
        saved_record_count=1,
        record_identities=(RecordPersistenceIdentity(41, "a" * 32),),
    )

    with pytest.raises(ValueError, match="leaked private record payloads"):
        runtime.write_capture_record(recorded, {"body": "private"})

    assert runtime.capture_record_receipt is None
    assert runtime.record_uow.pending_records == []


def test_execute_with_script_rejects_missing_record_receipt_row_before_commit(
    monkeypatch,
) -> None:
    recorded = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
    )
    db = MagicMock()
    db.scalars.return_value.all.return_value = []

    def write_record(_request: CaptureRecordWriteRequest) -> CaptureRecordWriteReceipt:
        return CaptureRecordWriteReceipt(
            evidence={},
            record_count=1,
            saved_record_count=1,
            record_identities=(RecordPersistenceIdentity(41, "a" * 32),),
        )

    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/missing-record-row.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(
            flush=MagicMock(return_value={}),
            clear=MagicMock(),
        ),
        rate_limiter=object(),
        capture_record_writer=write_record,
    )

    def capture_url(**_kwargs):
        runtime.record_platform_store(recorded)
        runtime.write_capture_record(recorded, {"body": "private"})

    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/missing-record-row.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        lambda *_args, **_kwargs: True,
    )

    with pytest.raises(
        ScriptRecordPersistenceError,
        match="missing an active database row",
    ):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/missing-record-row.py",
            capture_record_writer=write_record,
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()
    assert runtime.persistence_uow.has_pending_platform_store is False
    assert runtime.record_uow.pending_records == []


def test_execute_with_script_rejects_capture_record_writer_at_worker_boundary() -> None:
    worker = MagicMock()
    service = ScriptExecutionService(worker_execution=worker)
    writer = MagicMock()

    with pytest.raises(ValueError, match="in-process record writer"):
        service.execute_with_script(
            MagicMock(),
            url="https://example.com",
            script_id=7,
            script_path="/tmp/worker.py",
            use_worker=True,
            capture_record_writer=writer,
        )

    writer.assert_not_called()
    worker.execute_capture.assert_not_called()


def test_execute_with_script_ignores_fabricated_receipt_but_settles_root() -> None:
    fabricated = RecordedCapture(
        kind="get",
        id=77,
        persistence_receipt=PLATFORM_STORE_RECEIPT,
        result={"capture_kind": "get", "capture_id": 77},
    )
    fake_runtime = _empty_script_runtime(MagicMock())
    fake_module = SimpleNamespace(
        __file__="/tmp/fabricated.py",
        capture_url=MagicMock(return_value=fabricated),
    )
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))
    service._runtime = MagicMock(return_value=fake_runtime)
    db = fake_runtime.db

    result = service.execute_with_script(db, url="https://example.com", script_id=7)

    assert result.capture_id is None
    assert result.capture_kind is None
    assert result.result == {}
    assert fake_runtime.persistence_uow.has_pending_platform_store is False
    db.commit.assert_called_once_with()


def test_execute_with_script_rejects_runtime_capture_without_platform_receipt() -> None:
    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/untrusted-runtime.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )

    def capture_url(**_kwargs):
        runtime.record_capture(RecordedCapture(kind="get", id=77))

    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/untrusted-runtime.py",
                capture_url=capture_url,
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)

    with pytest.raises(
        ReplayUrlkeyIndexPersistenceError,
        match="platform store receipt",
    ):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/untrusted-runtime.py",
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_execute_with_script_commits_auxiliary_writes_with_reused_capture(monkeypatch) -> None:
    from scripts.system.script_base import ScriptBase

    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/reuse.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )
    decision = SimpleNamespace(capture_id=23, action="reuse", reason="fresh")
    auxiliary = object()

    def capture_url(**_kwargs):
        db.add(auxiliary)
        return ScriptBase()._record_reused_capture(7, decision)

    fake_module = SimpleNamespace(
        __file__="/tmp/reuse.py",
        capture_url=capture_url,
    )
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))
    service._runtime = MagicMock(return_value=runtime)
    persisted = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    monkeypatch.setattr(
        "webarchiver.script_runtime.binding.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=True),
    )

    result = service.execute_with_script(db, url="https://example.com", script_id=7)

    assert result.capture_id == 23
    assert result.capture_kind == "get"
    assert result.result["reused"] is True
    assert runtime.persistence_uow.has_pending_platform_store is False
    db.add.assert_called_once_with(auxiliary)
    db.commit.assert_called_once_with()
    persisted.assert_called_once_with(
        db,
        capture_kind="get",
        capture_id=23,
        expected_url="https://example.com",
        lock_for_settlement=True,
    )


def test_execute_with_script_rejects_reuse_without_db_proof(monkeypatch) -> None:
    from scripts.system.script_base import ScriptBase

    db = MagicMock()
    runtime = ScriptRuntime(
        db=db,
        script_id=7,
        script_path="/tmp/reuse.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        rate_limiter=object(),
    )
    decision = SimpleNamespace(capture_id=23, action="reuse", reason="fresh")
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(
            return_value=SimpleNamespace(
                __file__="/tmp/reuse.py",
                capture_url=lambda **_kwargs: ScriptBase()._record_reused_capture(
                    7,
                    decision,
                ),
            )
        )
    )
    service._runtime = MagicMock(return_value=runtime)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=False),
    )

    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="reuse capture"):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            script_path="/tmp/reuse.py",
        )

    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


def test_execute_with_script_ignores_authored_capture_dict() -> None:
    fake_runtime = _empty_script_runtime(MagicMock())
    fake_module = SimpleNamespace(
        __file__="/tmp/legacy.py",
        capture_url=MagicMock(
            return_value={
                "capture_kind": "get",
                "capture_id": 77,
            }
        ),
    )
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))
    service._runtime = MagicMock(return_value=fake_runtime)

    db = fake_runtime.db
    result = service.execute_with_script(db, url="https://example.com", script_id=7)

    assert result.capture_id is None
    assert result.capture_kind is None
    assert result.result == {}
    db.commit.assert_called_once_with()


def test_execute_with_script_worker_accepts_db_verified_capture_envelope(
    monkeypatch,
) -> None:
    from webarchiver.worker.contracts import WorkerResult

    persisted = MagicMock(return_value=True)
    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        persisted,
    )
    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload=_worker_capture_payload(evidence={"artifact_id": 12}),
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    service = ScriptExecutionService(worker_execution=worker)

    result = service.execute_with_script(db, url="https://example.com", script_id=7, use_worker=True)

    assert result.capture_id == 77
    assert result.capture_kind == "get"
    assert result.result == {
        "capture_kind": "get",
        "capture_id": 77,
        "artifact_id": 12,
    }
    persisted.assert_called_once_with(
        db,
        capture_kind="get",
        capture_id=77,
        expected_url="https://example.com",
    )


def test_execute_with_script_worker_rejects_unpersisted_capture_without_downgrade(
    monkeypatch,
) -> None:
    from webarchiver.worker.contracts import WorkerResult

    monkeypatch.setattr(
        "webarchiver.application.script_execution.replay_urlkey_capture_index_is_persisted",
        MagicMock(return_value=False),
    )
    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload=_worker_capture_payload(),
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    service = ScriptExecutionService(worker_execution=worker)

    with pytest.raises(ReplayUrlkeyIndexPersistenceError, match="without durable"):
        service.execute_with_script(
            db,
            url="https://example.com",
            script_id=7,
            use_worker=True,
        )


def test_execute_with_script_keeps_discovery_policy_on_runtime() -> None:
    db = MagicMock()
    fake_runtime = _empty_script_runtime(db, discovery_enabled=False)
    fake_module = SimpleNamespace(
        __file__="/tmp/generated.py",
        capture_url=MagicMock(return_value={}),
    )
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(return_value=fake_module),
    )
    service._runtime = MagicMock(return_value=fake_runtime)
    service.execute_with_script(
        db,
        url="https://example.com",
        script_id=7,
        script_path="/tmp/generated.py",
        discover=False,
    )

    service._runtime.assert_called_once_with(
        db,
        script_id=7,
        script_path="/tmp/generated.py",
        discovery_enabled=False,
        capture_record_writer=None,
    )
    fake_module.capture_url.assert_called_once_with(script_id=7, url="https://example.com")
    db.commit.assert_called_once_with()


def test_render_capture_still_calls_module_render_view() -> None:
    capture = SimpleNamespace(id=1, script_id=7)
    script = SimpleNamespace(id=7, script_path="/tmp/script.py")
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]
    render_view = MagicMock(return_value="rendered:1")
    fake_module = SimpleNamespace(render_view=render_view)
    load_script_module = MagicMock(return_value=fake_module)
    service = ScriptExecutionService(load_script_module_fn=load_script_module)

    html = service.render_capture(db, capture_kind="get", capture_id=1)

    assert html == "rendered:1"
    load_script_module.assert_called_once_with("/tmp/script.py")
    render_view.assert_called_once_with(1)


def test_render_capture_prefers_kind_aware_renderer() -> None:
    capture = SimpleNamespace(id=1, script_id=7)
    script = SimpleNamespace(id=7, script_path="/tmp/script.py")
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]
    render_capture = MagicMock(return_value="rendered:post:1")
    render_view = MagicMock(return_value="wrong-get-render")
    fake_module = SimpleNamespace(render_capture=render_capture, render_view=render_view)
    service = ScriptExecutionService(load_script_module_fn=MagicMock(return_value=fake_module))

    html = service.render_capture(db, capture_kind="post", capture_id=1)

    assert html == "rendered:post:1"
    render_capture.assert_called_once_with("post", 1)
    render_view.assert_not_called()


def test_render_capture_rejects_unknown_capture_kind_before_lookup() -> None:
    db = MagicMock()
    service = ScriptExecutionService()

    with pytest.raises(ScriptNotFoundError, match="Unsupported capture kind"):
        service.render_capture(db, capture_kind="delete", capture_id=1)

    db.query.assert_not_called()


def test_post_render_without_kind_aware_hook_fails_closed() -> None:
    capture = SimpleNamespace(id=1, script_id=7)
    script = SimpleNamespace(id=7, script_path="/tmp/legacy-get-only.py")
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]
    render_view = MagicMock(return_value="wrong-get-render")
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(return_value=SimpleNamespace(render_view=render_view))
    )

    with pytest.raises(ScriptNotFoundError, match="kind-aware render_capture"):
        service.render_capture(db, capture_kind="post", capture_id=1)

    render_view.assert_not_called()


def test_render_capture_allows_historical_inactive_script() -> None:
    capture = SimpleNamespace(id=1, script_id=7)
    script = SimpleNamespace(id=7, script_path="/tmp/script.py", is_active=False)
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]
    render_view = MagicMock(return_value="rendered:1")
    fake_module = SimpleNamespace(render_view=render_view)
    load_script_module = MagicMock(return_value=fake_module)
    service = ScriptExecutionService(load_script_module_fn=load_script_module)

    html = service.render_capture(db, capture_kind="get", capture_id=1)

    assert html == "rendered:1"
    load_script_module.assert_called_once_with("/tmp/script.py")
    script_filters = script_query.filter.call_args.args
    assert [getattr(expr.left, "key", None) for expr in script_filters] == ["id"]
