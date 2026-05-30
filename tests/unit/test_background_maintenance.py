from __future__ import annotations

import pytest

from webarchiver.api.background_maintenance import BackgroundMaintenanceConfig, BackgroundMaintenanceService


def test_background_maintenance_config_validates_probe_limits() -> None:
    with pytest.raises(ValueError, match="runtime_frontier_queue_refill_size"):
        BackgroundMaintenanceConfig(runtime_frontier_queue_refill_size=0)
    with pytest.raises(ValueError, match="generated_site_crawler_due_scan_batch_size"):
        BackgroundMaintenanceConfig(generated_site_crawler_due_scan_batch_size=0)


def test_tick_runtime_frontier_queue_refills_process_local_queue_and_closes_session() -> None:
    runner = _Runner()
    session = _Session()
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=lambda: session,
        config=BackgroundMaintenanceConfig(runtime_frontier_queue_refill_size=25),
    )

    service.tick_runtime_frontier_queue()

    assert runner.refill_calls == [(session, 25)]
    assert session.closed is True
    snapshot = service.status_snapshot()
    assert snapshot["runtime_frontier_queue"]["tick_count"] == 1
    assert snapshot["runtime_frontier_queue"]["last_error"] is None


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
        self.refill_calls = []

    def refill_runtime_frontier_queue(self, session, *, min_size):
        self.refill_calls.append((session, min_size))
        return {"queue_size_after": min_size}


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
