from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webarchiver.artifact_identity import artifact_content_hash, artifact_content_key
from webarchiver.capture_identity import pack_capture_id
from webarchiver.api.app import create_app
from webarchiver.api.deps import db_session
from webarchiver.api.routes_replay import render_router, router
from webarchiver.replay.capture_lookup import ReplaySelection, ReplayStorageError
from webarchiver.request_identity import (
    DEFAULT_MULTIPART_BOUNDARY,
    render_http_content_type,
)
from webarchiver.time import PROJECT_EPOCH_UTC, encode_project_second, unix_seconds


EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)


def _client(*, replay_origin: bool = False) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.include_router(render_router)

    def session_override():
        yield MagicMock()

    app.dependency_overrides[db_session] = session_override
    base_url = "http://replay.localhost:8000" if replay_origin else "http://localhost:8000"
    return TestClient(app, base_url=base_url)


def _selection(*, kind: str = "get", capture_second: int = 100, status: int = 200) -> ReplaySelection:
    payload = b"stored"
    content_key = artifact_content_key(payload)
    capture_id = pack_capture_id(
        encode_project_second(PROJECT_EPOCH_UTC) + capture_second,
        0,
        1,
    )
    capture = SimpleNamespace(
        id=capture_id,
        final_url_override=None,
        http_status=status,
        content_type_code=None,
    )
    artifact = SimpleNamespace(
        id=9,
        size_bytes=len(payload),
        content_hash=artifact_content_hash(content_key),
        content_key=content_key,
        storage_path="artifact-pack://1/0/6",
    )
    return ReplaySelection(
        kind=kind,
        capture=capture,
        url=SimpleNamespace(id=3),
        artifact=artifact,
        original_url="https://example.com/page",
        capture_second=EPOCH_UNIX_SECOND + capture_second,
        response_content_type="application/octet-stream",
        probe_candidate_count=2,
    )


def test_app_origin_returns_cross_origin_sandbox_wrapper() -> None:
    response = _client().get("/render/100/https://example.com/a?q=one%20two#part")

    assert response.status_code == 200
    assert 'sandbox="allow-scripts allow-forms allow-same-origin"' in response.text
    assert "http://replay.localhost:8000/render/100/https://example.com/a?q=one%20two" in response.text
    assert "window.location.hash" in response.text
    assert "frame-src http://replay.localhost:8000" in response.headers["content-security-policy"]


@pytest.mark.parametrize(
    "path, detail",
    [
        ("/render/-1/https://example.com/", "timestamp"),
        ("/render/01/https://example.com/", "canonical decimal"),
        ("/render/100/ftp://example.com/a", "absolute http or https"),
        ("/render/100/https://user:secret@example.com/a", "userinfo"),
        ("/render/100/https://example.com/%ZZ", "percent escape"),
    ],
)
def test_render_path_rejects_ambiguous_or_unsupported_identity(path: str, detail: str) -> None:
    response = _client().get(path)
    assert response.status_code == 400
    assert detail in response.json()["detail"]


def test_replay_origin_get_selects_by_target_time_and_rewrites_html() -> None:
    selection = _selection(capture_second=95, status=203)
    source = b'<html><head></head><body><img src="/logo.png"><script>fetch("/api")</script></body></html>'
    with (
        patch("webarchiver.api.routes_replay.capture_lookup.nearest_get_capture", return_value=selection) as lookup,
        patch("webarchiver.api.routes_replay.capture_lookup.read_selection_bytes", return_value=source),
        patch("webarchiver.api.routes_replay.capture_lookup.response_content_type", return_value="text/html"),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page",
            headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-site"},
        )

    assert response.status_code == 203
    assert f"http://replay.localhost:8000/render/{EPOCH_UNIX_SECOND + 95}/https://example.com/logo.png" in response.text
    assert "data-webarchiver-replay-runtime" in response.text
    assert response.headers["x-archive-candidate-count"] == "2"
    assert response.headers["x-archive-capture-timestamp"] == str(EPOCH_UNIX_SECOND + 95)
    assert "connect-src 'self'" in response.headers["content-security-policy"]
    assert "frame-ancestors http://localhost:8000 http://replay.localhost:8000" in response.headers[
        "content-security-policy"
    ]
    lookup.assert_called_once()
    assert lookup.call_args.args[1:] == ("https://example.com/page", 100)


