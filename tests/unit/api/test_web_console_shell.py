from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from aichiver.api.app import DIST_INDEX
from aichiver.api.app import create_app

def test_index_serves_built_console_or_build_instructions() -> None:
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert "Aichiver Operations" in response.text
    if DIST_INDEX.is_file():
        # Vite build output: a module script bundle plus the app mount point.
        assert 'id="root"' in response.text
        assert "/assets/" in response.text
    else:
        assert "make frontend-build" in response.text


def test_built_assets_are_mounted_when_dist_exists() -> None:
    if not DIST_INDEX.is_file():
        pytest.skip("frontend dist not built")
    client = TestClient(create_app())
    index = client.get("/").text
    marker = 'src="/assets/'
    assert marker in index
    asset_path = index.split(marker, 1)[1].split('"', 1)[0]

    response = client.get(f"/assets/{asset_path}")

    assert response.status_code == 200


def test_assets_mount_serves_bundles_on_demand(tmp_path: Path) -> None:
    """
    Regression test for the frozen-mount bug: even with dist absent at startup,
    bundles must serve as soon as 'make frontend-build' produces them (the index
    route checks DIST_INDEX per-request, so the /assets mount must do the same).
    """
    fake_dist = tmp_path / "dist"
    fake_dist.mkdir()
    fake_index = fake_dist / "index.html"
    fake_index.write_text('<html><script src="/assets/app-abc.js"></script></html>', encoding="utf-8")
    fake_assets = fake_dist / "assets"
    fake_assets.mkdir()
    fake_bundle = fake_assets / "app-abc.js"
    fake_bundle.write_text("console.log('test');", encoding="utf-8")

    with (
        patch("aichiver.api.app.DIST_DIR", fake_dist),
        patch("aichiver.api.app.DIST_INDEX", fake_index),
    ):
        client = TestClient(create_app())
        index_response = client.get("/")
        assert index_response.status_code == 200
        assert 'src="/assets/app-abc.js"' in index_response.text

        bundle_response = client.get("/assets/app-abc.js")
        assert bundle_response.status_code == 200
        assert bundle_response.text == "console.log('test');"


def test_no_authentication_surface_is_advertised() -> None:
    client = TestClient(create_app())

    response = client.get("/api/auth/status")

    assert response.status_code == 404
