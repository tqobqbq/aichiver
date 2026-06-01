from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution import TrialBlockedResult, TrialExecutionError
from webarchiver.script_runtime.loader import SCRIPT_ROOT


def _settings(*, hard_isolation: bool = False, trial_database_url: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        enable_trial_db_role_isolation=hard_isolation,
        trial_database_url=trial_database_url,
    )


def _trial_run(id: int = 9, package_id: int = 5) -> SimpleNamespace:
    return SimpleNamespace(id=id, package_id=package_id)


def _mock_route_package_service_with_claim(claim: SimpleNamespace) -> MagicMock:
    service = MagicMock()
    service.claim_trial_execution.return_value = claim
    service.trial_schema_name.side_effect = lambda trial_run: f"trial_pkg_{trial_run.package_id}_run_{trial_run.id}"
    return service


def test_script_execution_service_exists() -> None:
    service = ScriptExecutionService()
    assert service is not None


def test_execute_url_method_exists() -> None:
    service = ScriptExecutionService()
    assert callable(service.execute_url)


def test_execute_url_calls_execute_with_registered_baseline_script() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=5, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=5, script_path="/scripts/domain/requests_baseline.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    fake_registry.resolve.return_value = None
    service = ScriptExecutionService(
        registry_getter=lambda: fake_registry,
        get_script_root_fn=lambda: Path("/scripts"),
    )
    expected = object()
    execute_with_script_calls: list[tuple[object, str, int]] = []

    service.execute_with_script = (
        lambda db_arg, *, url, script_id: execute_with_script_calls.append((db_arg, url, script_id)) or expected
    )

    result = service.execute_url(db, "https://example.com")

    assert result is expected
    assert execute_with_script_calls == [(db, "https://example.com", 5)]
    fake_registry.resolve.assert_called_once_with(5)
    script_filter = script_query.filter.call_args.args[0]
    assert getattr(script_filter.left, "key", None) == "script_path"
    assert script_filter.right.value == "/scripts/domain/requests_baseline.py"


def test_execute_with_script_can_run_capture_in_worker_boundary() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload={"capture_id": 77, "capture_kind": "get"},
        logs=[{"stage": "capture", "event": "worker_completed"}],
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    load_script_module = MagicMock(side_effect=AssertionError("generated trial capture must not load in parent"))
    service = ScriptExecutionService(worker_execution=worker, load_script_module_fn=load_script_module)

    result = service.execute_with_script(db, url="https://example.com", script_id=7, use_worker=True)

    assert result.capture_id == 77
    assert result.capture_kind == "get"
    assert result.script_id == 7
    assert result.script_path == "/tmp/generated.py"
    assert result.worker_logs == [{"stage": "capture", "event": "worker_completed"}]
    load_script_module.assert_not_called()
    worker.execute_capture.assert_called_once()
    request = worker.execute_capture.call_args.args[0]
    assert request.url == "https://example.com"
    assert request.script_id == 7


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


def test_execute_url_uses_route_package_registry() -> None:
    db = MagicMock()

    # ApexDomain lookup returns a row
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain

    # CrawlerScript lookup for the routed script
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script

    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    fake_registry.resolve.return_value = SimpleNamespace(package_id=5, folder_id=10, status="active")

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    load_mock = MagicMock(return_value=fake_router)
    service = ScriptExecutionService(registry_getter=lambda: fake_registry, load_script_module_fn=load_mock)

    expected = object()
    calls: list[tuple[object, str, int]] = []
    service.execute_with_script = lambda db_arg, *, url, script_id: (calls.append((db_arg, url, script_id)), expected)[1]

    result = service.execute_url(db, "https://www.example.com/page")

    assert result is expected
    assert calls == [(db, "https://www.example.com/page", 42)]
    fake_registry.resolve.assert_called_once_with(7)
    expected_router_path = str(SCRIPT_ROOT / "10" / "router.py")
    load_mock.assert_called_once_with(expected_router_path)
    fake_router.route_url.assert_called_once_with("https://www.example.com/page")


