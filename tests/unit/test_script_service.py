from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.script_service import ScriptExecutionService


def test_script_execution_service_exists() -> None:
    service = ScriptExecutionService()
    assert service is not None


def test_execute_url_method_exists() -> None:
    service = ScriptExecutionService()
    assert callable(service.execute_url)


def test_execute_url_calls_execute_with_script_without_workspace_id(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    module = type("Module", (), {"__file__": "/tmp/script.py"})()
    script = SimpleNamespace(id=5)
    expected = object()
    execute_with_script_calls: list[tuple[object, str, int]] = []

    monkeypatch.setattr("webarchiver.script_service.resolve_script_for_url", lambda url: module)
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    monkeypatch.setattr(
        service,
        "execute_with_script",
        lambda db_arg, *, url, script_id: execute_with_script_calls.append((db_arg, url, script_id)) or expected,
    )

    result = service.execute_url(db, "https://example.com")

    assert result is expected
    assert execute_with_script_calls == [(db, "https://example.com", 5)]


def test_render_capture_still_calls_module_render_view(monkeypatch) -> None:
    service = ScriptExecutionService()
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

    monkeypatch.setattr("webarchiver.script_service.load_script_module", load_script_module)

    html = service.render_capture(db, capture_kind="get", capture_id=1)

    assert html == "rendered:1"
    load_script_module.assert_called_once_with("/tmp/script.py")
    render_view.assert_called_once_with(1)
