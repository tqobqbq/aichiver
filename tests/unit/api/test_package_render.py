from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from site_package_sdk import CaptureRef, RenderResult
from aichiver.api import app as app_module
from aichiver.api import package_render as routes_package_render
from aichiver.api.deps import db_session
from aichiver.archive import queries as archive_queries
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplaySelection
from aichiver.request_identity import render_http_content_type
from aichiver.config import Settings
from aichiver.packages.runtime import PackageRuntime
from aichiver.packages.contracts import (
    CallDeferred,
    PackageCellCrashed,
    PackageCallFailed,
    PackageRevisionChanged,
)

URL = "https://example.com/articles/one?view=full"


class _Runtime(PackageRuntime):
    def __init__(self, outcome: RenderResult | BaseException) -> None:
        self.outcome = outcome
        self.calls: list[dict[str, object]] = []

    def call(self, package_id, entry, function_name, kwargs, **options) -> object:
        self.calls.append(
            {
                "package_id": package_id,
                "entry": entry,
                "function_name": function_name,
                "kwargs": kwargs,
                **options,
            }
        )
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _settings(**changes: object) -> Settings:
    values: dict[str, object] = {
        "app_origin": "http://app.example:8000",
        "replay_origin": "http://replay.example:8000",
        "package_render_origin": "http://package.example:8000",
    }
    values.update(changes)
    return Settings(_env_file=None, **values)


def _selection(
    *,
    kind: str,
    capture_id: int,
    original_url: str = URL,
) -> ReplaySelection:
    return ReplaySelection(
        kind=kind,
        capture=SimpleNamespace(id=capture_id),
        url=SimpleNamespace(id=3, full_domain_id=8),
        artifact=SimpleNamespace(id=5),
        original_url=original_url,
        capture_second=100,
        response_content_type="application/octet-stream",
    )


def _client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    runtime: _Runtime,
    base_url: str,
) -> tuple[TestClient, MagicMock]:
    settings = _settings()
    monkeypatch.setattr(routes_package_render, "get_settings", lambda: settings)
    session = MagicMock()
    session.execute.return_value.one_or_none.return_value = SimpleNamespace(
        site_ai_package_id=12, current_commit_oid="a" * 40, blacklisted=False,
    )
    app = FastAPI()
    app.state.resources = SimpleNamespace(package_runtime=runtime)
    app.include_router(routes_package_render.router)

    def override_session():
        yield session

    app.dependency_overrides[db_session] = override_session
    return TestClient(app, base_url=base_url), session


def test_modifying_route_returns_custom_maintenance_body(monkeypatch):
    runtime = _Runtime(CallDeferred("modifying"))
    client, _ = _client(monkeypatch, runtime=runtime, base_url="http://package.example:8000")
    monkeypatch.setattr(routes_package_render, "get_settings", lambda: _settings(
        package_render_maintenance_body="脚本维护中，请稍后访问。",
    ))
    monkeypatch.setattr(archive_queries, "execution_selection", lambda *a, **kw: _selection(kind="get", capture_id=7))
    response = client.get("/package-render/get/7", params={"url": URL})
    assert response.status_code == 503
    assert response.content == "脚本维护中，请稍后访问。".encode()
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("commit", [None, "b" * 40])
def test_package_zero_render_pins_deployment_or_published_revision(monkeypatch, commit):
    runtime = _Runtime(RenderResult.html("rendered"))
    client, session = _client(monkeypatch, runtime=runtime, base_url="http://package.example:8000")
    session.execute.return_value.one_or_none.return_value = SimpleNamespace(
        site_ai_package_id=0, current_commit_oid=commit, blacklisted=False,
    )
    monkeypatch.setattr(archive_queries, "execution_selection",
                        lambda *a, **kw: _selection(kind="get", capture_id=7))
    response = client.get("/package-render/get/7", params={"url": URL})
    assert response.status_code == 200
    assert runtime.calls[0]["expected_revision"] == (commit or "deployment")


