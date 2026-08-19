from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from aichiver.api.app import DIST_INDEX
from aichiver.composition.api_application import build_api_application

ROOT = Path(__file__).resolve().parents[3]
FRONTEND_SRC = ROOT / "frontend" / "src"


def _frontend_source_text() -> str:
    files = sorted(FRONTEND_SRC.rglob("*.ts")) + sorted(FRONTEND_SRC.rglob("*.tsx"))
    assert files, "frontend/src must contain TypeScript sources"
    return "\n".join(path.read_text(encoding="utf-8") for path in files)


def test_index_serves_built_console_or_build_instructions() -> None:
    client = TestClient(build_api_application())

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
    client = TestClient(build_api_application())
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
        client = TestClient(build_api_application())
        index_response = client.get("/")
        assert index_response.status_code == 200
        assert 'src="/assets/app-abc.js"' in index_response.text

        bundle_response = client.get("/assets/app-abc.js")
        assert bundle_response.status_code == 200
        assert bundle_response.text == "console.log('test');"


def test_frontend_sources_target_operational_apis() -> None:
    source = _frontend_source_text()

    assert "/api/readiness" in source
    assert "/api/overview/operator" in source
    assert "/api/frontier/summary" in source
    assert "/api/captures" in source
    assert "/api/archive/captures" in source
    assert "/api/tables" in source
    assert "/api/archive/history" in source
    assert "/render/" in source
    assert "/api/settings" in source
    assert "/api/human-labels" in source
    assert "/api/site-ai/packages" in source
    assert "/api/site-ai/jobs" in source


def test_frontend_sources_cover_console_surfaces() -> None:
    source = _frontend_source_text()

    # Status + operator dashboards.
    assert "Readiness" in source
    assert "Execution" in source
    assert "Learning" in source
    assert "Governance" in source
    assert "Authoring provider" in source
    assert "Search metadata" in source
    assert "Site AI Packages" in source
    assert "Schema & Gate" in source
    assert "Runtime & Security" in source
    assert "Frontier Queue" in source
    assert "Sweep Status" in source
    # Crawl console, search, browsing, review surfaces.
    assert "Manual Capture" in source
    assert "Capture Timeline" in source
    assert "URL Search" in source
    assert "Table Browser" in source
    assert "Archived Replay" in source
    assert "Unfinished jobs" in source
    assert "Review Item" in source
    assert "Apex workflow" in source
    assert "Human review" in source
    assert "Package registry" in source
    assert "Environment Configuration" in source
    # Readiness payload fields the console must keep consuming.
    assert "metadata_search_visible" in source
    assert "content_search_enabled" in source
    assert "active_package_count" in source
    assert "updating_package_count" in source
    assert "waiting_apex_count" in source


def test_frontend_does_not_call_removed_endpoints() -> None:
    source = _frontend_source_text()

    # The autonomy storage-check endpoint was removed with the autonomy pillar.
    assert "check-storage" not in source
    assert "autonomy_storage_check" not in source
    assert "/api/captures/execute" not in source
    assert "/api/generated-scripts" not in source
    assert "/api/llm-jobs" not in source
    assert "/api/site-ai/generate" not in source
    assert "operation: 'generate'" not in source
    assert "/api/frontier/run-next" not in source


def test_no_authentication_surface_is_advertised() -> None:
    client = TestClient(build_api_application())

    response = client.get("/api/auth/status")

    assert response.status_code == 404


def test_legacy_vanilla_console_files_are_gone() -> None:
    web_dir = ROOT / "src" / "aichiver" / "web"
    assert not (web_dir / "templates").exists()
    assert not (web_dir / "static").exists()
