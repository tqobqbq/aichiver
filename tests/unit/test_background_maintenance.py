from __future__ import annotations

import pytest

from webarchiver.api.background_maintenance import BackgroundMaintenanceConfig, BackgroundMaintenanceService


def test_background_maintenance_config_validates_probe_limits() -> None:
    with pytest.raises(ValueError, match="frontier_projection_batch_size"):
        BackgroundMaintenanceConfig(frontier_projection_batch_size=0)
    with pytest.raises(ValueError, match="generated_site_crawler_due_scan_batch_size"):
        BackgroundMaintenanceConfig(generated_site_crawler_due_scan_batch_size=0)


def test_tick_frontier_projection_calls_runtime_projection_and_closes_session() -> None:
    runner = _Runner()
    session = _Session()
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=lambda: session,
        config=BackgroundMaintenanceConfig(frontier_projection_batch_size=25),
    )

    service.tick_frontier_projection()

    assert runner.project_calls == [(session, 25, True)]
    assert session.closed is True
    snapshot = service.status_snapshot()
    assert snapshot["frontier_projection"]["tick_count"] == 1
    assert snapshot["frontier_projection"]["last_error"] is None


def test_tick_generated_site_crawler_due_scan_calls_direct_due_scan() -> None:
    runner = _Runner()
    site_crawlers = _SiteCrawlerService()
    session = _Session()
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        generated_site_crawler_service=site_crawlers,
        session_factory=lambda: session,
        config=BackgroundMaintenanceConfig(generated_site_crawler_due_scan_batch_size=12),
    )

    service.tick_generated_site_crawler_due_scan()

    assert site_crawlers.calls == [(session, 12)]
    assert session.closed is True
    snapshot = service.status_snapshot()
    assert snapshot["generated_site_crawler_due_scan"]["tick_count"] == 1


class _Runner:
    def __init__(self) -> None:
        self.project_calls = []

    def project_frontier(self, session, *, limit, include_suppressed):
        self.project_calls.append((session, limit, include_suppressed))
        return []


class _SiteCrawlerService:
    def __init__(self) -> None:
        self.calls = []

    def list_due_schedule_crawlers(self, session, *, limit):
        self.calls.append((session, limit))
        return {"crawlers": []}


class _Session:
    def __init__(self) -> None:
        self.closed = False
        self.rolled_back = False

    def close(self) -> None:
        self.closed = True

    def rollback(self) -> None:
        self.rolled_back = True
