from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.script_runtime.binding import RecordedCapture
from webarchiver.script_runtime.loader import ScriptNotFoundError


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
    resolver = RouteResolver("/scripts", cache_ttl_seconds=3600)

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


def test_execute_with_script_worker_keeps_discovery_policy_out_of_extra() -> None:
    from webarchiver.worker.contracts import WorkerResult

    worker = MagicMock()
    worker.execute_capture.return_value = WorkerResult(
        ok=True,
        payload={"capture_id": 77, "capture_kind": "get"},
    )
    script = SimpleNamespace(id=7, script_path="/tmp/generated.py")
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    service = ScriptExecutionService(worker_execution=worker)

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


def test_execute_with_script_honors_explicit_recorded_capture_return() -> None:
    recorded = RecordedCapture(
        kind="get",
        id=77,
        result={"capture_kind": "get", "capture_id": 77, "artifact_id": 12},
    )
    fake_runtime = SimpleNamespace(
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        primary_capture=MagicMock(return_value=None),
    )
    fake_module = SimpleNamespace(
        __file__="/tmp/generated.py",
        capture_url=MagicMock(return_value=recorded),
    )
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(return_value=fake_module),
    )
    service._runtime = MagicMock(return_value=fake_runtime)
    db = MagicMock()

    result = service.execute_with_script(db, url="https://example.com", script_id=7)

    assert result.capture_id == 77
    assert result.capture_kind == "get"
    assert result.result == {"capture_kind": "get", "capture_id": 77, "artifact_id": 12}
    fake_module.capture_url.assert_called_once_with(script_id=7, url="https://example.com")


def test_execute_with_script_keeps_discovery_policy_on_runtime() -> None:
    fake_runtime = SimpleNamespace(
        discovery_enabled=False,
        url_pool=SimpleNamespace(flush=MagicMock(return_value={})),
        primary_capture=MagicMock(return_value=None),
    )
    fake_module = SimpleNamespace(
        __file__="/tmp/generated.py",
        capture_url=MagicMock(return_value={}),
    )
    service = ScriptExecutionService(
        load_script_module_fn=MagicMock(return_value=fake_module),
    )
    service._runtime = MagicMock(return_value=fake_runtime)
    db = MagicMock()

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
    )
    fake_module.capture_url.assert_called_once_with(script_id=7, url="https://example.com")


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