def test_execute_url_uses_apex_route_script_before_route_package_registry() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com", route_script_id=42)
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain

    script = SimpleNamespace(id=42, script_path="/scripts/42/crawler.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    service = ScriptExecutionService(registry_getter=lambda: fake_registry)

    expected = object()
    calls: list[tuple[object, str, int]] = []
    service.execute_with_script = lambda db_arg, *, url, script_id: (calls.append((db_arg, url, script_id)), expected)[1]

    result = service.execute_url(db, "https://www.example.com/page")

    assert result is expected
    assert calls == [(db, "https://www.example.com/page", 42)]
    fake_registry.resolve.assert_not_called()


def test_execute_url_blocks_trial_package_when_quota_is_exhausted() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    db.query.return_value = apex_query

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    service = ScriptExecutionService(registry_getter=lambda: fake_registry)

    claim = SimpleNamespace(
        allowed=False,
        trial_run=_trial_run(),
        blocked_url="https://example.com/a",
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)

    result = service.execute_url(db, "https://example.com/a")

    assert isinstance(result, TrialBlockedResult)
    assert result.package_id == 5
    assert result.trial_run_id == 9
    assert result.url == "https://example.com/a"
    assert result.reason == "trial_quota_exhausted"


def test_execute_url_runs_trial_package_inside_trial_search_path() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    package_script_path = str(SCRIPT_ROOT / "10" / "capture.py")
    script = SimpleNamespace(id=42, script_path=package_script_path)
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection

    fake_router = MagicMock()
    fake_router.route_url.return_value = package_script_path
    load_mock = MagicMock(return_value=fake_router)
    service = ScriptExecutionService(registry_getter=lambda: fake_registry, load_script_module_fn=load_mock)

    claim = SimpleNamespace(
        allowed=True,
        trial_run=_trial_run(),
        blocked_url=None,
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)

    entered: list[str] = []

    class FakeContext:
        def __enter__(self):
            entered.append("enter")
            return self

        def __exit__(self, exc_type, exc, tb):
            entered.append("exit")

    service.trial_staging = MagicMock()
    service.trial_staging.execution_context.return_value = FakeContext()

    expected = object()
    service.execute_with_script = MagicMock(return_value=expected)

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    service.route_package_service.record_trial_execution_result.assert_called_once_with(
        db,
        package_id=5,
        trial_run_id=9,
        success=True,
    )
    assert entered == ["enter", "exit"]
    service.trial_staging.execution_context.assert_called_once_with(db, schema_name="trial_pkg_5_run_9")
    service.execute_with_script.assert_called_once_with(
        db,
        url="https://example.com/a",
        script_id=42,
        script_path=package_script_path,
        is_trial=True,
        trial_run_id=9,
    )


def test_execute_url_delegates_trial_package_to_worker_when_hard_isolation_enabled() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=True, payload={"capture_kind": "get", "capture_id": 77})
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    package_script_path = str(SCRIPT_ROOT / "10" / "capture.py")
    script = SimpleNamespace(id=42, script_path=package_script_path)
    script_query = MagicMock()
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )

    claim = SimpleNamespace(
        allowed=True,
        trial_run=_trial_run(),
        blocked_url=None,
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)
    service.trial_staging = MagicMock()

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.package_id == 5
    assert result.trial_run_id == 9
    service.trial_staging.execution_context.assert_not_called()
    worker.execute_trial_capture.assert_called_once()
    request = worker.execute_trial_capture.call_args.args[0]
    assert request.url == "https://example.com/a"
    assert request.package_folder_id == 10
    assert request.script_id_by_path == {package_script_path: 42}
    assert request.trial_schema_name == "trial_pkg_5_run_9"
    assert request.trial_database_url == "postgresql+psycopg://trial@localhost/db"


def test_execute_url_does_not_load_trial_router_in_parent_when_hard_isolation_enabled() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=True, payload={})
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    package_script_path = str(SCRIPT_ROOT / "10" / "capture.py")
    script = SimpleNamespace(id=42, script_path=package_script_path)
    script_query = MagicMock()
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.package_id == 5
    assert result.trial_run_id == 9
    assert package_script_path not in repr(result)
    worker.execute_trial_capture.assert_called_once()
    request = worker.execute_trial_capture.call_args.args[0]
    assert request.url == "https://example.com/a"
    assert request.package_folder_id == 10
    assert request.script_id_by_path == {package_script_path: 42}
    assert not hasattr(request, "script_path")
    assert not hasattr(request, "script_id")


