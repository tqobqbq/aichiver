from __future__ import annotations

import pytest

from webarchiver.api.background_maintenance import BackgroundMaintenanceConfig, BackgroundMaintenanceService


def test_background_maintenance_config_validates_probe_limits() -> None:
    with pytest.raises(ValueError, match="frontier_probe_interval_seconds"):
        BackgroundMaintenanceConfig(frontier_probe_interval_seconds=0)


def test_tick_runtime_frontier_queue_is_a_db_free_process_probe() -> None:
    runner = _Runner()
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        config=BackgroundMaintenanceConfig(),
    )

    service.tick_runtime_frontier_queue()

    assert runner.status_calls == 1
    snapshot = service.status_snapshot()
    assert set(snapshot) == {"enabled", "runtime_frontier_queue"}
    assert snapshot["runtime_frontier_queue"]["tick_count"] == 1
    assert snapshot["runtime_frontier_queue"]["last_error"] is None
    assert snapshot["runtime_frontier_queue"]["last_result"] == {"profile": "sweep-frontier-status-v1"}

class _Runner:
    def __init__(self) -> None:
        self.status_calls = 0

    def runtime_frontier_queue_status(self):
        self.status_calls += 1
        return {"profile": "sweep-frontier-status-v1"}
