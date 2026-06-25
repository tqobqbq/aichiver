from __future__ import annotations

from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import get_site_ai_agent_preflight, get_storage_health, get_worker_preflight


def test_storage_health_route_uses_storage_health_builder() -> None:
    db = MagicMock()
    payload = {"profile": "webarchiver-artifact-storage-health-v1", "status": "healthy"}

    with patch("webarchiver.api.routes_readiness.build_artifact_storage_health", return_value=payload) as builder:
        result = get_storage_health(prefix="get-artifacts/", db=db)

    builder.assert_called_once_with(db, prefix="get-artifacts/")
    assert result == payload


def test_worker_preflight_route_uses_preflight_builder() -> None:
    payload = {"profile": "webarchiver-worker-preflight-v1", "status": "ready"}

    with patch("webarchiver.api.routes_readiness.build_worker_preflight", return_value=payload) as builder:
        result = get_worker_preflight(check_db=True)

    builder.assert_called_once_with(check_db=True)
    assert result == payload


def test_site_ai_agent_preflight_route_uses_preflight_builder() -> None:
    payload = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "ready"}

    with patch("webarchiver.api.routes_readiness.build_site_ai_agent_preflight", return_value=payload) as builder:
        result = get_site_ai_agent_preflight()

    builder.assert_called_once_with()
    assert result == payload
