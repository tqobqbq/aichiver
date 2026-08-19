from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from site_package_sdk import CaptureRef, RenderResult
from aichiver.api import app as app_module
from aichiver.api.routes import package_render as routes_package_render
from aichiver.composition.api_application import build_api_application
from aichiver.api.deps import db_session
from aichiver.application.archive import queries as archive_queries
from aichiver.replay.capture_lookup import ReplayGraphError, ReplaySelection
from aichiver.request_identity import render_http_content_type
from aichiver.settings import Settings
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.operations import RenderOperation
from aichiver.site_ai.runtime.render import PackageRenderService
from aichiver.site_ai.runtime.worker import (
    WorkerCrashed,
    WorkerExecutionError,
)

URL = "https://example.com/articles/one?view=full"


class _Worker:
    def __init__(self, outcome: RenderResult | BaseException) -> None:
        self.outcome = outcome
        self.envelopes: list[dict[str, object]] = []

    def execute(self, envelope: dict[str, object]) -> object:
        self.envelopes.append(envelope)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return encode_operation_result(self.outcome)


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
        url=SimpleNamespace(id=3),
        artifact=SimpleNamespace(id=5),
        original_url=original_url,
        capture_second=100,
        response_content_type="application/octet-stream",
    )


def _client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    worker: _Worker,
    base_url: str,
) -> tuple[TestClient, MagicMock]:
    settings = _settings()
    monkeypatch.setattr(routes_package_render, "get_settings", lambda: settings)
    session = MagicMock()
    app = FastAPI()
    app.state.site_ai_package_render = PackageRenderService(worker)
    app.include_router(routes_package_render.router)

    def override_session():
        yield session

    app.dependency_overrides[db_session] = override_session
    return TestClient(app, base_url=base_url), session


def test_app_origin_returns_cross_origin_sandbox_wrapper_without_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _Worker(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        worker=worker,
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
    assert worker.envelopes == []


def test_render_origin_validates_graph_then_returns_exact_worker_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = RenderResult(
        b"\x00rendered\xff",
        "text/plain; charset=utf-8",
        status_code=202,
    )
    worker = _Worker(result)
    client, session = _client(
        monkeypatch,
        worker=worker,
        base_url="http://package.example:8000",
    )
    lookup = MagicMock(return_value=_selection(kind="get", capture_id=7))
    monkeypatch.setattr(archive_queries, "capture_selection", lookup)

    response = client.get("/package-render/get/7", params={"url": URL})

    assert response.status_code == 202
    assert response.content == result.body
    assert response.headers["content-type"] == render_http_content_type(
        result.media_type,
        fixed_boundary=_settings().multipart_boundary,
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

    envelope = decode_operation_envelope(worker.envelopes[0])
    assert type(envelope.request) is RenderOperation
    assert envelope.request.url == URL
    assert envelope.request.capture == CaptureRef("get", 7)
    assert envelope.trace_id is not None


def test_get_and_post_capture_kinds_keep_separate_id_namespaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = _Worker(RenderResult.json({"ok": True}))
    client, _session = _client(
        monkeypatch,
        worker=worker,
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
    captures = [
        decode_operation_envelope(item).request.capture for item in worker.envelopes
    ]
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
        (_selection(kind="post", capture_id=7), 503, "capture_graph_unavailable"),
        (_selection(kind="get", capture_id=8), 503, "capture_graph_unavailable"),
    ],
)
def test_render_rejects_url_kind_or_id_binding_mismatch_before_worker(
    monkeypatch: pytest.MonkeyPatch,
    selection: ReplaySelection,
    status_code: int,
    detail: str,
) -> None:
    worker = _Worker(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        worker=worker,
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
    assert worker.envelopes == []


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
    worker = _Worker(RenderResult.html("unused"))
    client, session = _client(
        monkeypatch,
        worker=worker,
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
    assert worker.envelopes == []


@pytest.mark.parametrize(
    ("failure", "status_code", "detail"),
    [
        (
            WorkerExecutionError(
                "OperationSelectionConflict",
                "binding changed after Web validation",
            ),
            409,
            "render_binding_changed",
        ),
        (
            WorkerExecutionError("RuntimeError", "package failed"),
            500,
            "package_render_failed",
        ),
        (
            WorkerCrashed("worker exited"),
            503,
            "package_render_unavailable",
        ),
    ],
)
def test_worker_failures_have_stable_http_mapping(
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    status_code: int,
    detail: str,
) -> None:
    worker = _Worker(failure)
    client, _session = _client(
        monkeypatch,
        worker=worker,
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
    worker = _Worker(RenderResult.html("unused"))
    client, _session = _client(
        monkeypatch,
        worker=worker,
        base_url="http://unknown.example:8000",
    )

    response = client.get(
        "/package-render/GET/01",
        params={"url": "not-a-url"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "not_found"}
    assert worker.envelopes == []


def test_package_render_origin_exposes_only_its_route_namespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings()
    monkeypatch.setattr(app_module, "get_settings", lambda: settings)
    monkeypatch.setattr(routes_package_render, "get_settings", lambda: settings)
    service = PackageRenderService(_Worker(RenderResult.html("unused")))
    app = build_api_application(
        background_maintenance_service=MagicMock(),
        runtime_manager=MagicMock(),
        site_ai_frontend=MagicMock(),
        site_ai_package_render=service,
    )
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
