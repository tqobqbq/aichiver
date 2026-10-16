from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from aichiver.api.readiness import get_readiness, router


def test_readiness_router_has_one_online_diagnostic_surface() -> None:
    assert {route.path for route in router.routes} == {"/api/readiness"}


def test_readiness_includes_the_in_memory_production_runtime_state() -> None:
    db = MagicMock()
    storage = object()
    runtime_status = {"state": "ready", "package_runtime": {"cell_count": 2}}
    preflight_status = {"status": "not_ready", "reasons": ["CLI agent provider is unavailable"]}
    resources = SimpleNamespace(
        script_resources=SimpleNamespace(storage=storage),
        status_snapshot=lambda: runtime_status,
        authoring_preflight=preflight_status,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=resources)))

    with patch(
        "aichiver.api.readiness.build_readiness_snapshot",
        return_value={"execution_readiness": {"status": "ready"}},
    ) as readiness:
        result = get_readiness(request=request, db=db)

    readiness.assert_called_once_with(db, storage=storage)
    assert result == {
        "execution_readiness": {"status": "ready"},
        "runtime": runtime_status,
        "authoring_preflight": preflight_status,
    }
