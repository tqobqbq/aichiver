from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from dataclasses import replace
import gzip

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.artifact_identity import artifact_content_hash, artifact_content_key
from aichiver.capture_identity import pack_capture_id
from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.api.replay import render_router
from aichiver.archive.replay.capture_lookup import ReplaySelection, ReplayStorageError
from aichiver.request_identity import (
    MULTIPART_BOUNDARY,
)
from aichiver.time import PROJECT_EPOCH_UTC, encode_project_second, unix_seconds


EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)


def _client(*, replay_origin: bool = False) -> TestClient:
    app = FastAPI()
    app.include_router(render_router)

    def session_override():
        yield MagicMock()

    app.dependency_overrides[db_session] = session_override
    app.state.resources = SimpleNamespace(script_resources=SimpleNamespace(storage=None))
    base_url = "http://replay.localhost:8000" if replay_origin else "http://localhost:8000"
    return TestClient(app, base_url=base_url)


def _selection(
    *, kind: str = "get", capture_second: int = 100, status: int = 200,
    content_type: str = "application/octet-stream", url_kind: str | None = None,
) -> ReplaySelection:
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
        error_kind=None,
        error_message=None,
        url_kind=url_kind,
    )
    artifact = SimpleNamespace(
        id=9,
        size_bytes=len(payload),
        content_hash=artifact_content_hash(content_key),
        content_key=content_key,
    )
    return ReplaySelection(
        kind=kind,
        capture=capture,
        url=SimpleNamespace(id=3),
        artifact=artifact,
        original_url="https://example.com/page",
        capture_second=EPOCH_UNIX_SECOND + capture_second,
        response_content_type=content_type,
    )


def test_app_origin_returns_cross_origin_sandbox_wrapper() -> None:
    response = _client().get("/render/100/https://example.com/a?q=one%20two#part")

    assert response.status_code == 200
    assert 'sandbox="allow-scripts allow-forms"' in response.text
    assert "http://localhost:8000/replay/render/100/https://example.com/a?q=one%20two" in response.text
    assert "window.location.hash" in response.text
    assert "frame-src http://localhost:8000/replay" in response.headers["content-security-policy"]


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
    selection = _selection(capture_second=95, status=203, content_type="text/html")
    source = b'<html><head></head><body><img src="/logo.png"><script>fetch("/api")</script></body></html>'
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection) as lookup,
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page",
            headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-site"},
        )

    assert response.status_code == 203
    assert f"http://replay.localhost:8000/render/{EPOCH_UNIX_SECOND + 95}/https://example.com/logo.png" in response.text
    assert "data-aichiver-replay-runtime" in response.text
    assert "x-archive-candidate-count" not in response.headers
    assert response.headers["x-archive-capture-timestamp"] == str(EPOCH_UNIX_SECOND + 95)
    assert "connect-src 'self'" in response.headers["content-security-policy"]
    assert "frame-ancestors http://localhost:8000 http://replay.localhost:8000" in response.headers[
        "content-security-policy"
    ]
    lookup.assert_called_once()
    assert lookup.call_args.args[1:] == ("https://example.com/page", 100)


@pytest.mark.parametrize("header,codec,meta", [
    ("text/html", "euc_jp", "euc-jp"),
    ("text/html; charset=windows-31j", "cp932", "utf-8"),
])
def test_replay_uses_the_same_web_decoder_as_host_and_review(header, codec, meta):
    source = f'<html><head><meta charset="{meta}"><title>日本語</title></head><body>本文</body></html>'.encode(codec)
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=_selection(content_type=header)),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get("/render/100/https://example.com/page", headers={"Sec-Fetch-Dest": "iframe"})
    assert response.status_code == 200
    assert "日本語" in response.text and "本文" in response.text and "�" not in response.text
    assert response.headers["content-type"] == "text/html; charset=utf-8"


@pytest.mark.parametrize("content_type", ["application/octet-stream", "unknown/unknown", "*/*"])
def test_replay_uses_persisted_page_kind_with_an_unknown_declaration(content_type: str) -> None:
    source = '<meta charset="Shift_JIS"><p>日本語</p><img src="/image.png">'.encode("cp932")
    selection = _selection(content_type=content_type, url_kind="page")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page", headers={"Sec-Fetch-Dest": "iframe"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "日本語" in response.text
    assert "data-aichiver-replay-runtime" in response.text
    assert f"/render/{selection.capture_second}/https://example.com/image.png" in response.text


