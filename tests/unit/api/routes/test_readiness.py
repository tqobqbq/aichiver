from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aichiver.api.routes.readiness import (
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
    payload = {"profile": "aichiver-artifact-storage-health-v1", "status": "healthy"}

    with patch(
        "aichiver.api.routes.readiness.build_artifact_storage_health",
        return_value=payload,
    ) as builder:
        result = get_storage_health(prefix="get-artifacts/", db=db)

    builder.assert_called_once_with(db, prefix="get-artifacts/")
    assert result == payload


def test_readiness_includes_the_in_memory_production_runtime_state() -> None:
    db = MagicMock()
    runtime_status = {
        "profile": "aichiver-runtime-slots-v1",
        "execution": {"available": True, "ready": True},
        "learning": {"available": True, "ready": False, "disabled": True},
        "governance": {"available": True, "ready": True},
        "authoring": {"available": False, "ready": False},
    }
    preflight_status = {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "not_ready",
        "reasons": ["CLI agent provider is unavailable"],
    }
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                runtime_manager=SimpleNamespace(
                    status_snapshot=lambda: runtime_status,
                    authoring_preflight_snapshot=lambda: preflight_status,
                )
            )
        )
    )

    with patch(
        "aichiver.api.routes.readiness.build_readiness_snapshot",
        return_value={
            "execution_readiness": {
                "profile": "aichiver-execution-readiness-v1",
                "plane": "execution",
                "status": "ready",
            }
        },
    ):
        result = get_readiness(request=request, db=db)

    assert result["runtime_slots"] is runtime_status
    assert result["authoring_preflight"] is preflight_status
    assert result["execution_readiness"]["status"] == "ready"
    assert result["runtime_slots"]["execution"]["ready"] is True
    assert result["runtime_slots"]["authoring"]["ready"] is False
    assert "execution_runtime" not in result
    assert "learning_runtime" not in result
    assert "governance_runtime" not in result
    assert "authoring_runtime" not in result


def test_site_ai_agent_preflight_route_uses_runtime_facade() -> None:
    payload = {"profile": "aichiver-site-ai-agent-preflight-v1", "status": "ready"}
    facade = MagicMock(return_value=payload)
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                runtime_manager=SimpleNamespace(
                    authoring_preflight_snapshot=facade,
                )
            )
        )
    )

    result = get_site_ai_agent_preflight(request=request)

    facade.assert_called_once_with()
    assert result == payload
