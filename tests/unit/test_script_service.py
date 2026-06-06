from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.script_execution import ScriptExecutionService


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

    service = ScriptExecutionService(get_script_root_fn=lambda: Path("/scripts"))
    expected = object()
    execute_with_script_calls: list[tuple[object, str, int]] = []
    service.execute_with_script = (
        lambda db_arg, *, url, script_id: execute_with_script_calls.append((db_arg, url, script_id)) or expected
    )

    result = service.execute_url(db, "https://example.com")

    assert result is expected
    assert execute_with_script_calls == [(db, "https://example.com", 5)]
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
