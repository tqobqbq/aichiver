"""FastAPI background maintenance service.

The frontier scheduling model relies on a few periodic maintenance tasks that
are otherwise only run on explicit operator API hits:

* ``FrontierRunner.expire_stale_leases`` — reclaims worker leases whose owner
  crashed before completing the attempt; until this runs, the corresponding
  ``HostBudgetState.in_flight_count`` slot stays consumed.
* ``FrontierRunner.sync_frontier_ready_queue`` — keeps the compact hot ready
  queue warm from the bounded execution projection so normal ``run_next`` calls
  do not have to do projection sync work on every cold queue miss.
* ``TopicLearningService.recompute_branch_yield_metrics`` — refreshes host and
  path branch-yield aggregates consumed by frontier ranking and host pacing.
* ``FrontierRunner.frontier_worker_tick`` — optionally drives already-acquired
  shard worker leases through a small static worker assignment list.
* ``GeneratedSiteCrawlerService.record_due_schedule_requests`` — optionally
  records due generated site crawler schedule requests into the automation
  request ledger without executing crawlers or advancing cursors.
* ``GeneratedSiteCrawlerService.advance_terminal_schedule_cursors`` —
  optionally advances generated site crawler schedule cursors after terminal
  schedule requests, without executing crawlers, claiming workers, or
  completing requests.
* ``GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests`` —
  optionally reclaims expired generated crawler automation request claims,
  without executing crawlers, renewing claims, or advancing cursors.
* ``GeneratedSiteCrawlerService.expire_stale_payload_extraction_worker_leases`` —
  optionally marks expired active generated payload extraction worker liveness
  leases as expired, without probing worker processes or changing work item
  claims.
* ``GeneratedSiteCrawlerService.reclaim_expired_payload_extraction_work_items`` —
  optionally reclaims expired generated payload extraction work item claims,
  without reading payload bytes, running extractors, or probing worker
  processes.
* ``GeneratedSiteCrawlerService.reclaim_expired_payload_quality_alert_notification_claims`` —
  optionally reclaims expired generated payload quality alert notification
  claims, without sending notifications, reading payload bytes, or using
  webhook URLs.
* ``enqueue_missing_capture_search_index_work_items`` — optionally scans a
  bounded sample of captures missing ``capture_search_documents`` and enqueues
  them into the durable search index work queue without reading payload bytes.
* ``reclaim_expired_search_index_work_items`` — optionally reclaims expired
  claimed search index work items, without reading payload bytes or probing
  worker processes.
* ``expire_stale_search_index_worker_leases`` — optionally marks expired active
  search index worker liveness leases as expired, without probing worker
  processes or changing work item claims.
* ``record_search_index_work_item_worker_fleet_recommendation`` — optionally
  records compact search index worker fleet scaling recommendations, without
  mutating worker processes or invoking an autoscaler.
* ``record_search_index_worker_fleet_target`` — optionally records compact
  desired worker-count handoff targets for an external orchestrator, without
  calling Kubernetes or mutating worker processes.
* ``reclaim_expired_search_index_worker_fleet_targets`` — optionally reclaims
  expired external orchestrator target claims, without calling Kubernetes or
  probing worker processes.
* ``FrontierRunner.record_frontier_attempt_cold_export_manifest`` — optionally
  records bounded terminal frontier attempt cold-export manifests for attempts
  older than a configured cutoff, without reading payload bytes or deleting hot
  rows.
* ``FrontierRunner.export_pending_frontier_attempt_cold_export_artifacts`` —
  optionally writes compact cold-export artifacts for recorded manifests,
  without reading webpage payload bytes or deleting hot rows.

This module exposes a small ``BackgroundMaintenanceService`` plus a
``maintenance_lifespan`` async context manager so ``create_app()`` can opt in
to the background loop with one call. The service is **disabled by default**;
production deployments enable it via ``WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED=true``
so that test suites, one-off CLI invocations, and Alembic shells never spin up
unexpected background traffic against the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import text

from webarchiver.search.indexing import (
    enqueue_missing_capture_search_index_work_items,
    expire_stale_search_index_worker_leases,
    reclaim_expired_search_index_worker_fleet_targets,
    reclaim_expired_search_index_work_items,
    record_search_index_work_item_worker_fleet_recommendation,
    record_search_index_worker_fleet_target,
)

logger = logging.getLogger(__name__)

_DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS = 5.0
_DEFAULT_LEASE_RECLAIM_BATCH_SIZE = 100
_DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS = 5.0
_DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE = 500
_DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS = 60.0
_DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS = 1.0
_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE = 100
_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE = 100
_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE = 100
_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT = 3
_DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE = 100
_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE = 100
_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS = 300
_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS = 30.0
_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE = 100
_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS = 300
_DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS = 30.0
_DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE = 100
_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS = 30.0
_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE = 100
_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS = 300
_DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS = 30.0
_DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE = 100
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS = 60.0
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT = 100
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS = 60
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS = 120
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER = 50
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT = 1000
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP = "default"
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS = 60.0
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT = 100
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT = 0
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT = 1000
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP = "default"
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS = 30.0
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE = 100
_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP = "default"
_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS = 3600.0
_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE = 1000
_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS = 86400
_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS = 3600.0
_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE = 10


@dataclass(frozen=True)
class BackgroundWorkerTickAssignment:
    """A static worker lease generation that this process is allowed to tick.

    The background service deliberately does not acquire or rebalance worker
    leases. Operators must acquire the lease first and pass the current
    generation here, which keeps this loop from silently taking ownership in
    multi-instance deployments without leader election.
    """

    worker_id: str
    shard_id: int
    worker_lease_generation: int
    crawl_job_id: int | None = None

    def __post_init__(self) -> None:
        if not self.worker_id:
            raise ValueError("worker_id is required")
        if isinstance(self.shard_id, bool) or self.shard_id < 0:
            raise ValueError("shard_id must be >= 0")
        if isinstance(self.worker_lease_generation, bool) or self.worker_lease_generation < 1:
            raise ValueError("worker_lease_generation must be >= 1")
        if self.crawl_job_id is not None and (isinstance(self.crawl_job_id, bool) or self.crawl_job_id < 1):
            raise ValueError("crawl_job_id must be >= 1")


@dataclass
class BackgroundMaintenanceConfig:
    """Configuration for the in-process background maintenance loop."""

    enabled: bool = False
    lease_reclaim_interval_seconds: float = _DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS
    lease_reclaim_batch_size: int = _DEFAULT_LEASE_RECLAIM_BATCH_SIZE
    ready_queue_sync_interval_seconds: float = _DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS
    ready_queue_sync_batch_size: int = _DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE
    branch_yield_recompute_interval_seconds: float = _DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS
    frontier_worker_tick_interval_seconds: float = _DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS
    frontier_worker_tick_assignments: tuple[BackgroundWorkerTickAssignment, ...] = field(default_factory=tuple)
    generated_site_crawler_schedule_enqueue_interval_seconds: float = (
        _DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS
    )
    generated_site_crawler_schedule_enqueue_batch_size: int = (
        _DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE
    )
    generated_site_crawler_schedule_cursor_advance_interval_seconds: float = (
        _DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS
    )
    generated_site_crawler_schedule_cursor_advance_batch_size: int = (
        _DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE
    )
    generated_crawler_automation_stale_reclaim_interval_seconds: float = (
        _DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS
    )
    generated_crawler_automation_stale_reclaim_batch_size: int = (
        _DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE
    )
    generated_crawler_automation_stale_reclaim_max_stalled_count: int = (
        _DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT
    )
    generated_payload_worker_lease_expire_stale_interval_seconds: float = (
        _DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS
    )
    generated_payload_worker_lease_expire_stale_batch_size: int = (
        _DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE
    )
    generated_payload_work_item_reclaim_interval_seconds: float = (
        _DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS
    )
    generated_payload_work_item_reclaim_batch_size: int = (
        _DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE
    )
    generated_payload_work_item_reclaim_retry_delay_seconds: int = (
        _DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS
    )
    generated_payload_quality_notification_reclaim_interval_seconds: float = (
        _DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS
    )
    generated_payload_quality_notification_reclaim_batch_size: int = (
        _DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE
    )
    generated_payload_quality_notification_reclaim_retry_delay_seconds: int = (
        _DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS
    )
    search_index_coverage_repair_interval_seconds: float = _DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS
    search_index_coverage_repair_batch_size: int = _DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE
    search_index_work_item_reclaim_interval_seconds: float = (
        _DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS
    )
    search_index_work_item_reclaim_batch_size: int = _DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE
    search_index_work_item_reclaim_retry_delay_seconds: int = (
        _DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS
    )
    search_index_worker_lease_expire_stale_interval_seconds: float = (
        _DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS
    )
    search_index_worker_lease_expire_stale_batch_size: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE
    )
    search_index_worker_fleet_recommendation_interval_seconds: float = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS
    )
    search_index_worker_fleet_recommendation_limit: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT
    )
    search_index_worker_fleet_recommendation_expiring_soon_seconds: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS
    )
    search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS
    )
    search_index_worker_fleet_recommendation_target_ready_backlog_per_worker: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER
    )
    search_index_worker_fleet_recommendation_max_recommended_worker_count: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT
    )
    search_index_worker_fleet_recommendation_worker_group: str = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP
    )
    search_index_worker_fleet_recommendation_force_record: bool = False
    search_index_worker_fleet_target_interval_seconds: float = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS
    )
    search_index_worker_fleet_target_recommendation_limit: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT
    )
    search_index_worker_fleet_target_min_worker_count: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT
    )
    search_index_worker_fleet_target_max_worker_count: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT
    )
    search_index_worker_fleet_target_worker_group: str = _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP
    search_index_worker_fleet_target_force_record: bool = False
    search_index_worker_fleet_target_reclaim_interval_seconds: float = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS
    )
    search_index_worker_fleet_target_reclaim_batch_size: int = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE
    )
    search_index_worker_fleet_target_reclaim_worker_group: str = (
        _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP
    )
    frontier_attempt_cold_export_manifest_interval_seconds: float = (
        _DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS
    )
    frontier_attempt_cold_export_manifest_batch_size: int = (
        _DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE
    )
    frontier_attempt_cold_export_manifest_cutoff_age_seconds: int = (
        _DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS
    )
    frontier_attempt_cold_export_artifact_interval_seconds: float = (
        _DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS
    )
    frontier_attempt_cold_export_artifact_batch_size: int = (
        _DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE
    )
    advisory_locks_enabled: bool = False

    def __post_init__(self) -> None:
        if self.lease_reclaim_interval_seconds <= 0:
            raise ValueError("lease_reclaim_interval_seconds must be > 0")
        if isinstance(self.lease_reclaim_batch_size, bool) or self.lease_reclaim_batch_size < 1:
            raise ValueError("lease_reclaim_batch_size must be >= 1")
        if self.ready_queue_sync_interval_seconds <= 0:
            raise ValueError("ready_queue_sync_interval_seconds must be > 0")
        if isinstance(self.ready_queue_sync_batch_size, bool) or self.ready_queue_sync_batch_size < 1:
            raise ValueError("ready_queue_sync_batch_size must be >= 1")
        if self.branch_yield_recompute_interval_seconds <= 0:
            raise ValueError("branch_yield_recompute_interval_seconds must be > 0")
        if self.frontier_worker_tick_interval_seconds <= 0:
            raise ValueError("frontier_worker_tick_interval_seconds must be > 0")
        if self.generated_site_crawler_schedule_enqueue_interval_seconds <= 0:
            raise ValueError("generated_site_crawler_schedule_enqueue_interval_seconds must be > 0")
        if (
            isinstance(self.generated_site_crawler_schedule_enqueue_batch_size, bool)
            or self.generated_site_crawler_schedule_enqueue_batch_size < 1
        ):
            raise ValueError("generated_site_crawler_schedule_enqueue_batch_size must be >= 1")
        if self.generated_site_crawler_schedule_cursor_advance_interval_seconds <= 0:
            raise ValueError("generated_site_crawler_schedule_cursor_advance_interval_seconds must be > 0")
        if (
            isinstance(self.generated_site_crawler_schedule_cursor_advance_batch_size, bool)
            or self.generated_site_crawler_schedule_cursor_advance_batch_size < 1
        ):
            raise ValueError("generated_site_crawler_schedule_cursor_advance_batch_size must be >= 1")
        if self.generated_crawler_automation_stale_reclaim_interval_seconds <= 0:
            raise ValueError("generated_crawler_automation_stale_reclaim_interval_seconds must be > 0")
        if (
            isinstance(self.generated_crawler_automation_stale_reclaim_batch_size, bool)
            or self.generated_crawler_automation_stale_reclaim_batch_size < 1
        ):
            raise ValueError("generated_crawler_automation_stale_reclaim_batch_size must be >= 1")
        if (
            isinstance(self.generated_crawler_automation_stale_reclaim_max_stalled_count, bool)
            or self.generated_crawler_automation_stale_reclaim_max_stalled_count < 1
        ):
            raise ValueError("generated_crawler_automation_stale_reclaim_max_stalled_count must be >= 1")
        if self.generated_payload_worker_lease_expire_stale_interval_seconds <= 0:
            raise ValueError("generated_payload_worker_lease_expire_stale_interval_seconds must be > 0")
        if (
            isinstance(self.generated_payload_worker_lease_expire_stale_batch_size, bool)
            or self.generated_payload_worker_lease_expire_stale_batch_size < 1
        ):
            raise ValueError("generated_payload_worker_lease_expire_stale_batch_size must be >= 1")
        if self.generated_payload_work_item_reclaim_interval_seconds <= 0:
            raise ValueError("generated_payload_work_item_reclaim_interval_seconds must be > 0")
        if (
            isinstance(self.generated_payload_work_item_reclaim_batch_size, bool)
            or self.generated_payload_work_item_reclaim_batch_size < 1
        ):
            raise ValueError("generated_payload_work_item_reclaim_batch_size must be >= 1")
        if (
            isinstance(self.generated_payload_work_item_reclaim_retry_delay_seconds, bool)
            or self.generated_payload_work_item_reclaim_retry_delay_seconds < 0
        ):
            raise ValueError("generated_payload_work_item_reclaim_retry_delay_seconds must be >= 0")
        if self.generated_payload_quality_notification_reclaim_interval_seconds <= 0:
            raise ValueError("generated_payload_quality_notification_reclaim_interval_seconds must be > 0")
        if (
            isinstance(self.generated_payload_quality_notification_reclaim_batch_size, bool)
            or self.generated_payload_quality_notification_reclaim_batch_size < 1
        ):
            raise ValueError("generated_payload_quality_notification_reclaim_batch_size must be >= 1")
        if (
            isinstance(self.generated_payload_quality_notification_reclaim_retry_delay_seconds, bool)
            or self.generated_payload_quality_notification_reclaim_retry_delay_seconds < 0
        ):
            raise ValueError("generated_payload_quality_notification_reclaim_retry_delay_seconds must be >= 0")
        if self.search_index_coverage_repair_interval_seconds <= 0:
            raise ValueError("search_index_coverage_repair_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_coverage_repair_batch_size, bool)
            or self.search_index_coverage_repair_batch_size < 1
        ):
            raise ValueError("search_index_coverage_repair_batch_size must be >= 1")
        if self.search_index_work_item_reclaim_interval_seconds <= 0:
            raise ValueError("search_index_work_item_reclaim_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_work_item_reclaim_batch_size, bool)
            or self.search_index_work_item_reclaim_batch_size < 1
        ):
            raise ValueError("search_index_work_item_reclaim_batch_size must be >= 1")
        if (
            isinstance(self.search_index_work_item_reclaim_retry_delay_seconds, bool)
            or self.search_index_work_item_reclaim_retry_delay_seconds < 0
        ):
            raise ValueError("search_index_work_item_reclaim_retry_delay_seconds must be >= 0")
        if self.search_index_worker_lease_expire_stale_interval_seconds <= 0:
            raise ValueError("search_index_worker_lease_expire_stale_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_worker_lease_expire_stale_batch_size, bool)
            or self.search_index_worker_lease_expire_stale_batch_size < 1
        ):
            raise ValueError("search_index_worker_lease_expire_stale_batch_size must be >= 1")
        if self.search_index_worker_fleet_recommendation_interval_seconds <= 0:
            raise ValueError("search_index_worker_fleet_recommendation_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_worker_fleet_recommendation_limit, bool)
            or not 1 <= self.search_index_worker_fleet_recommendation_limit <= 1000
        ):
            raise ValueError("search_index_worker_fleet_recommendation_limit must be between 1 and 1000")
        if (
            isinstance(self.search_index_worker_fleet_recommendation_expiring_soon_seconds, bool)
            or not 0 <= self.search_index_worker_fleet_recommendation_expiring_soon_seconds <= 86_400
        ):
            raise ValueError("search_index_worker_fleet_recommendation_expiring_soon_seconds must be 0..86400")
        if (
            isinstance(self.search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds, bool)
            or not 1 <= self.search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds <= 86_400
        ):
            raise ValueError(
                "search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds must be 1..86400"
            )
        if (
            isinstance(self.search_index_worker_fleet_recommendation_target_ready_backlog_per_worker, bool)
            or not 1 <= self.search_index_worker_fleet_recommendation_target_ready_backlog_per_worker <= 1_000_000
        ):
            raise ValueError(
                "search_index_worker_fleet_recommendation_target_ready_backlog_per_worker must be 1..1000000"
            )
        if (
            isinstance(self.search_index_worker_fleet_recommendation_max_recommended_worker_count, bool)
            or not 1 <= self.search_index_worker_fleet_recommendation_max_recommended_worker_count <= 100_000
        ):
            raise ValueError("search_index_worker_fleet_recommendation_max_recommended_worker_count must be 1..100000")
        if not isinstance(self.search_index_worker_fleet_recommendation_worker_group, str) or not (
            self.search_index_worker_fleet_recommendation_worker_group.strip()
        ):
            raise ValueError("search_index_worker_fleet_recommendation_worker_group is required")
        if not isinstance(self.search_index_worker_fleet_recommendation_force_record, bool):
            raise ValueError("search_index_worker_fleet_recommendation_force_record must be a boolean")
        if self.search_index_worker_fleet_target_interval_seconds <= 0:
            raise ValueError("search_index_worker_fleet_target_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_worker_fleet_target_recommendation_limit, bool)
            or not 1 <= self.search_index_worker_fleet_target_recommendation_limit <= 1000
        ):
            raise ValueError("search_index_worker_fleet_target_recommendation_limit must be between 1 and 1000")
        if (
            isinstance(self.search_index_worker_fleet_target_min_worker_count, bool)
            or self.search_index_worker_fleet_target_min_worker_count < 0
        ):
            raise ValueError("search_index_worker_fleet_target_min_worker_count must be >= 0")
        if (
            isinstance(self.search_index_worker_fleet_target_max_worker_count, bool)
            or self.search_index_worker_fleet_target_max_worker_count < 1
        ):
            raise ValueError("search_index_worker_fleet_target_max_worker_count must be >= 1")
        if self.search_index_worker_fleet_target_min_worker_count > self.search_index_worker_fleet_target_max_worker_count:
            raise ValueError("search_index_worker_fleet_target_min_worker_count must be <= max worker count")
        if not isinstance(self.search_index_worker_fleet_target_worker_group, str) or not (
            self.search_index_worker_fleet_target_worker_group.strip()
        ):
            raise ValueError("search_index_worker_fleet_target_worker_group is required")
        if not isinstance(self.search_index_worker_fleet_target_force_record, bool):
            raise ValueError("search_index_worker_fleet_target_force_record must be a boolean")
        if self.search_index_worker_fleet_target_reclaim_interval_seconds <= 0:
            raise ValueError("search_index_worker_fleet_target_reclaim_interval_seconds must be > 0")
        if (
            isinstance(self.search_index_worker_fleet_target_reclaim_batch_size, bool)
            or self.search_index_worker_fleet_target_reclaim_batch_size < 1
        ):
            raise ValueError("search_index_worker_fleet_target_reclaim_batch_size must be >= 1")
        if not isinstance(self.search_index_worker_fleet_target_reclaim_worker_group, str) or not (
            self.search_index_worker_fleet_target_reclaim_worker_group.strip()
        ):
            raise ValueError("search_index_worker_fleet_target_reclaim_worker_group is required")
        if self.frontier_attempt_cold_export_manifest_interval_seconds <= 0:
            raise ValueError("frontier_attempt_cold_export_manifest_interval_seconds must be > 0")
        if (
            isinstance(self.frontier_attempt_cold_export_manifest_batch_size, bool)
            or self.frontier_attempt_cold_export_manifest_batch_size < 1
        ):
            raise ValueError("frontier_attempt_cold_export_manifest_batch_size must be >= 1")
        if (
            isinstance(self.frontier_attempt_cold_export_manifest_cutoff_age_seconds, bool)
            or self.frontier_attempt_cold_export_manifest_cutoff_age_seconds < 1
        ):
            raise ValueError("frontier_attempt_cold_export_manifest_cutoff_age_seconds must be >= 1")
        if self.frontier_attempt_cold_export_artifact_interval_seconds <= 0:
            raise ValueError("frontier_attempt_cold_export_artifact_interval_seconds must be > 0")
        if (
            isinstance(self.frontier_attempt_cold_export_artifact_batch_size, bool)
            or self.frontier_attempt_cold_export_artifact_batch_size < 1
        ):
            raise ValueError("frontier_attempt_cold_export_artifact_batch_size must be >= 1")
        self.frontier_worker_tick_assignments = tuple(self.frontier_worker_tick_assignments)


@dataclass
class _TaskStatus:
    name: str
    tick_count: int = 0
    error_count: int = 0
    last_error: str | None = None
    advisory_lock_skipped_count: int = 0
    advisory_lock_last_key: str | None = None
    advisory_lock_last_acquired: bool | None = None

    def snapshot(self, *, enabled: bool, advisory_locks_enabled: bool = False) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": "active" if enabled else "disabled",
            "tick_count": self.tick_count,
            "error_count": self.error_count,
            "last_error": self.last_error,
            "advisory_lock": {
                "enabled": advisory_locks_enabled,
                "skipped_count": self.advisory_lock_skipped_count,
                "last_key": self.advisory_lock_last_key,
                "last_acquired": self.advisory_lock_last_acquired,
            },
        }


class BackgroundMaintenanceService:
    """Run periodic frontier maintenance from inside the FastAPI process."""

    def __init__(
        self,
        *,
        frontier_runner: Any,
        session_factory: Callable[[], Any],
        topic_learning_service: Any | None = None,
        generated_site_crawler_service: Any | None = None,
        generated_script_run_service: Any | None = None,
        search_index_coverage_repair_fn: Callable[..., dict[str, Any]] = enqueue_missing_capture_search_index_work_items,
        search_index_work_item_reclaim_fn: Callable[..., dict[str, Any]] = reclaim_expired_search_index_work_items,
        search_index_worker_lease_expire_stale_fn: Callable[
            ..., dict[str, Any]
        ] = expire_stale_search_index_worker_leases,
        search_index_worker_fleet_recommendation_record_fn: Callable[
            ..., dict[str, Any]
        ] = record_search_index_work_item_worker_fleet_recommendation,
        search_index_worker_fleet_target_record_fn: Callable[
            ..., dict[str, Any]
        ] = record_search_index_worker_fleet_target,
        search_index_worker_fleet_target_reclaim_fn: Callable[
            ..., dict[str, Any]
        ] = reclaim_expired_search_index_worker_fleet_targets,
        config: BackgroundMaintenanceConfig | None = None,
    ) -> None:
        self._frontier_runner = frontier_runner
        self._topic_learning_service = topic_learning_service
        self._generated_site_crawler_service = generated_site_crawler_service
        self._generated_script_run_service = generated_script_run_service
        self._search_index_coverage_repair_fn = search_index_coverage_repair_fn
        self._search_index_work_item_reclaim_fn = search_index_work_item_reclaim_fn
        self._search_index_worker_lease_expire_stale_fn = search_index_worker_lease_expire_stale_fn
        self._search_index_worker_fleet_recommendation_record_fn = (
            search_index_worker_fleet_recommendation_record_fn
        )
        self._search_index_worker_fleet_target_record_fn = search_index_worker_fleet_target_record_fn
        self._search_index_worker_fleet_target_reclaim_fn = search_index_worker_fleet_target_reclaim_fn
        self._session_factory = session_factory
        self._config = config or BackgroundMaintenanceConfig()
        self._stop_event: asyncio.Event | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._lease_reclaim_status = _TaskStatus(name="lease_reclaim")
        self._ready_queue_sync_status = _TaskStatus(name="ready_queue_sync")
        self._branch_yield_recompute_status = _TaskStatus(name="branch_yield_recompute")
        self._frontier_worker_tick_status = _TaskStatus(name="frontier_worker_tick")
        self._generated_site_crawler_schedule_enqueue_status = _TaskStatus(
            name="generated_site_crawler_schedule_enqueue"
        )
        self._generated_site_crawler_schedule_cursor_advance_status = _TaskStatus(
            name="generated_site_crawler_schedule_cursor_advance"
        )
        self._generated_crawler_automation_stale_reclaim_status = _TaskStatus(
            name="generated_crawler_automation_stale_reclaim"
        )
        self._generated_payload_worker_lease_expire_stale_status = _TaskStatus(
            name="generated_payload_worker_lease_expire_stale"
        )
        self._generated_payload_work_item_reclaim_status = _TaskStatus(
            name="generated_payload_work_item_reclaim"
        )
        self._generated_payload_quality_notification_reclaim_status = _TaskStatus(
            name="generated_payload_quality_notification_reclaim"
        )
        self._search_index_coverage_repair_status = _TaskStatus(name="search_index_coverage_repair")
        self._search_index_work_item_reclaim_status = _TaskStatus(name="search_index_work_item_reclaim")
        self._search_index_worker_lease_expire_stale_status = _TaskStatus(
            name="search_index_worker_lease_expire_stale"
        )
        self._search_index_worker_fleet_recommendation_record_status = _TaskStatus(
            name="search_index_worker_fleet_recommendation_record"
        )
        self._search_index_worker_fleet_target_record_status = _TaskStatus(
            name="search_index_worker_fleet_target_record"
        )
        self._search_index_worker_fleet_target_reclaim_status = _TaskStatus(
            name="search_index_worker_fleet_target_reclaim"
        )
        self._frontier_attempt_cold_export_manifest_status = _TaskStatus(
            name="frontier_attempt_cold_export_manifest"
        )
        self._frontier_attempt_cold_export_artifact_status = _TaskStatus(
            name="frontier_attempt_cold_export_artifact"
        )

    @property
    def config(self) -> BackgroundMaintenanceConfig:
        return self._config

    def status_snapshot(self) -> dict[str, Any]:
        frontier_worker_tick_enabled = self._config.enabled and bool(self._config.frontier_worker_tick_assignments)
        branch_yield_recompute_enabled = self._config.enabled and self._topic_learning_service is not None
        generated_site_crawler_schedule_enqueue_enabled = (
            self._config.enabled and self._generated_site_crawler_service is not None
        )
        generated_site_crawler_schedule_cursor_advance_enabled = (
            self._config.enabled and self._generated_site_crawler_service is not None
        )
        generated_crawler_automation_stale_reclaim_enabled = (
            self._config.enabled and self._generated_script_run_service is not None
        )
        generated_payload_worker_lease_expire_stale_enabled = (
            self._config.enabled and self._generated_site_crawler_service is not None
        )
        generated_payload_work_item_reclaim_enabled = (
            self._config.enabled and self._generated_site_crawler_service is not None
        )
        generated_payload_quality_notification_reclaim_enabled = (
            self._config.enabled and self._generated_site_crawler_service is not None
        )
        frontier_worker_tick = self._frontier_worker_tick_status.snapshot(
            enabled=frontier_worker_tick_enabled,
            advisory_locks_enabled=self._config.advisory_locks_enabled,
        )
        frontier_worker_tick["assignment_count"] = len(self._config.frontier_worker_tick_assignments)
        return {
            "enabled": self._config.enabled,
            "lease_reclaim": self._lease_reclaim_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "ready_queue_sync": self._ready_queue_sync_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "branch_yield_recompute": self._branch_yield_recompute_status.snapshot(
                enabled=branch_yield_recompute_enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "generated_site_crawler_schedule_enqueue": (
                self._generated_site_crawler_schedule_enqueue_status.snapshot(
                    enabled=generated_site_crawler_schedule_enqueue_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "generated_site_crawler_schedule_cursor_advance": (
                self._generated_site_crawler_schedule_cursor_advance_status.snapshot(
                    enabled=generated_site_crawler_schedule_cursor_advance_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "generated_crawler_automation_stale_reclaim": (
                self._generated_crawler_automation_stale_reclaim_status.snapshot(
                    enabled=generated_crawler_automation_stale_reclaim_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "generated_payload_worker_lease_expire_stale": (
                self._generated_payload_worker_lease_expire_stale_status.snapshot(
                    enabled=generated_payload_worker_lease_expire_stale_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "generated_payload_work_item_reclaim": (
                self._generated_payload_work_item_reclaim_status.snapshot(
                    enabled=generated_payload_work_item_reclaim_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "generated_payload_quality_notification_reclaim": (
                self._generated_payload_quality_notification_reclaim_status.snapshot(
                    enabled=generated_payload_quality_notification_reclaim_enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "search_index_coverage_repair": self._search_index_coverage_repair_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "search_index_work_item_reclaim": self._search_index_work_item_reclaim_status.snapshot(
                enabled=self._config.enabled,
                advisory_locks_enabled=self._config.advisory_locks_enabled,
            ),
            "search_index_worker_lease_expire_stale": (
                self._search_index_worker_lease_expire_stale_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "search_index_worker_fleet_recommendation_record": (
                self._search_index_worker_fleet_recommendation_record_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "search_index_worker_fleet_target_record": (
                self._search_index_worker_fleet_target_record_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "search_index_worker_fleet_target_reclaim": (
                self._search_index_worker_fleet_target_reclaim_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "frontier_attempt_cold_export_manifest": (
                self._frontier_attempt_cold_export_manifest_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "frontier_attempt_cold_export_artifact": (
                self._frontier_attempt_cold_export_artifact_status.snapshot(
                    enabled=self._config.enabled,
                    advisory_locks_enabled=self._config.advisory_locks_enabled,
                )
            ),
            "frontier_worker_tick": frontier_worker_tick,
        }

    def tick_lease_reclaim(self) -> None:
        """Run one synchronous tick of stale-lease reclaim."""

        try:
            self._run_with_optional_advisory_lock(
                status=self._lease_reclaim_status,
                lock_key="background-maintenance:lease-reclaim",
                work=lambda session: (
                    self._frontier_runner.expire_stale_leases(
                        session,
                        limit=self._config.lease_reclaim_batch_size,
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._lease_reclaim_status.error_count += 1
            self._lease_reclaim_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background lease reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._lease_reclaim_status.last_error = None
        finally:
            self._lease_reclaim_status.tick_count += 1

    def tick_ready_queue_sync(self) -> None:
        """Run one synchronous tick of frontier ready-queue projection sync."""

        def sync_ready_queue(session: Any) -> None:
            self._frontier_runner.sync_frontier_ready_queue(
                session,
                limit=self._config.ready_queue_sync_batch_size,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._ready_queue_sync_status,
                lock_key="background-maintenance:ready-queue-sync",
                work=sync_ready_queue,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._ready_queue_sync_status.error_count += 1
            self._ready_queue_sync_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background ready queue sync tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._ready_queue_sync_status.last_error = None
        finally:
            self._ready_queue_sync_status.tick_count += 1

    def tick_branch_yield_recompute(self) -> None:
        """Run one synchronous tick of topic branch-yield aggregate recompute."""

        if self._topic_learning_service is None:
            self._branch_yield_recompute_status.last_error = None
            self._branch_yield_recompute_status.tick_count += 1
            return

        try:
            self._run_with_optional_advisory_lock(
                status=self._branch_yield_recompute_status,
                lock_key="background-maintenance:branch-yield-recompute",
                work=lambda session: self._topic_learning_service.recompute_branch_yield_metrics(session),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._branch_yield_recompute_status.error_count += 1
            self._branch_yield_recompute_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background branch yield recompute tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._branch_yield_recompute_status.last_error = None
        finally:
            self._branch_yield_recompute_status.tick_count += 1

    def tick_generated_site_crawler_schedule_enqueue(self) -> None:
        """Run one synchronous tick of generated site crawler due-schedule enqueue."""

        if self._generated_site_crawler_service is None:
            self._generated_site_crawler_schedule_enqueue_status.last_error = None
            self._generated_site_crawler_schedule_enqueue_status.tick_count += 1
            return

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_site_crawler_schedule_enqueue_status,
                lock_key="background-maintenance:generated-site-crawler-schedule-enqueue",
                work=lambda session: (
                    self._generated_site_crawler_service.record_due_schedule_requests(
                        session,
                        limit=self._config.generated_site_crawler_schedule_enqueue_batch_size,
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_site_crawler_schedule_enqueue_status.error_count += 1
            self._generated_site_crawler_schedule_enqueue_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background generated site crawler schedule enqueue tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_site_crawler_schedule_enqueue_status.last_error = None
        finally:
            self._generated_site_crawler_schedule_enqueue_status.tick_count += 1

    def tick_generated_site_crawler_schedule_cursor_advance(self) -> None:
        """Run one synchronous tick of generated site crawler terminal cursor advancement."""

        if self._generated_site_crawler_service is None:
            self._generated_site_crawler_schedule_cursor_advance_status.last_error = None
            self._generated_site_crawler_schedule_cursor_advance_status.tick_count += 1
            return

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_site_crawler_schedule_cursor_advance_status,
                lock_key="background-maintenance:generated-site-crawler-schedule-cursor-advance",
                work=lambda session: (
                    self._generated_site_crawler_service.advance_terminal_schedule_cursors(
                        session,
                        limit=self._config.generated_site_crawler_schedule_cursor_advance_batch_size,
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_site_crawler_schedule_cursor_advance_status.error_count += 1
            self._generated_site_crawler_schedule_cursor_advance_status.last_error = (
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "background generated site crawler schedule cursor advance tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_site_crawler_schedule_cursor_advance_status.last_error = None
        finally:
            self._generated_site_crawler_schedule_cursor_advance_status.tick_count += 1

    def tick_generated_crawler_automation_stale_reclaim(self) -> None:
        """Run one synchronous tick of generated crawler automation stale-claim reclaim."""

        if self._generated_script_run_service is None:
            self._generated_crawler_automation_stale_reclaim_status.last_error = None
            self._generated_crawler_automation_stale_reclaim_status.tick_count += 1
            return

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_crawler_automation_stale_reclaim_status,
                lock_key="background-maintenance:generated-crawler-automation-stale-reclaim",
                work=lambda session: (
                    self._generated_script_run_service.reclaim_stale_generated_crawler_automation_requests(
                        session,
                        limit=self._config.generated_crawler_automation_stale_reclaim_batch_size,
                        max_stalled_count=(
                            self._config.generated_crawler_automation_stale_reclaim_max_stalled_count
                        ),
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_crawler_automation_stale_reclaim_status.error_count += 1
            self._generated_crawler_automation_stale_reclaim_status.last_error = (
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "background generated crawler automation stale reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_crawler_automation_stale_reclaim_status.last_error = None
        finally:
            self._generated_crawler_automation_stale_reclaim_status.tick_count += 1

    def tick_generated_payload_worker_lease_expire_stale(self) -> None:
        """Run one synchronous tick of stale generated payload worker lease expiry."""

        if self._generated_site_crawler_service is None:
            self._generated_payload_worker_lease_expire_stale_status.last_error = None
            self._generated_payload_worker_lease_expire_stale_status.tick_count += 1
            return

        def expire_stale_payload_worker_leases(session: Any) -> None:
            self._generated_site_crawler_service.expire_stale_payload_extraction_worker_leases(
                session,
                limit=self._config.generated_payload_worker_lease_expire_stale_batch_size,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_payload_worker_lease_expire_stale_status,
                lock_key="background-maintenance:generated-payload-worker-lease-expire-stale",
                work=expire_stale_payload_worker_leases,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_payload_worker_lease_expire_stale_status.error_count += 1
            self._generated_payload_worker_lease_expire_stale_status.last_error = (
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "background generated payload worker lease expire-stale tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_payload_worker_lease_expire_stale_status.last_error = None
        finally:
            self._generated_payload_worker_lease_expire_stale_status.tick_count += 1

    def tick_generated_payload_work_item_reclaim(self) -> None:
        """Run one synchronous tick of expired generated payload work item reclaim."""

        if self._generated_site_crawler_service is None:
            self._generated_payload_work_item_reclaim_status.last_error = None
            self._generated_payload_work_item_reclaim_status.tick_count += 1
            return

        def reclaim_payload_work_items(session: Any) -> None:
            self._generated_site_crawler_service.reclaim_expired_payload_extraction_work_items(
                session,
                limit=self._config.generated_payload_work_item_reclaim_batch_size,
                retry_delay_seconds=self._config.generated_payload_work_item_reclaim_retry_delay_seconds,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_payload_work_item_reclaim_status,
                lock_key="background-maintenance:generated-payload-work-item-reclaim",
                work=reclaim_payload_work_items,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_payload_work_item_reclaim_status.error_count += 1
            self._generated_payload_work_item_reclaim_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background generated payload work item reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_payload_work_item_reclaim_status.last_error = None
        finally:
            self._generated_payload_work_item_reclaim_status.tick_count += 1

    def tick_generated_payload_quality_notification_reclaim(self) -> None:
        """Run one synchronous tick of expired payload quality notification claim reclaim."""

        if self._generated_site_crawler_service is None:
            self._generated_payload_quality_notification_reclaim_status.last_error = None
            self._generated_payload_quality_notification_reclaim_status.tick_count += 1
            return

        def reclaim_payload_quality_notifications(session: Any) -> None:
            self._generated_site_crawler_service.reclaim_expired_payload_quality_alert_notification_claims(
                session,
                limit=self._config.generated_payload_quality_notification_reclaim_batch_size,
                retry_delay_seconds=(
                    self._config.generated_payload_quality_notification_reclaim_retry_delay_seconds
                ),
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._generated_payload_quality_notification_reclaim_status,
                lock_key="background-maintenance:generated-payload-quality-notification-reclaim",
                work=reclaim_payload_quality_notifications,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._generated_payload_quality_notification_reclaim_status.error_count += 1
            self._generated_payload_quality_notification_reclaim_status.last_error = (
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "background generated payload quality notification reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._generated_payload_quality_notification_reclaim_status.last_error = None
        finally:
            self._generated_payload_quality_notification_reclaim_status.tick_count += 1

    def tick_search_index_coverage_repair(self) -> None:
        """Run one synchronous tick of search index coverage repair enqueue."""

        def repair_search_index_coverage(session: Any) -> None:
            self._search_index_coverage_repair_fn(
                session,
                limit=self._config.search_index_coverage_repair_batch_size,
                source="background_maintenance_coverage_repair",
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_coverage_repair_status,
                lock_key="background-maintenance:search-index-coverage-repair",
                work=repair_search_index_coverage,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_coverage_repair_status.error_count += 1
            self._search_index_coverage_repair_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background search index coverage repair tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_coverage_repair_status.last_error = None
        finally:
            self._search_index_coverage_repair_status.tick_count += 1

    def tick_search_index_work_item_reclaim(self) -> None:
        """Run one synchronous tick of expired search index work item reclaim."""

        def reclaim_search_index_work_items(session: Any) -> None:
            self._search_index_work_item_reclaim_fn(
                session,
                limit=self._config.search_index_work_item_reclaim_batch_size,
                retry_delay_seconds=self._config.search_index_work_item_reclaim_retry_delay_seconds,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_work_item_reclaim_status,
                lock_key="background-maintenance:search-index-work-item-reclaim",
                work=reclaim_search_index_work_items,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_work_item_reclaim_status.error_count += 1
            self._search_index_work_item_reclaim_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background search index work item reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_work_item_reclaim_status.last_error = None
        finally:
            self._search_index_work_item_reclaim_status.tick_count += 1

    def tick_search_index_worker_lease_expire_stale(self) -> None:
        """Run one synchronous tick of stale search index worker lease expiry."""

        def expire_stale_worker_leases(session: Any) -> None:
            self._search_index_worker_lease_expire_stale_fn(
                session,
                limit=self._config.search_index_worker_lease_expire_stale_batch_size,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_worker_lease_expire_stale_status,
                lock_key="background-maintenance:search-index-worker-lease-expire-stale",
                work=expire_stale_worker_leases,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_worker_lease_expire_stale_status.error_count += 1
            self._search_index_worker_lease_expire_stale_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background search index worker lease expire-stale tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_worker_lease_expire_stale_status.last_error = None
        finally:
            self._search_index_worker_lease_expire_stale_status.tick_count += 1

    def tick_search_index_worker_fleet_recommendation_record(self) -> None:
        """Run one synchronous tick of search index worker fleet recommendation recording."""

        def record_worker_fleet_recommendation(session: Any) -> None:
            self._search_index_worker_fleet_recommendation_record_fn(
                session,
                worker_group=self._config.search_index_worker_fleet_recommendation_worker_group,
                limit=self._config.search_index_worker_fleet_recommendation_limit,
                expiring_soon_seconds=(
                    self._config.search_index_worker_fleet_recommendation_expiring_soon_seconds
                ),
                heartbeat_stale_after_seconds=(
                    self._config.search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds
                ),
                target_ready_backlog_per_worker=(
                    self._config.search_index_worker_fleet_recommendation_target_ready_backlog_per_worker
                ),
                max_recommended_worker_count=(
                    self._config.search_index_worker_fleet_recommendation_max_recommended_worker_count
                ),
                force_record=self._config.search_index_worker_fleet_recommendation_force_record,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_worker_fleet_recommendation_record_status,
                lock_key="background-maintenance:search-index-worker-fleet-recommendation-record",
                work=record_worker_fleet_recommendation,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_worker_fleet_recommendation_record_status.error_count += 1
            self._search_index_worker_fleet_recommendation_record_status.last_error = (
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "background search index worker fleet recommendation record tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_worker_fleet_recommendation_record_status.last_error = None
        finally:
            self._search_index_worker_fleet_recommendation_record_status.tick_count += 1

    def tick_search_index_worker_fleet_target_record(self) -> None:
        """Run one synchronous tick of search index worker fleet target recording."""

        def record_worker_fleet_target(session: Any) -> None:
            self._search_index_worker_fleet_target_record_fn(
                session,
                worker_group=self._config.search_index_worker_fleet_target_worker_group,
                recommendation_limit=self._config.search_index_worker_fleet_target_recommendation_limit,
                min_worker_count=self._config.search_index_worker_fleet_target_min_worker_count,
                max_worker_count=self._config.search_index_worker_fleet_target_max_worker_count,
                force_record=self._config.search_index_worker_fleet_target_force_record,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_worker_fleet_target_record_status,
                lock_key="background-maintenance:search-index-worker-fleet-target-record",
                work=record_worker_fleet_target,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_worker_fleet_target_record_status.error_count += 1
            self._search_index_worker_fleet_target_record_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background search index worker fleet target record tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_worker_fleet_target_record_status.last_error = None
        finally:
            self._search_index_worker_fleet_target_record_status.tick_count += 1

    def tick_search_index_worker_fleet_target_reclaim(self) -> None:
        """Run one synchronous tick of expired search index worker fleet target claim reclaim."""

        def reclaim_worker_fleet_targets(session: Any) -> None:
            self._search_index_worker_fleet_target_reclaim_fn(
                session,
                limit=self._config.search_index_worker_fleet_target_reclaim_batch_size,
                worker_group=self._config.search_index_worker_fleet_target_reclaim_worker_group,
            )
            commit = getattr(session, "commit", None)
            if callable(commit):
                commit()

        try:
            self._run_with_optional_advisory_lock(
                status=self._search_index_worker_fleet_target_reclaim_status,
                lock_key="background-maintenance:search-index-worker-fleet-target-reclaim",
                work=reclaim_worker_fleet_targets,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._search_index_worker_fleet_target_reclaim_status.error_count += 1
            self._search_index_worker_fleet_target_reclaim_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background search index worker fleet target reclaim tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._search_index_worker_fleet_target_reclaim_status.last_error = None
        finally:
            self._search_index_worker_fleet_target_reclaim_status.tick_count += 1

    def tick_frontier_attempt_cold_export_manifest(self) -> None:
        """Run one synchronous tick of terminal frontier attempt cold-export manifest recording."""

        def record_manifest(session: Any) -> None:
            cutoff_before = datetime.now(UTC) - timedelta(
                seconds=self._config.frontier_attempt_cold_export_manifest_cutoff_age_seconds
            )
            self._frontier_runner.record_frontier_attempt_cold_export_manifest(
                session,
                cutoff_before=cutoff_before,
                limit=self._config.frontier_attempt_cold_export_manifest_batch_size,
                partition_key=None,
            )

        try:
            self._run_with_optional_advisory_lock(
                status=self._frontier_attempt_cold_export_manifest_status,
                lock_key="background-maintenance:frontier-attempt-cold-export-manifest",
                work=record_manifest,
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._frontier_attempt_cold_export_manifest_status.error_count += 1
            self._frontier_attempt_cold_export_manifest_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background frontier attempt cold-export manifest tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._frontier_attempt_cold_export_manifest_status.last_error = None
        finally:
            self._frontier_attempt_cold_export_manifest_status.tick_count += 1

    def tick_frontier_attempt_cold_export_artifact(self) -> None:
        """Run one synchronous tick of pending frontier attempt cold-export artifact writing."""

        try:
            self._run_with_optional_advisory_lock(
                status=self._frontier_attempt_cold_export_artifact_status,
                lock_key="background-maintenance:frontier-attempt-cold-export-artifact",
                work=lambda session: (
                    self._frontier_runner.export_pending_frontier_attempt_cold_export_artifacts(
                        session,
                        limit=self._config.frontier_attempt_cold_export_artifact_batch_size,
                    )
                ),
            )
        except Exception as exc:  # pragma: no cover - logged for ops visibility
            self._frontier_attempt_cold_export_artifact_status.error_count += 1
            self._frontier_attempt_cold_export_artifact_status.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "background frontier attempt cold-export artifact tick failed: %s: %s",
                type(exc).__name__,
                exc,
            )
        else:
            self._frontier_attempt_cold_export_artifact_status.last_error = None
        finally:
            self._frontier_attempt_cold_export_artifact_status.tick_count += 1

    def tick_frontier_worker(self) -> None:
        """Run one synchronous tick across configured frontier worker assignments."""

        assignments = self._config.frontier_worker_tick_assignments
        if not assignments:
            self._frontier_worker_tick_status.last_error = None
            self._frontier_worker_tick_status.tick_count += 1
            return
        last_error: str | None = None
        try:
            for assignment in assignments:
                try:
                    lock_key = self._frontier_worker_tick_lock_key(assignment)
                    self._run_with_optional_advisory_lock(
                        status=self._frontier_worker_tick_status,
                        lock_key=lock_key,
                        work=lambda session, assignment=assignment: (
                            self._frontier_runner.frontier_worker_tick(
                                session,
                                worker_id=assignment.worker_id,
                                shard_id=assignment.shard_id,
                                worker_lease_generation=assignment.worker_lease_generation,
                                crawl_job_id=assignment.crawl_job_id,
                            )
                        ),
                    )
                except Exception as exc:  # pragma: no cover - logged for ops visibility
                    self._frontier_worker_tick_status.error_count += 1
                    last_error = f"{type(exc).__name__}: {exc}"
                    logger.warning(
                        "background frontier worker tick failed: %s: %s",
                        type(exc).__name__,
                        exc,
                    )
        finally:
            if last_error is None:
                self._frontier_worker_tick_status.last_error = None
            else:
                self._frontier_worker_tick_status.last_error = last_error
            self._frontier_worker_tick_status.tick_count += 1

    def _frontier_worker_tick_lock_key(self, assignment: BackgroundWorkerTickAssignment) -> str:
        crawl_job_id = assignment.crawl_job_id if assignment.crawl_job_id is not None else ""
        return (
            "background-maintenance:frontier-worker:"
            f"{assignment.worker_id}:{assignment.shard_id}:{assignment.worker_lease_generation}:{crawl_job_id}"
        )

    def _run_with_optional_advisory_lock(
        self,
        *,
        status: _TaskStatus,
        lock_key: str,
        work: Callable[[Any], None],
    ) -> None:
        status.advisory_lock_last_key = lock_key
        if not self._config.advisory_locks_enabled:
            status.advisory_lock_last_acquired = None
            work_session: Any | None = None
            try:
                work_session = self._session_factory()
                work(work_session)
            except Exception:
                self._rollback_session(work_session)
                raise
            finally:
                self._close_session(work_session)
            return

        lock_session: Any | None = None
        work_session: Any | None = None
        try:
            lock_session = self._session_factory()
            acquired = self._acquire_advisory_lock(lock_session, status, lock_key)
            if not acquired:
                return
            try:
                work_session = self._session_factory()
                work(work_session)
            except Exception:
                self._rollback_session(work_session)
                raise
            finally:
                self._close_session(work_session)
        finally:
            self._rollback_session(lock_session)
            self._close_session(lock_session)

    def _acquire_advisory_lock(self, session: Any, status: _TaskStatus, key: str) -> bool:
        status.advisory_lock_last_key = key
        lock_id = self._advisory_lock_id(key)
        acquired = bool(
            session.execute(
                text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                {"lock_id": lock_id},
            ).scalar_one()
        )
        status.advisory_lock_last_acquired = acquired
        if not acquired:
            status.advisory_lock_skipped_count += 1
        return acquired

    @staticmethod
    def _advisory_lock_id(key: str) -> int:
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], byteorder="big", signed=False) & ((1 << 63) - 1)

    @staticmethod
    def _rollback_session(session: Any | None) -> None:
        if session is None:
            return
        rollback = getattr(session, "rollback", None)
        if callable(rollback):
            with contextlib.suppress(Exception):
                rollback()

    @staticmethod
    def _close_session(session: Any | None) -> None:
        if session is None:
            return
        close = getattr(session, "close", None)
        if callable(close):
            with contextlib.suppress(Exception):
                close()

    async def start(self) -> None:
        if not self._config.enabled:
            logger.info("background maintenance disabled; skipping loop start")
            return
        if self._tasks:
            return
        self._stop_event = asyncio.Event()
        self._tasks.append(asyncio.create_task(self._lease_reclaim_loop()))
        self._tasks.append(asyncio.create_task(self._ready_queue_sync_loop()))
        if self._topic_learning_service is not None:
            self._tasks.append(asyncio.create_task(self._branch_yield_recompute_loop()))
        if self._generated_site_crawler_service is not None:
            self._tasks.append(asyncio.create_task(self._generated_site_crawler_schedule_enqueue_loop()))
            self._tasks.append(asyncio.create_task(self._generated_site_crawler_schedule_cursor_advance_loop()))
            self._tasks.append(asyncio.create_task(self._generated_payload_worker_lease_expire_stale_loop()))
            self._tasks.append(asyncio.create_task(self._generated_payload_work_item_reclaim_loop()))
            self._tasks.append(asyncio.create_task(self._generated_payload_quality_notification_reclaim_loop()))
        if self._generated_script_run_service is not None:
            self._tasks.append(asyncio.create_task(self._generated_crawler_automation_stale_reclaim_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_coverage_repair_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_work_item_reclaim_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_worker_lease_expire_stale_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_worker_fleet_recommendation_record_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_worker_fleet_target_record_loop()))
        self._tasks.append(asyncio.create_task(self._search_index_worker_fleet_target_reclaim_loop()))
        self._tasks.append(asyncio.create_task(self._frontier_attempt_cold_export_manifest_loop()))
        self._tasks.append(asyncio.create_task(self._frontier_attempt_cold_export_artifact_loop()))
        if self._config.frontier_worker_tick_assignments:
            self._tasks.append(asyncio.create_task(self._frontier_worker_tick_loop()))

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task
        self._stop_event = None

    async def _lease_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.lease_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_lease_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _ready_queue_sync_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.ready_queue_sync_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_ready_queue_sync)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _branch_yield_recompute_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.branch_yield_recompute_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_branch_yield_recompute)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _frontier_worker_tick_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.frontier_worker_tick_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_frontier_worker)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_site_crawler_schedule_enqueue_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_site_crawler_schedule_enqueue_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_site_crawler_schedule_enqueue)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_site_crawler_schedule_cursor_advance_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_site_crawler_schedule_cursor_advance_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_site_crawler_schedule_cursor_advance)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_crawler_automation_stale_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_crawler_automation_stale_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_crawler_automation_stale_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_payload_worker_lease_expire_stale_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_payload_worker_lease_expire_stale_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_payload_worker_lease_expire_stale)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_payload_work_item_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_payload_work_item_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_payload_work_item_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _generated_payload_quality_notification_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.generated_payload_quality_notification_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_generated_payload_quality_notification_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_coverage_repair_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_coverage_repair_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_coverage_repair)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_work_item_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_work_item_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_work_item_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_worker_lease_expire_stale_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_worker_lease_expire_stale_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_worker_lease_expire_stale)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_worker_fleet_recommendation_record_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_worker_fleet_recommendation_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_worker_fleet_recommendation_record)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_worker_fleet_target_record_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_worker_fleet_target_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_worker_fleet_target_record)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _search_index_worker_fleet_target_reclaim_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.search_index_worker_fleet_target_reclaim_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_search_index_worker_fleet_target_reclaim)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _frontier_attempt_cold_export_manifest_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.frontier_attempt_cold_export_manifest_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_frontier_attempt_cold_export_manifest)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break

    async def _frontier_attempt_cold_export_artifact_loop(self) -> None:
        assert self._stop_event is not None
        interval = self._config.frontier_attempt_cold_export_artifact_interval_seconds
        while not self._stop_event.is_set():
            await asyncio.to_thread(self.tick_frontier_attempt_cold_export_artifact)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:  # pragma: no cover - task cancellation
                break


@contextlib.asynccontextmanager
async def maintenance_lifespan(service: BackgroundMaintenanceService):
    """Async context manager that drives ``start``/``stop`` for FastAPI lifespan."""

    await service.start()
    try:
        yield
    finally:
        await service.stop()


def build_default_background_maintenance_service() -> BackgroundMaintenanceService:
    """Build a service wired to the project's default frontier runner and DB.

    Heavy runtime imports stay inside this factory so tests can inject a
    lightweight service into ``create_app()`` without loading the full frontier
    and SQLAlchemy stack. The module-level ``api.app`` still calls this factory
    when ``webarchiver.api.app`` itself is imported.
    """

    from webarchiver.application.frontier import FrontierRunner
    from webarchiver.api.runtime import (
        generated_script_run_service,
        generated_site_crawler_service,
        topic_learning_service,
    )
    from webarchiver.db.session import SessionLocal

    return BackgroundMaintenanceService(
        frontier_runner=FrontierRunner(),
        topic_learning_service=topic_learning_service,
        generated_site_crawler_service=generated_site_crawler_service,
        generated_script_run_service=generated_script_run_service,
        session_factory=SessionLocal,
        config=BackgroundMaintenanceConfig(
            enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED"),
            lease_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_LEASE_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_LEASE_RECLAIM_INTERVAL_SECONDS,
            ),
            lease_reclaim_batch_size=_env_int(
                "WEBARCHIVER_LEASE_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_LEASE_RECLAIM_BATCH_SIZE,
            ),
            ready_queue_sync_interval_seconds=_env_float(
                "WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS",
                default=_DEFAULT_READY_QUEUE_SYNC_INTERVAL_SECONDS,
            ),
            ready_queue_sync_batch_size=_env_int(
                "WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE",
                default=_DEFAULT_READY_QUEUE_SYNC_BATCH_SIZE,
            ),
            branch_yield_recompute_interval_seconds=_env_float(
                "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS",
                default=_DEFAULT_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS,
            ),
            frontier_worker_tick_interval_seconds=_env_float(
                "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS",
                default=_DEFAULT_FRONTIER_WORKER_TICK_INTERVAL_SECONDS,
            ),
            frontier_worker_tick_assignments=_env_worker_tick_assignments(
                "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS",
            ),
            generated_site_crawler_schedule_enqueue_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS,
            ),
            generated_site_crawler_schedule_enqueue_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE,
            ),
            generated_site_crawler_schedule_cursor_advance_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS,
            ),
            generated_site_crawler_schedule_cursor_advance_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE",
                default=_DEFAULT_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE,
            ),
            generated_crawler_automation_stale_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS,
            ),
            generated_crawler_automation_stale_reclaim_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE,
            ),
            generated_crawler_automation_stale_reclaim_max_stalled_count=_env_int(
                "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT",
                default=_DEFAULT_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT,
            ),
            generated_payload_worker_lease_expire_stale_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS,
            ),
            generated_payload_worker_lease_expire_stale_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE",
                default=_DEFAULT_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE,
            ),
            generated_payload_work_item_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS,
            ),
            generated_payload_work_item_reclaim_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE,
            ),
            generated_payload_work_item_reclaim_retry_delay_seconds=_env_int(
                "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS",
                default=_DEFAULT_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS,
            ),
            generated_payload_quality_notification_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS,
            ),
            generated_payload_quality_notification_reclaim_batch_size=_env_int(
                "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE,
            ),
            generated_payload_quality_notification_reclaim_retry_delay_seconds=_env_int(
                "WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS",
                default=_DEFAULT_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS,
            ),
            search_index_coverage_repair_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS,
            ),
            search_index_coverage_repair_batch_size=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE",
                default=_DEFAULT_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE,
            ),
            search_index_work_item_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS,
            ),
            search_index_work_item_reclaim_batch_size=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE,
            ),
            search_index_work_item_reclaim_retry_delay_seconds=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS,
            ),
            search_index_worker_lease_expire_stale_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS,
            ),
            search_index_worker_lease_expire_stale_batch_size=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE",
                default=_DEFAULT_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE,
            ),
            search_index_worker_fleet_recommendation_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS,
            ),
            search_index_worker_fleet_recommendation_limit=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT,
            ),
            search_index_worker_fleet_recommendation_expiring_soon_seconds=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS,
            ),
            search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS,
            ),
            search_index_worker_fleet_recommendation_target_ready_backlog_per_worker=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER,
            ),
            search_index_worker_fleet_recommendation_max_recommended_worker_count=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT,
            ),
            search_index_worker_fleet_recommendation_worker_group=(
                os.getenv(
                    "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP",
                    _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP,
                ).strip()
                or _DEFAULT_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP
            ),
            search_index_worker_fleet_recommendation_force_record=_env_bool(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD"
            ),
            search_index_worker_fleet_target_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS,
            ),
            search_index_worker_fleet_target_recommendation_limit=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT,
            ),
            search_index_worker_fleet_target_min_worker_count=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT,
            ),
            search_index_worker_fleet_target_max_worker_count=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT,
            ),
            search_index_worker_fleet_target_worker_group=(
                os.getenv(
                    "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP",
                    _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP,
                ).strip()
                or _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP
            ),
            search_index_worker_fleet_target_force_record=_env_bool(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD"
            ),
            search_index_worker_fleet_target_reclaim_interval_seconds=_env_float(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS,
            ),
            search_index_worker_fleet_target_reclaim_batch_size=_env_int(
                "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE",
                default=_DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE,
            ),
            search_index_worker_fleet_target_reclaim_worker_group=(
                os.getenv(
                    "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP",
                    _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP,
                ).strip()
                or _DEFAULT_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP
            ),
            frontier_attempt_cold_export_manifest_interval_seconds=_env_float(
                "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS",
                default=_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS,
            ),
            frontier_attempt_cold_export_manifest_batch_size=_env_int(
                "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE",
                default=_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE,
            ),
            frontier_attempt_cold_export_manifest_cutoff_age_seconds=_env_int(
                "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS",
                default=_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS,
            ),
            frontier_attempt_cold_export_artifact_interval_seconds=_env_float(
                "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS",
                default=_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS,
            ),
            frontier_attempt_cold_export_artifact_batch_size=_env_int(
                "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE",
                default=_DEFAULT_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE,
            ),
            advisory_locks_enabled=_env_bool("WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED"),
        ),
    )


def _env_bool(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, *, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, *, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_worker_tick_assignments(name: str) -> tuple[BackgroundWorkerTickAssignment, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return ()
    assignments: list[BackgroundWorkerTickAssignment] = []
    for item in raw.split(","):
        text = item.strip()
        if not text:
            continue
        parts = [part.strip() for part in text.split(":")]
        if len(parts) not in {3, 4}:
            raise ValueError(
                f"{name} entries must use worker_id:shard_id:worker_lease_generation[:crawl_job_id]"
            )
        worker_id = parts[0]
        try:
            shard_id = int(parts[1])
            worker_lease_generation = int(parts[2])
            crawl_job_id = int(parts[3]) if len(parts) == 4 and parts[3] else None
        except ValueError as exc:
            raise ValueError(
                f"{name} entries must use integer shard_id, worker_lease_generation, and crawl_job_id"
            ) from exc
        assignments.append(
            BackgroundWorkerTickAssignment(
                worker_id=worker_id,
                shard_id=shard_id,
                worker_lease_generation=worker_lease_generation,
                crawl_job_id=crawl_job_id,
            )
        )
    return tuple(assignments)