def test_app_origin_returns_cross_origin_sandbox_wrapper_without_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://app.example:8000",
    )
    lookup = MagicMock()
    monkeypatch.setattr(archive_queries, "capture_selection", lookup)

    response = client.get(
        "/package-render/post/7",
        params={"url": "https://EXAMPLE.com:443/articles/one?view=full#ignored"},
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert (
        "frame-src http://package.example:8000"
        in response.headers["content-security-policy"]
    )
    assert 'sandbox="allow-scripts allow-forms allow-same-origin"' in response.text
    assert 'referrerpolicy="no-referrer"' in response.text
    assert (
        "http://package.example:8000/package-render/post/7?"
        "url=https%3A%2F%2Fexample.com%2Farticles%2Fone%3Fview%3Dfull"
    ) in response.text
    lookup.assert_not_called()
    session.rollback.assert_not_called()
    assert runtime.calls == []


def test_render_origin_validates_graph_then_returns_exact_runtime_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = RenderResult(
        b"\x00rendered\xff",
        "text/plain; charset=utf-8",
        status_code=202,
    )
    runtime = _Runtime(result)
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    lookup = MagicMock(return_value=_selection(kind="get", capture_id=7))
    monkeypatch.setattr(archive_queries, "capture_selection", lookup)

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == 202
    assert response.content == result.body
    assert response.headers["content-type"] == render_http_content_type(
        result.media_type
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cross-origin-resource-policy"] == "same-site"
    csp = response.headers["content-security-policy"]
    assert "connect-src 'self'" in csp
    assert "frame-ancestors http://app.example:8000" in csp
    lookup.assert_called_once_with(session, capture_kind="get", capture_id=7)
    session.rollback.assert_called_once_with()
    assert runtime.calls == [
        {
            "package_id": 12,
            "entry": "router",
            "function_name": "render",
            "kwargs": {"url": URL, "capture": CaptureRef("get", 7)},
            "url": URL,
            "expected_revision": "a" * 40,
        }
    ]


def test_get_and_post_capture_kinds_keep_separate_id_namespaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _Runtime(RenderResult.json({"ok": True}))
    client, _session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    observed: list[tuple[str, int]] = []

    def lookup(_db, *, capture_kind: str, capture_id: int):
        observed.append((capture_kind, capture_id))
        return _selection(kind=capture_kind, capture_id=capture_id)

    monkeypatch.setattr(archive_queries, "capture_selection", lookup)

    get_response = client.get("/package-render/get/11", params={"url": URL})
    post_response = client.get("/package-render/post/11", params={"url": URL})

    assert get_response.status_code == post_response.status_code == 200
    assert observed == [("get", 11), ("post", 11)]
    captures = [item["kwargs"]["capture"] for item in runtime.calls]
    assert captures == [CaptureRef("get", 11), CaptureRef("post", 11)]


@pytest.mark.parametrize(
    ("selection", "status_code", "detail"),
    [
        (
            _selection(
                kind="get",
                capture_id=7,
                original_url="https://other.example/",
            ),
            404,
            "capture_not_found",
        ),
    ],
)
def test_render_rejects_url_binding_mismatch_before_runtime(
    monkeypatch: pytest.MonkeyPatch,
    selection: ReplaySelection,
    status_code: int,
    detail: str,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    monkeypatch.setattr(
        archive_queries,
        "capture_selection",
        lambda *_args, **_kwargs: selection,
    )

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == status_code
    assert response.json() == {"detail": detail}
    session.rollback.assert_called_once_with()
    assert runtime.calls == []


@pytest.mark.parametrize(
    ("lookup_outcome", "status_code", "detail"),
    [
        (None, 404, "capture_not_found"),
        (
            ReplayGraphError("capture response graph is incomplete"),
            503,
            "capture_graph_unavailable",
        ),
    ],
)
def test_render_fails_closed_when_capture_graph_is_missing_or_invalid(
    monkeypatch: pytest.MonkeyPatch,
    lookup_outcome: ReplaySelection | BaseException | None,
    status_code: int,
    detail: str,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )

    def lookup(*_args, **_kwargs):
        if isinstance(lookup_outcome, BaseException):
            raise lookup_outcome
        return lookup_outcome

    monkeypatch.setattr(
        archive_queries,
        "capture_selection",
        lookup,
    )

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == status_code
    assert response.json() == {"detail": detail}
    session.rollback.assert_called_once_with()
    assert runtime.calls == []


@pytest.mark.parametrize(
    ("failure", "status_code", "detail"),
    [
        (
            PackageRevisionChanged(
                "binding changed after Web validation",
            ),
            409,
            "render_binding_changed",
        ),
        (
            PackageCallFailed("RuntimeError", "package failed"),
            500,
            "package_render_failed",
        ),
        (
            PackageCellCrashed("Cell exited"),
            503,
            "package_render_unavailable",
        ),
    ],
)
def test_runtime_failures_have_stable_http_mapping(
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    status_code: int,
    detail: str,
) -> None:
    runtime = _Runtime(failure)
    client, _session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    monkeypatch.setattr(
        archive_queries,
        "capture_selection",
        lambda *_args, **_kwargs: _selection(kind="get", capture_id=7),
    )

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == status_code
    assert response.json() == {"detail": detail}


def test_unknown_origin_is_rejected_before_render_identity_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, _session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://unknown.example:8000",
    )

    response = client.get(
        "/package-render/GET/01",
        params={"url": "not-a-url"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}
    assert runtime.calls == []


def test_package_render_origin_exposes_only_its_route_namespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver.api.app import create_app

    settings = _settings()
    monkeypatch.setattr(app_module, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_package_render, "get_settings", lambda: settings)
    service = _Runtime(RenderResult.html("unused"))
    app = create_app()
    app.state.resources = SimpleNamespace(package_runtime=service)
    client = TestClient(app, base_url=settings.package_render_origin)

    for path in ("/", "/health", "/api/readiness", "/assets/missing.js", "/frontend/x"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "not found"}

    replay_client = TestClient(app, base_url=settings.replay_origin)
    response = replay_client.get(
        "/package-render/get/7",
        params={"url": URL},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "not found"}


def test_settings_require_three_distinct_browser_origins() -> None:
    with pytest.raises(ValidationError, match="pairwise distinct"):
        _settings(package_render_origin="http://app.example:8000/")


def test_render_rejects_active_package_without_current_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    session.execute.return_value.one_or_none.return_value = SimpleNamespace(
        site_ai_package_id=-5, current_commit_oid=None, blacklisted=False,
    )
    monkeypatch.setattr(
        archive_queries,
        "capture_selection",
        lambda *_args, **_kwargs: _selection(kind="get", capture_id=7),
    )

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == 409
    assert response.json() == {"detail": "render_binding_changed"}
    assert runtime.calls == []


def test_blacklisted_apex_keeps_its_archive_but_renders_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _Runtime(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        runtime=runtime,
        base_url="http://package.example:8000",
    )
    session.execute.return_value.one_or_none.return_value = SimpleNamespace(
        site_ai_package_id=0, current_commit_oid=None, blacklisted=True,
    )
    monkeypatch.setattr(
        archive_queries,
        "capture_selection",
        lambda *_args, **_kwargs: _selection(kind="get", capture_id=7),
    )

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == 404
    assert response.json() == {"detail": "capture_not_found"}
    assert runtime.calls == []