def test_child_resource_uses_selected_parent_capture_second() -> None:
    selection = _selection(capture_second=91)
    css = b"body{background:url('/image.png')}"
    with (
        patch("webarchiver.api.routes_replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("webarchiver.api.routes_replay.capture_lookup.read_selection_bytes", return_value=css),
        patch("webarchiver.api.routes_replay.capture_lookup.response_content_type", return_value="text/css"),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/site.css",
            headers={"Sec-Fetch-Dest": "style", "Sec-Fetch-Site": "same-origin"},
        )

    assert response.status_code == 200
    assert f"http://replay.localhost:8000/render/{EPOCH_UNIX_SECOND + 91}/https://example.com/image.png" in response.text


@pytest.mark.parametrize(
    ("persisted_content_type", "fetch_destination", "stored"),
    [
        (
            "multipart/x-mixed-replace",
            "image",
            b"--" + DEFAULT_MULTIPART_BOUNDARY.encode("ascii")
            + b"\r\nContent-Type: image/jpeg\r\n\r\npartial",
        ),
        (
            "text/html; charset=utf-8",
            "iframe",
            b'<html><img src="/must-remain-byte-exact"></html>',
        ),
        (
            "text/css; charset=utf-8",
            "style",
            b'body{background:url("/must-remain-byte-exact")}',
        ),
        (
            "application/javascript",
            "worker",
            b'fetch("/must-remain-byte-exact")',
        ),
    ],
)
def test_marker_forces_byte_exact_replay_and_restores_fixed_boundary(
    persisted_content_type: str,
    fetch_destination: str,
    stored: bytes,
) -> None:
    selection = _selection()
    with (
        patch(
            "webarchiver.api.routes_replay.capture_lookup.nearest_get_capture",
            return_value=selection,
        ),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.read_selection_bytes",
            return_value=stored,
        ),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.response_content_type",
            return_value=f"{persisted_content_type}; boundary",
        ),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/live",
            headers={
                "Sec-Fetch-Dest": fetch_destination,
                "Sec-Fetch-Site": "same-origin",
            },
        )

    assert response.status_code == 200
    assert response.content == stored
    assert response.headers["content-type"] == render_http_content_type(
        f"{persisted_content_type}; boundary",
        fixed_boundary=DEFAULT_MULTIPART_BOUNDARY,
    )


def test_boundaryless_multipart_replay_does_not_invent_boundary() -> None:
    selection = _selection()
    stored = b"opaque multipart bytes without declared framing"
    with (
        patch(
            "webarchiver.api.routes_replay.capture_lookup.nearest_get_capture",
            return_value=selection,
        ),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.read_selection_bytes",
            return_value=stored,
        ),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.response_content_type",
            return_value="multipart/x-mixed-replace",
        ),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/live",
            headers={"Sec-Fetch-Dest": "image", "Sec-Fetch-Site": "same-origin"},
        )

    assert response.status_code == 200
    assert response.content == stored
    assert response.headers["content-type"] == "multipart/x-mixed-replace"


def test_post_replay_normalizes_identity_and_never_uses_get_lookup() -> None:
    selection = _selection(kind="post", capture_second=99)
    with (
        patch("webarchiver.api.routes_replay.capture_lookup.nearest_post_capture", return_value=selection) as post_lookup,
        patch("webarchiver.api.routes_replay.capture_lookup.nearest_get_capture") as get_lookup,
        patch("webarchiver.api.routes_replay.capture_lookup.read_selection_bytes", return_value=b'{"saved":true}'),
        patch("webarchiver.api.routes_replay.capture_lookup.response_content_type", return_value="application/json"),
    ):
        response = _client(replay_origin=True).post(
            "/render/100/https://example.com/api",
            content=b'{"query":"x"}',
            headers={
                "Content-Type": "application/json",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Site": "same-origin",
            },
        )

    assert response.status_code == 200
    assert response.content == b'{"saved":true}'
    get_lookup.assert_not_called()
    identity = post_lookup.call_args.args[2]
    assert identity.content_type == "application/json"
    assert identity.body == b'{"query":"x"}'
    assert post_lookup.call_args.args[3] == 100