@pytest.mark.parametrize("content_type, url_kind, destination, source", [
    ("text/html", "resource", "iframe", b'<img src="/unchanged.png">\xff'),
    ("text/html", "attachment", "iframe", b'<img src="/unchanged.png">\xff'),
    ("application/xhtml+xml", "attachment", "iframe", b'<img src="/unchanged.png"/>'),
    ("application/vnd.ms-htmlhelp", None, "iframe", b'<img src="/unchanged.png">\xff'),
    ("text/x-scss", None, "style", b'body{background:url("/unchanged.png")}\xff'),
    ("application/octet-stream", "attachment", "iframe", b'<img src="/unchanged.png">'),
])
def test_non_page_or_unsupported_mime_replay_is_byte_exact(content_type, url_kind, destination, source):
    selection = _selection(content_type=content_type, url_kind=url_kind)
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/file", headers={"Sec-Fetch-Dest": destination},
        )
    assert response.status_code == 200
    assert response.content == source
    assert response.headers["content-type"] == content_type
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("media_type", [
    "text/javascript", "application/javascript", "application/x-javascript",
    "application/ecmascript", "text/ecmascript",
])
def test_replay_rewrites_modules_for_each_supported_javascript_type(media_type: str) -> None:
    selection = _selection(content_type=f"{media_type}; charset=Shift_JIS", url_kind="resource")
    source = 'import "/dependency.js"; const label = "日本語";'.encode("cp932")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/app.js", headers={"Sec-Fetch-Dest": "script"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/javascript; charset=utf-8"
    assert "日本語" in response.text
    assert f"/render/{selection.capture_second}/https://example.com/dependency.js" in response.text
    assert "self.importScripts =" not in response.text


@pytest.mark.parametrize("destination", ["worker", "sharedworker"])
def test_x_javascript_worker_replay_injects_runtime(destination: str) -> None:
    selection = _selection(content_type="application/x-javascript", url_kind="resource")
    source = b'fetch("/api");'
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/worker.js", headers={"Sec-Fetch-Dest": destination},
        )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/javascript; charset=utf-8"
    assert "self.importScripts =" in response.text
    assert "urls.map(toReplayUrl)" in response.text
    assert response.content.endswith(source)


@pytest.mark.parametrize("content_type", ["text/javascript", "application/x-javascript; charset=Shift_JIS"])
def test_unchanged_javascript_retains_original_bytes_and_declaration(content_type: str) -> None:
    selection = _selection(content_type=content_type, url_kind="resource")
    source = 'const label = "日本語";\r\n'.encode("cp932")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=source),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/app.js", headers={"Sec-Fetch-Dest": "script"},
        )
    assert response.status_code == 200
    assert response.content == source
    assert response.headers["content-type"] == content_type


def test_child_resource_uses_selected_parent_capture_second() -> None:
    selection = _selection(capture_second=91, content_type="text/css")
    css = b"body{background:url('/image.png')}"
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=css),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/site.css",
            headers={"Sec-Fetch-Dest": "style", "Sec-Fetch-Site": "same-origin"},
        )

    assert response.status_code == 200
    assert f"http://replay.localhost:8000/render/{EPOCH_UNIX_SECOND + 91}/https://example.com/image.png" in response.text


@pytest.mark.parametrize("valid", [True, False])
def test_replay_explicitly_decodes_an_entity_before_rewriting(valid):
    source = b'<html><head></head><body><img src="/logo.png"></body></html>'
    entity = gzip.compress(source) if valid else source
    selection = replace(_selection(content_type="text/html"), response_content_encoding="gzip")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.archive.replay.capture_lookup.selection.read_selection_bytes", return_value=entity),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page", headers={"Sec-Fetch-Dest": "iframe"},
        )
    if valid:
        assert response.status_code == 200
        assert "data-aichiver-replay-runtime" in response.text
        assert "content-encoding" not in response.headers
    else:
        assert response.status_code == 422
        assert "invalid HTTP gzip entity" in response.json()["detail"]


