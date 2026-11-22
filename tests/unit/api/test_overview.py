from __future__ import annotations

from datetime import UTC, datetime
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from aichiver.api.overview import operator_dashboard
from aichiver.api.readiness import get_readiness
from aichiver.application.platform.display_counts import DisplayCounts

_READY_SCHEMA = {
    "status": "ready",
    "current_revision": "0001_fresh_schema",
    "expected_revision": "0001_fresh_schema",
    "reasons": [],
}
_LIGHT_READINESS = {
    "db_schema": _READY_SCHEMA,
    "execution_readiness": {
        "status": "ready",
        "reasons": ["execution is ready"],
        "checks": {"db_schema_ready": True},
    },
}
_RUNTIME = {"package_runtime": {"cell_target": 2, "active_count": 1,
                                  "blocked_package_ids": [4], "runs": [{"run_id": "live-run"}]}}
_PREFLIGHT = {"status": "not_ready", "reasons": ["CLI provider unavailable"]}


class _CountsCache:
    def __init__(self, counts: DisplayCounts) -> None:
        self.counts = counts
        self.reads: list[bool] = []

    def read(self, _db: object, *, refresh: bool = False) -> DisplayCounts:
        self.reads.append(refresh)
        return self.counts


def _counts() -> DisplayCounts:
    return DisplayCounts(
        computed_at=datetime(2026, 9, 19, 12, tzinfo=UTC),
        frontier_estimated_total=3,
        package_total=3,
        ready_package_count=2,
        waiting_package_count=1,
        modifying_package_count=0,
        unavailable_package_count=0,
        waiting_apex_count=1,
        unfinished_job_count=2,
    )


def _request(cache: _CountsCache) -> SimpleNamespace:
    resources = SimpleNamespace(
        display_counts=cache, script_resources=SimpleNamespace(storage=None),
        status_snapshot=lambda: _RUNTIME, authoring_preflight=_PREFLIGHT,
    )
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=resources)))


def test_api_app_imports_in_a_fresh_process_without_a_readiness_cycle() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "from aichiver.api.app import create_app"],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_operator_dashboard_joins_live_readiness_with_shared_display_counts() -> None:
    cache = _CountsCache(_counts())
    request = _request(cache)
    db = object()

    with patch("aichiver.api.readiness.build_readiness_snapshot", side_effect=lambda *args, **kwargs: dict(_LIGHT_READINESS)):
        result = operator_dashboard(request=request, db=db)  # type: ignore[arg-type]
        readiness = get_readiness(request=request, db=db)  # type: ignore[arg-type]

    assert {key: value for key, value in result.items() if key != "counts"} == readiness
    assert result["db_schema"] is _READY_SCHEMA
    assert result["runtime"] is _RUNTIME
    assert result["authoring_preflight"] is _PREFLIGHT
    assert result["execution_readiness"]["status"] == "ready"
    assert result["counts"] == {
        "computed_at": 1_789_819_200,
        "frontier": {"estimated_total": 3},
        "site_ai_packages": {
            "total": 3, "ready": 2, "waiting": 1, "modifying": 0,
            "unavailable": 0, "waiting_apex": 1,
        },
        "authoring_workflows": {"unfinished": 2},
    }
    assert "site_ai" not in result
    assert "schema" not in result
    assert cache.reads == [False]


def test_operator_dashboard_forwards_an_explicit_refresh_to_the_cache() -> None:
    cache = _CountsCache(_counts())

    with patch("aichiver.api.readiness.build_readiness_snapshot", return_value=dict(_LIGHT_READINESS)):
        operator_dashboard(request=_request(cache), refresh=True, db=object())  # type: ignore[arg-type]

    assert cache.reads == [True]


def test_operator_dashboard_preserves_schema_diagnostics() -> None:
    schema = {**_READY_SCHEMA, "status": "not_ready", "current_revision": None,
              "reasons": ["Alembic revision is missing"]}
    with patch("aichiver.api.readiness.build_readiness_snapshot", return_value={**_LIGHT_READINESS, "db_schema": schema}):
        result = operator_dashboard(request=_request(_CountsCache(_counts())), db=object())  # type: ignore[arg-type]
    assert result["db_schema"] is schema