def test_post_replay_uses_boundaryless_fixed_multipart_identity() -> None:
    selection = _selection(kind="post", capture_second=99)
    source_boundary = "BrowserBoundary123"
    body = (
        b"--BrowserBoundary123\r\n"
        b'Content-Disposition: form-data; name="value"\r\n'
        b"\r\narchived\r\n"
        b"--BrowserBoundary123--\r\n"
    )
    with (
        patch(
            "webarchiver.api.routes_replay.capture_lookup.nearest_post_capture",
            return_value=selection,
        ) as post_lookup,
        patch(
            "webarchiver.api.routes_replay.capture_lookup.read_selection_bytes",
            return_value=b"ok",
        ),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.response_content_type",
            return_value="text/plain",
        ),
    ):
        response = _client(replay_origin=True).post(
            "/render/100/https://example.com/form",
            content=body,
            headers={
                "Content-Type": f"multipart/form-data; boundary={source_boundary}",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Site": "same-origin",
            },
        )

    assert response.status_code == 200
    identity = post_lookup.call_args.args[2]
    assert identity.content_type == "multipart/form-data; boundary"
    assert b"--BrowserBoundary123" not in identity.body
    assert identity.body.count(
        b"--" + DEFAULT_MULTIPART_BOUNDARY.encode("ascii")
    ) == 2


def test_unmatched_get_and_post_fail_locally() -> None:
    client = _client(replay_origin=True)
    with patch("webarchiver.api.routes_replay.capture_lookup.nearest_get_capture", return_value=None):
        get_response = client.get(
            "/render/1/https://origin.invalid/missing",
            headers={"Sec-Fetch-Dest": "image", "Sec-Fetch-Site": "same-origin"},
        )
    with patch("webarchiver.api.routes_replay.capture_lookup.nearest_post_capture", return_value=None):
        post_response = client.post(
            "/render/1/https://origin.invalid/missing",
            content=b"x=1",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Site": "same-origin",
            },
        )

    assert get_response.status_code == 404
    assert post_response.status_code == 404
    assert "archived capture" in get_response.json()["detail"]


def test_storage_corruption_is_not_hidden_by_selecting_another_capture() -> None:
    selection = _selection()
    with (
        patch("webarchiver.api.routes_replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch(
            "webarchiver.api.routes_replay.capture_lookup.read_selection_bytes",
            side_effect=ReplayStorageError("archived payload is corrupt"),
        ),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page",
            headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-site"},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "archived payload is corrupt"}


def test_direct_payload_document_navigation_redirects_to_wrapper() -> None:
    response = _client(replay_origin=True).get(
        "/render/100/https://example.com/page",
        headers={"Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none"},
        follow_redirects=False,
    )
    assert response.status_code == 307
    assert response.headers["location"] == "http://localhost:8000/render/100/https://example.com/page"


def test_payload_document_navigation_redirects_even_when_reached_from_another_site() -> None:
    response = _client(replay_origin=True).get(
        "/render/100/https://example.com/page",
        headers={"Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    )
    assert response.status_code == 307


def test_replay_origin_exposes_no_operator_api_surface() -> None:
    client = TestClient(create_app(), base_url="http://replay.localhost:8000")
    response = client.get("/api/settings")
    assert response.status_code == 404


def test_timemap_is_get_only_and_uses_unix_seconds() -> None:
    page = {
        "mementos": [
            {
                "capture_kind": "get",
                "capture_id": 4,
                "timestamp": 100,
                "memento_url": "http://localhost:8000/render/100/https://example.com/page",
            }
        ],
        "cdxj_mementos": [],
        "has_more": False,
        "source": "get_captures",
    }
    with patch("webarchiver.replay.memento_http.memento_service.timemap_page_records", return_value=page):
        response = _client().get("/api/replay/timemap?url=https://example.com/page")

    assert response.status_code == 200
    payload = response.json()
    assert payload["page"]["source"] == "get_captures"
    assert payload["mementos"] == page["mementos"]
    assert payload["mementos"][0]["timestamp"] == 100


def test_timegate_accepts_unix_timestamp_and_redirects_to_wayback_path() -> None:
    selected = {
        "capture_kind": "get",
        "capture_id": 4,
        "timestamp": 90,
        "memento_url": "http://localhost:8000/render/90/https://example.com/page",
    }
    with patch("webarchiver.replay.memento_service.timegate_memento", return_value=selected) as lookup:
        response = _client().get(
            "/api/replay/timegate?url=https://example.com/page&timestamp=100",
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == selected["memento_url"]
    lookup.assert_called_once()
    assert lookup.call_args.kwargs["target_second"] == 100


def test_removed_urlkey_coverage_endpoint_is_not_routed() -> None:
    response = _client().get("/api/replay/urlkey-index-coverage-profile")
    assert response.status_code == 404

