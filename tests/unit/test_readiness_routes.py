from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import (
    get_readiness,
    get_site_ai_agent_preflight,
    get_storage_health,
    router,
)


def test_readiness_router_has_only_current_diagnostic_surfaces() -> None:
    assert {route.path for route in router.routes} == {
        "/api/readiness",
        "/api/readiness/site-ai-agent",
        "/api/readiness/storage",
    }


def test_storage_health_route_uses_storage_health_builder() -> None:
    db = MagicMock()
    payload = {"profile": "webarchiver-artifact-storage-health-v1", "status": "healthy"}

    with patch("webarchiver.api.routes_readiness.build_artifact_storage_health", return_value=payload) as builder:
        result = get_storage_health(prefix="get-artifacts/", db=db)

    builder.assert_called_once_with(db, prefix="get-artifacts/")
    assert result == payload


def test_readiness_includes_the_in_memory_production_runtime_state() -> None:
    db = MagicMock()
    runtime_status = {"available": True, "ready": True, "quarantined": False}
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                site_ai_runtime=SimpleNamespace(
                    status_snapshot=lambda: runtime_status,
                )
            )
        )
    )

    with patch(
        "webarchiver.api.routes_readiness.build_readiness_snapshot",
        return_value={"readiness_summary": {"status": "ready"}},
    ):
        result = get_readiness(request=request, db=db)

    assert result["site_ai_runtime"] is runtime_status


def test_site_ai_agent_preflight_route_uses_preflight_builder() -> None:
    payload = {"profile": "webarchiver-site-ai-agent-preflight-v1", "status": "ready"}
    settings = SimpleNamespace(
        site_ai_data_database_url="postgresql+psycopg://site_ai@localhost/data"
    )

    with patch(
        "webarchiver.api.routes_readiness.build_site_ai_agent_preflight",
        return_value=payload,
    ) as builder, patch(
        "webarchiver.api.routes_readiness.get_settings",
        return_value=settings,
    ):
        result = get_site_ai_agent_preflight()

    builder.assert_called_once_with(settings.site_ai_data_database_url)
    assert result == payload
