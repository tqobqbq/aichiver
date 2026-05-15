from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_replay import render_replay_capture, replay_resource


def test_replay_routes_exist() -> None:
    assert callable(render_replay_capture)
    assert callable(replay_resource)


def test_replay_render_rewrites_capture_html() -> None:
    client = TestClient(create_app())
    capture = type("CaptureRow", (), {"id": 4, "final_url": "https://example.com/page", "is_deleted": False})()

    with patch("webarchiver.api.routes_replay.service.render_capture", return_value='<html><head></head><body><img src="/logo.png"></body></html>'), patch(
        "webarchiver.api.routes_replay._capture_row",
        return_value=capture,
    ):
        response = client.get("/api/replay/get/4/render")

    assert response.status_code == 200
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Flogo.png" in response.text
    assert "data-webarchiver-replay-runtime" in response.text


def test_replay_resource_returns_404_when_resource_not_archived() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_replay._response_capture_for_url", return_value=None):
        response = client.get("/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fmissing.png")

    assert response.status_code == 404
    assert response.json() == {"detail": "replay resource not archived"}


def test_replay_resource_serves_archived_get_artifact() -> None:
    artifact = type("Artifact", (), {"id": 8, "storage_path": "get-artifacts/logo.png", "content_type_code": None})()
    capture = type(
        "Capture",
        (),
        {
            "id": 6,
            "kind": "get",
            "final_url": "https://example.com/logo.png",
            "artifact_id": 8,
            "content_type_code": None,
        },
    )()
    db = MagicMock()

    with patch("webarchiver.api.routes_replay._response_capture_for_url", return_value=capture), patch(
        "webarchiver.api.routes_replay._artifact_row",
        return_value=artifact,
    ), patch("webarchiver.api.routes_replay._read_artifact_bytes", return_value=b"image-bytes"):
        response = replay_resource("get", 4, "https://example.com/logo.png", db=db)

    assert response.body == b"image-bytes"