def test_trial_worker_request_script_whitelist_excludes_paths_outside_package() -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    package_script_path = str(SCRIPT_ROOT / "10" / "capture.py")
    outside_script_path = str(SCRIPT_ROOT / "10" / ".." / "evil.py")
    allowed = SimpleNamespace(id=42, script_path=package_script_path)
    outside = SimpleNamespace(id=99, script_path=outside_script_path)
    query = MagicMock()
    query.filter.return_value.all.return_value = [allowed, outside]
    db.query.return_value = query

    result = service._script_ids_for_package_folder(db, package_folder_id=10)

    assert result == {package_script_path: 42}


def test_execute_url_does_not_propagate_untrusted_trial_worker_capture_id() -> None:
    from webarchiver.worker.contracts import WorkerResult

    encoded_secret_id = int.from_bytes(b"postgresql+psycopg://trial:secret@localhost/db", "big")
    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(
        ok=True,
        payload={"capture_kind": "get", "capture_id": encoded_secret_id},
    )
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial:secret@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.trial_run_id == 9
    assert str(encoded_secret_id) not in repr(result)


def test_execute_url_does_not_use_trial_worker_for_active_package_when_hard_isolation_enabled() -> None:
    worker = MagicMock()
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    fake_registry.resolve.return_value = SimpleNamespace(package_id=5, folder_id=10, status="active")

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    load_mock = MagicMock(return_value=fake_router)
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )

    expected = object()
    service.execute_with_script = MagicMock(return_value=expected)

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    worker.execute_trial_capture.assert_not_called()
    service.execute_with_script.assert_called_once_with(db, url="https://example.com/a", script_id=42)


def test_execute_url_wraps_trial_worker_failure_as_trial_execution_error() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=False, error="permission denied for table urls")
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    try:
        service.execute_url(db, "https://example.com/a")
    except TrialExecutionError as exc:
        assert exc.package_id == 5
        assert exc.trial_run_id == 9
        assert exc.url == "https://example.com/a"
        assert exc.error_kind == "trial_worker_failed"
    else:
        raise AssertionError("Expected TrialExecutionError for failed trial worker")


def test_execute_url_does_not_propagate_script_controlled_trial_worker_error() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(
        ok=False,
        error="script failure cG9zdGdyZXNxbCtwc3ljb3BnOi8vdHJpYWw6c2VjcmV0QGxvY2FsaG9zdC9kYg==",
    )
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial:secret@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    try:
        service.execute_url(db, "https://example.com/a")
    except TrialExecutionError as exc:
        assert exc.error_kind == "trial_worker_failed"
        assert "cG9zdGdy" not in exc.error_kind
    else:
        raise AssertionError("Expected TrialExecutionError for failed trial worker")


@pytest.mark.parametrize("capture_id", ["not-an-int", "77", 7.9, True])
def test_execute_url_ignores_malformed_trial_worker_success_capture_id(capture_id) -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(
        ok=True,
        payload={"capture_kind": "get", "capture_id": capture_id},
    )
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.trial_run_id == 9
    assert repr(capture_id) not in repr(result)


def test_execute_url_ignores_invalid_trial_worker_capture_kind() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(ok=True, payload={"capture_kind": "", "capture_id": 77})
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.trial_run_id == 9


def test_execute_url_does_not_propagate_untrusted_trial_worker_capture_kind() -> None:
    from webarchiver.worker.contracts import WorkerResult

    encoded_secret = "cG9zdGdyZXNxbCtwc3ljb3BnOi8vdHJpYWw6c2VjcmV0QGxvY2FsaG9zdC9kYg=="
    worker = MagicMock()
    worker.execute_trial_capture.return_value = WorkerResult(
        ok=True,
        payload={"capture_kind": encoded_secret, "capture_id": 77},
    )
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    script_query.filter.return_value.all.return_value = [script]
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    load_mock = MagicMock(side_effect=AssertionError("trial router must not execute in parent"))
    service = ScriptExecutionService(
        worker_execution=worker,
        registry_getter=lambda: fake_registry,
        load_script_module_fn=load_mock,
        settings_provider=lambda: _settings(
            hard_isolation=True,
            trial_database_url="postgresql+psycopg://trial:secret@localhost/db",
        ),
    )
    service.route_package_service = _mock_route_package_service_with_claim(
        SimpleNamespace(
            allowed=True,
            trial_run=_trial_run(),
            blocked_url=None,
        )
    )

    result = service.execute_url(db, "https://example.com/a")

    assert result.status == "trial_captured"
    assert result.trial_run_id == 9
    assert encoded_secret not in repr(result)