@pytest.mark.parametrize(
    ("persisted_content_type", "fetch_destination", "stored"),
    [
        (
            "multipart/x-mixed-replace",
            "image",
            b"--source-boundary"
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
        (
            "application/x-javascript",
            "sharedworker",
            b'import "/must-remain-byte-exact";',
        ),
        (
            "text/javascript",
            "script",
            b'import "/must-remain-byte-exact";',
        ),
    ],
)
@pytest.mark.parametrize("url_kind", [None, "page"])
def test_response_boundary_preserves_entity_and_source_boundary(
    persisted_content_type: str,
    fetch_destination: str,
    stored: bytes,
    url_kind: str | None,
) -> None:
    selection = _selection(
        content_type=f'{persisted_content_type}; boundary="source-boundary"', url_kind=url_kind,
    )
    with (
        patch(
            "aichiver.api.replay.capture_lookup.nearest_get_capture",
            return_value=selection,
        ),
        patch(
            "aichiver.api.replay.capture_lookup.read_decoded_selection_bytes",
            return_value=stored,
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
    assert response.headers["content-type"] == f'{persisted_content_type}; boundary="source-boundary"'


@pytest.mark.parametrize("url_kind", [None, "page"])
def test_boundaryless_multipart_replay_does_not_invent_boundary(url_kind: str | None) -> None:
    selection = _selection(content_type="multipart/x-mixed-replace", url_kind=url_kind)
    stored = b"opaque multipart bytes without declared framing"
    with (
        patch(
            "aichiver.api.replay.capture_lookup.nearest_get_capture",
            return_value=selection,
        ),
        patch(
            "aichiver.api.replay.capture_lookup.read_decoded_selection_bytes",
            return_value=stored,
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
    selection = _selection(kind="post", capture_second=99, content_type="application/json")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_post_capture", return_value=selection) as post_lookup,
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture") as get_lookup,
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=b'{"saved":true}'),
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
    selection = _selection(kind="post", capture_second=99, content_type="text/plain")
    source_boundary = "BrowserBoundary123"
    body = (
        b"--BrowserBoundary123\r\n"
        b'Content-Disposition: form-data; name="value"\r\n'
        b"\r\narchived\r\n"
        b"--BrowserBoundary123--\r\n"
    )
    with (
        patch(
            "aichiver.api.replay.capture_lookup.nearest_post_capture",
            return_value=selection,
        ) as post_lookup,
        patch(
            "aichiver.api.replay.capture_lookup.read_decoded_selection_bytes",
            return_value=b"ok",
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
        b"--" + MULTIPART_BOUNDARY.encode("ascii")
    ) == 2


def test_post_replay_accepts_a_longer_boundary_for_the_same_captured_identity() -> None:
    from site_package_sdk import FetchRequest
    from aichiver.request_identity import normalize_request_identity

    profile = "x" * 216
    captured = FetchRequest(
        "https://example.com/form", method="POST", body=b"--a--\r\n",
        content_type=f'multipart/form-data; boundary=a; x="{profile}"',
    )
    expected = normalize_request_identity(captured.content_type, captured.body)
    boundary = "BrowserBoundaryForTheSameArchivedEntity"
    replay_type = f'multipart/form-data; boundary={boundary}; x="{profile}"'
    selection = _selection(kind="post", content_type="text/plain")
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_post_capture", return_value=selection) as lookup,
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes", return_value=b"saved"),
    ):
        response = _client(replay_origin=True).post(
            "/render/100/https://example.com/form",
            content=f"--{boundary}--\r\n".encode("ascii"),
            headers={"Content-Type": replay_type, "Sec-Fetch-Dest": "empty"},
        )
    assert len(captured.content_type) == 255
    assert len(replay_type) > 255
    assert response.status_code == 200
    assert response.content == b"saved"
    assert lookup.call_args.args[2] == expected


def test_unmatched_get_and_post_fail_locally() -> None:
    client = _client(replay_origin=True)
    with patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=None):
        get_response = client.get(
            "/render/1/https://origin.invalid/missing",
            headers={"Sec-Fetch-Dest": "image", "Sec-Fetch-Site": "same-origin"},
        )
    with patch("aichiver.api.replay.capture_lookup.nearest_post_capture", return_value=None):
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


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_selected_graph_corruption_returns_service_unavailable(method: str) -> None:
    from aichiver.archive.replay.capture_lookup import ReplayGraphError

    app = create_app()
    app.dependency_overrides[db_session] = lambda: MagicMock()
    client = TestClient(app, base_url="http://replay.localhost:8000")
    with (
        patch(
            f"aichiver.api.replay.capture_lookup.nearest_{method.lower()}_capture",
            side_effect=ReplayGraphError("selected capture graph is incomplete"),
        ) as lookup,
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes") as read,
    ):
        response = client.request(
            method,
            "/render/100/https://example.com/page",
            content=b"x=1" if method == "POST" else b"",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Sec-Fetch-Dest": "iframe",
                "Sec-Fetch-Site": "same-site",
            },
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "selected capture graph is incomplete"}
    lookup.assert_called_once()
    read.assert_not_called()


def test_storage_corruption_is_not_hidden_by_selecting_another_capture() -> None:
    selection = _selection()
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch(
            "aichiver.api.replay.capture_lookup.read_decoded_selection_bytes",
            side_effect=ReplayStorageError("archived payload is corrupt"),
        ),
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page",
            headers={"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Site": "same-site"},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "archived payload is corrupt"}


@pytest.mark.parametrize("has_body", [False, True])
def test_failed_capture_is_not_replayed_as_a_success(has_body: bool) -> None:
    from dataclasses import replace
    selection = _selection()
    selection.capture.error_kind = "network_error"
    selection.capture.error_message = "stream interrupted"
    if not has_body:
        selection = replace(selection, artifact=None)
    with (
        patch("aichiver.api.replay.capture_lookup.nearest_get_capture", return_value=selection),
        patch("aichiver.api.replay.capture_lookup.read_decoded_selection_bytes") as read,
    ):
        response = _client(replay_origin=True).get(
            "/render/100/https://example.com/page", headers={"Sec-Fetch-Dest": "iframe"},
        )
    assert response.status_code == 422
    assert response.json()["detail"]["has_body"] is has_body
    read.assert_not_called()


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
    client = TestClient(
        create_app(),
        base_url="http://replay.localhost:8000",
    )
    response = client.get("/api/settings")
    assert response.status_code == 404


def test_removed_urlkey_coverage_endpoint_is_not_routed() -> None:
    response = _client().get("/api/replay/urlkey-index-coverage-profile")
    assert response.status_code == 404