def test_execute_url_wraps_trial_package_execution_failure() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    load_mock = MagicMock(return_value=fake_router)
    service = ScriptExecutionService(registry_getter=lambda: fake_registry, load_script_module_fn=load_mock)

    claim = SimpleNamespace(
        allowed=True,
        trial_run=_trial_run(),
        blocked_url=None,
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)

    class FakeContext:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    service.trial_staging = MagicMock()
    service.trial_staging.execution_context.return_value = FakeContext()
    service.execute_with_script = MagicMock(side_effect=RuntimeError("boom"))

    try:
        service.execute_url(db, "https://example.com/a")
    except TrialExecutionError as exc:
        assert exc.package_id == 5
        assert exc.trial_run_id == 9
        assert exc.url == "https://example.com/a"
        assert exc.error_kind == "RuntimeError"
        assert exc.reason == "trial_execution_failed"
        service.route_package_service.record_trial_execution_result.assert_called_once_with(
            db,
            package_id=5,
            trial_run_id=9,
            success=False,
            error_kind="RuntimeError",
        )
    else:
        raise AssertionError("Expected TrialExecutionError for trial package execution failure")


def test_execute_url_raises_for_unknown_route_package_status() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    db.query.return_value = apex_query

    selection = SimpleNamespace(package_id=5, folder_id=10, status="draft")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    service = ScriptExecutionService(registry_getter=lambda: fake_registry)

    try:
        service.execute_url(db, "https://example.com/a")
    except ValueError as exc:
        assert str(exc) == "Unsupported route package selection status: draft"
    else:
        raise AssertionError("Expected ValueError for unsupported route package selection status")


def test_execute_url_uses_requested_url_when_trial_claim_has_no_blocked_url() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    db.query.return_value = apex_query

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    service = ScriptExecutionService(registry_getter=lambda: fake_registry)

    claim = SimpleNamespace(
        allowed=False,
        trial_run=_trial_run(),
        blocked_url=None,
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)

    result = service.execute_url(db, "https://example.com/a")

    assert isinstance(result, TrialBlockedResult)
    assert result.url == "https://example.com/a"


def test_execute_url_raises_clear_error_when_trial_claim_lacks_trial_run_metadata() -> None:
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    load_mock = MagicMock(return_value=fake_router)
    service = ScriptExecutionService(registry_getter=lambda: fake_registry, load_script_module_fn=load_mock)

    claim = SimpleNamespace(
        allowed=True,
        trial_run=None,
        blocked_url=None,
    )
    service.route_package_service = _mock_route_package_service_with_claim(claim)

    try:
        service.execute_url(db, "https://example.com/a")
    except RuntimeError as exc:
        assert str(exc) == "Trial claim missing trial run metadata"
    else:
        raise AssertionError("Expected RuntimeError for malformed allowed trial claim")


def test_execute_url_uses_registered_baseline_when_no_route_package() -> None:
    db = MagicMock()

    # ApexDomain lookup returns a row
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain

    # CrawlerScript lookup for the registered baseline path.
    script = SimpleNamespace(id=5, script_path="/scripts/domain/requests_baseline.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script

    db.query.side_effect = [apex_query, script_query]

    fake_registry = MagicMock()
    fake_registry.resolve.return_value = None

    service = ScriptExecutionService(
        registry_getter=lambda: fake_registry,
        get_script_root_fn=lambda: Path("/scripts"),
    )

    expected = object()
    calls: list[tuple[object, str, int]] = []
    service.execute_with_script = lambda db_arg, *, url, script_id: (calls.append((db_arg, url, script_id)), expected)[1]

    result = service.execute_url(db, "https://example.com")

    assert result is expected
    assert calls == [(db, "https://example.com", 5)]
    fake_registry.resolve.assert_called_once_with(7)
    script_filter = script_query.filter.call_args.args[0]
    assert getattr(script_filter.left, "key", None) == "script_path"
    assert script_filter.right.value == "/scripts/domain/requests_baseline.py"
