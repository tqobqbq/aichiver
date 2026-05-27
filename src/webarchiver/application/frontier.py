from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Any, Callable, ClassVar
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import or_ as db_or
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import UnmappedInstanceError

from webarchiver.codebooks import request_method_codes, scheme_codes
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    ApexDomain,
    BranchYieldMetric,
    CaptureSearchDocument,
    CrawlJob,
    FrontierAttemptColdExportManifest,
    FrontierAttempt,
    FrontierDecisionAudit,
    FrontierLease,
    FrontierLearningEvent,
    FrontierReadyQueue,
    FrontierReadyQueueLagNotification,
    FrontierResultCommit,
    FrontierStrategyVersion,
    FrontierWorkerLease,
    FrontierWorkerLeaseLivenessNotification,
    FullDomain,
    HostBudgetState,
    TopicPageLabelRecord,
    TopicScorerVersion,
    TopicFrontierState,
    Url,
)
from webarchiver.domain_stats import record_domain_failure, record_domain_success
from webarchiver.frontier_strategy import (
    DEFAULT_FRONTIER_STRATEGY,
    FrontierStrategyDescriptor,
    frontier_strategy_descriptor_from_json,
    frontier_strategy_descriptor,
    validate_frontier_strategy_descriptor_json,
)
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)
from webarchiver.scheduler.robots import evaluate_robots_policy
from webarchiver.domains import extract_domain_parts
from webarchiver.scheduler.url_identity import (
    canonical_frontier_hash,
    canonical_frontier_key,
    frontier_host_partition,
    frontier_ready_row_key,
    frontier_worker_assignment,
    frontier_worker_rebalance_plan as build_frontier_worker_rebalance_plan,
    mercator_host_locality_key,
)
from webarchiver.application.payload_digest_index import upsert_capture_payload_digest_index
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION

_DOMAIN_QUOTA_WINDOW = timedelta(minutes=5)
_DOMAIN_QUOTA_LIMIT = 2
_FRONTIER_LEASE_TTL = timedelta(minutes=10)
_FRONTIER_RETRY_DELAY = timedelta(hours=1)


def _parse_optional_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _strict_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)


def _frontier_attempt_cold_export_manifest_ledger_removed_payload(
    *,
    profile: str,
    limit_key: str,
    limit: int,
    now: datetime | None = None,
) -> dict[str, object]:
    record_now = now or datetime.now(UTC)
    if record_now.tzinfo is None:
        record_now = record_now.replace(tzinfo=UTC)
    return {
        "profile": profile,
        "source": "frontier_attempts",
        "ledger_table": None,
        "removed_table": "frontier_attempt_cold_export_manifests",
        "ledger_status": "skipped_removed_ledger",
        "removed_ledger_table_query": False,
        limit_key: limit,
        "selected_manifest_count": 0,
        "selection_truncated": False,
        "recorded_at": record_now.isoformat(),
        "manifest_profiles": [],
        "execution_policy": {
            "metadata_only": True,
            "removed_ledger_table_query": False,
            "payload_bytes_read": False,
            "raw_storage_keys_returned": False,
            "raw_urls_returned": False,
            "hot_row_write": False,
            "hot_row_delete": False,
        },
        "limitations": [
            "frontier_attempt_cold_export_manifest_ledger_removed",
            "no_persisted_manifest_ledger_rows",
            "not_parquet_writer",
            "not_iceberg_commit",
            "not_hot_row_delete",
            "raw_storage_keys_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def _removed_frontier_notification_queue_payload(
    *,
    profile: str,
    source: str,
    removed_table: str,
    limit: int | None = None,
    target_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    profile_now = now or datetime.now(UTC)
    if profile_now.tzinfo is None:
        profile_now = profile_now.replace(tzinfo=UTC)
    payload: dict[str, object] = {
        "profile": profile,
        "source": source,
        "queue_table": None,
        "removed_table": removed_table,
        "queue_status": "skipped_removed_queue",
        "removed_queue_table_query": False,
        "as_of": profile_now.isoformat(),
        "target_key_filter": target_key,
        "notification_count": 0,
        "notification_truncated": False,
        "status_counts": {"skipped_removed_queue": 1},
        "alert_status_counts": {},
        "notification_kind_counts": {},
        "error_kind_counts": {},
        "http_status_counts": {},
        "delivery_summary": {
            "pending_due_count": 0,
            "pending_delayed_count": 0,
            "retry_pending_count": 0,
            "sent_count": 0,
            "failed_count": 0,
            "oldest_due_age_seconds": None,
        },
        "notifications": [],
        "profile_policy": {
            "metadata_only_notification_queue_sample": True,
            "removed_queue_table_query": False,
            "reads_payload_body": False,
            "returns_webhook_url": False,
            "returns_notification_key": False,
            "returns_claim_token": False,
            "sends_notifications": False,
            "mutates_queue": False,
        },
        "limitations": [
            "frontier_notification_queue_table_removed",
            "no_persisted_notification_queue_rows",
            "notification_key_hash_only_returned",
            "raw_webhook_urls_not_returned",
            "claim_tokens_not_returned",
            "not_notification_delivery",
            "not_notification_claim_next",
            "not_notification_retry_worker",
            "not_secret_manager",
            "not_alertmanager_delivery",
        ],
    }
    if limit is not None:
        payload["limit"] = limit
    return payload


def _frontier_lease_token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _frontier_attempt_full_row_restore_error(row: dict[str, object]) -> str | None:
    required_int_columns = (
        "id",
        "crawl_job_id",
        "url_id",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
    )
    for column in required_int_columns:
        if _strict_int(row.get(column)) is None:
            return "invalid_full_row"
    for column in ("topic_frontier_state_id", "frontier_lease_id"):
        value = row.get(column)
        if value is not None and _strict_int(value) is None:
            return "invalid_full_row"
    for column in ("host_budget_snapshot_json", "result_json"):
        value = row.get(column)
        if value is not None and not isinstance(value, dict):
            return "invalid_full_row"
    return None


_FRONTIER_REVISIT_DELAY = timedelta(days=7)
_LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX = 0.25
_SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE = "airbyte-singer-inspired-saved-record-identity-v1"
_SAVED_RECORD_IDENTITY_DIGEST_LIMIT = 5
HOST_PACING_PROFILE = "scrapy-autothrottle-inspired-host-pacing-profile-v1"
FRONTIER_CARDINALITY_OBSERVATION_PROFILE = "datasketches-inspired-frontier-cardinality-observation-profile-v1"
FRONTIER_URL_SEEN_OBSERVATION_PROFILE = "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1"
FRONTIER_GENERATE_READINESS_PROFILE = "nutch-inspired-frontier-generate-readiness-profile-v1"
FRONTIER_CRAWL_TRAP_PRESSURE_PROFILE = "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1"
_FRONTIER_CRAWL_TRAP_PATH_CLASSES = frozenset({"calendar", "print", "query_trap", "search"})
_FRONTIER_CRAWL_TRAP_SUPPRESSION_HINTS = frozenset(
    {"calendar-trap", "print-trap", "query-trap", "search-results"}
)
_FRONTIER_CRAWL_TRAP_REASON_TAGS = frozenset(
    {"calendar-trap", "print", "print-trap", "query-search", "query-trap", "search"}
)
_FRONTIER_WORKER_LEASE_RUNBOOK_ACTIONS = {
    "expiring_soon_frontier_worker_leases": {
        "recommended_action": "renew_or_replace_expiring_frontier_worker_leases",
        "operator_steps": [
            "check_frontier_worker_daemon_process_count",
            "run_frontier_worker_lease_liveness_profile",
            "verify_worker_tick_or_renew_calls_are_happening_before_expiry",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "POST /api/frontier/worker-leases/{shard_id}/renew",
        ],
    },
    "expired_active_frontier_worker_leases": {
        "recommended_action": "reacquire_or_replace_expired_frontier_worker_leases",
        "operator_steps": [
            "run_frontier_worker_lease_liveness_profile",
            "check_worker_crash_or_supervisor_restart_events",
            "start_replacement_frontier_worker_for_affected_shards_after_review",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "POST /api/frontier/worker-leases/acquire",
        ],
    },
    "oldest_expired_active_lease_age_seconds": {
        "recommended_action": "prioritize_oldest_expired_frontier_worker_leases",
        "operator_steps": [
            "inspect_expired_active_shard_ids",
            "compare_worker_lease_duration_with_worker_tick_interval",
            "repair_or_restart_worker_supervisor_before_enabling_more_shards",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/worker-leases/liveness-profile",
            "GET /api/frontier/worker-leases/liveness-alert-profile",
        ],
    },
}
_FRONTIER_READY_QUEUE_LAG_RUNBOOK_ACTIONS = {
    "sampled_ready_queue_rows": {
        "recommended_action": "scale_or_unblock_frontier_ready_queue_consumers",
        "operator_steps": [
            "run_frontier_ready_queue_lag_profile",
            "run_frontier_ready_queue_claim_pressure_profile",
            "compare_frontier_worker_daemon_count_with_ready_queue_pressure",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/ready-queue/claim-pressure-profile",
        ],
    },
    "oldest_ready_queue_lag_seconds": {
        "recommended_action": "prioritize_oldest_ready_queue_backlog",
        "operator_steps": [
            "run_frontier_ready_queue_lag_profile_with_shard_filter",
            "review_shard_and_ready_bucket_profiles",
            "check_host_budget_or_worker_lease_pressure_before_scaling",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/worker-leases/liveness-profile",
        ],
    },
    "ready_queue_lag_sample_truncated": {
        "recommended_action": "narrow_or_increase_ready_queue_lag_sample_before_acting",
        "operator_steps": [
            "rerun_frontier_ready_queue_lag_profile_with_higher_limit",
            "rerun_frontier_ready_queue_lag_profile_per_shard",
            "avoid_treating_bounded_sample_as_exact_queue_depth",
        ],
        "related_cli": [
            "frontier-worker-daemon",
        ],
        "related_api": [
            "GET /api/frontier/ready-queue/lag-profile",
            "GET /api/frontier/ready-queue/lag-alert-profile",
        ],
    },
}


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _ready_lag_seconds(now: datetime, ready_at: datetime | None) -> int | None:
    if ready_at is None:
        return None
    return max(0, int((_aware_datetime(now) - _aware_datetime(ready_at)).total_seconds()))


def _runtime_error_kind(value: object) -> str:
    if not isinstance(value, str):
        return "runtime_error"
    text = value.strip()
    if not text:
        return "runtime_error"
    if len(text) > 80:
        return "runtime_error"
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return "runtime_error"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "runtime_error"
    return text


def _severity_for_thresholds(value: int, *, warning_threshold: int, critical_threshold: int) -> str:
    if value >= critical_threshold:
        return "critical"
    if value >= warning_threshold:
        return "warning"
    return "ok"


def _validate_alert_threshold(value: int, *, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be >= 0")


def _required_low_cardinality_text(value: object, *, field_name: str, max_length: int = 96) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} is required")
    text = value.strip()
    if not text:
        raise ValueError(f"{field_name} is required")
    if len(text) > max_length:
        raise ValueError(f"{field_name} must be at most {max_length} characters")
    lowered = text.lower()
    if any(marker in lowered for marker in ("://", "\n", "\r", "\t", " ")):
        raise ValueError(f"{field_name} must be a low-cardinality token")
    if not all(character.isalnum() or character in {"_", "-", "."} for character in text):
        raise ValueError(f"{field_name} must be a low-cardinality token")
    return text


def _compact_low_cardinality_value(value: object, *, fallback: str = "unknown", max_length: int = 120) -> str:
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not text or len(text) > max_length:
        return fallback
    lowered = text.lower()
    if any(marker in lowered for marker in ("://", "\n", "\r", "\t", " ")):
        return fallback
    if not all(character.isalnum() or character in {"_", "-", "."} for character in text):
        return fallback
    return text


def _frontier_worker_lease_liveness_notification_public_payload(payload: object) -> object:
    sensitive_key_parts = (
        "claim_token",
        "secret",
        "password",
        "credential",
        "authorization",
        "webhook_url",
        "worker_id",
        "worker_identity",
        "raw_worker",
        "raw_url",
    )
    sensitive_exact_keys = {"url", "host", "endpoint"}

    def sanitize(value: object) -> object:
        if isinstance(value, dict):
            sanitized: dict[str, object] = {}
            for key, nested_value in value.items():
                if not isinstance(key, str):
                    continue
                lowered_key = key.lower()
                if lowered_key in sensitive_exact_keys or lowered_key.endswith("_url"):
                    continue
                if any(part in lowered_key for part in sensitive_key_parts):
                    continue
                sanitized_value = sanitize(nested_value)
                if sanitized_value is not None:
                    sanitized[key] = sanitized_value
            return sanitized
        if isinstance(value, list):
            return [sanitized_value for item in value if (sanitized_value := sanitize(item)) is not None]
        if isinstance(value, str):
            lowered = value.lower()
            if "://" in lowered or lowered.startswith(("bearer ", "basic ")):
                return None
            return value
        if isinstance(value, (bool, int, float)) or value is None:
            return value
        return None

    return sanitize(payload)


def _prometheus_label_value(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _prometheus_metric_line(name: str, value: int | float, labels: dict[str, object] | None = None) -> str:
    if not labels:
        return f"{name} {value}"
    label_text = ",".join(f'{key}="{_prometheus_label_value(label_value)}"' for key, label_value in labels.items())
    return f"{name}{{{label_text}}} {value}"


def _normalize_worker_id(worker_id: str) -> str:
    return worker_id.strip() if isinstance(worker_id, str) else ""


def _url_path_with_query(url: str) -> str:
    split = urlsplit(url)
    path = split.path or "/"
    if split.query:
        return f"{path}?{split.query}"
    return path


@dataclass(slots=True)
class RuntimeFrontierItem:
    frontier_id: int
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    hints: PathHeuristicHints
    status: str
    eligible_by_domain: bool
    next_eligible_at: datetime | None
    attempt_count: int
    topic_hit_score: int = 0
    topic_uncertainty_score: int = 100
    topic_breakdown: dict[str, int] | None = None
    branch_yield_adjustment: int = 0
    branch_yield_score: int | None = None
    scorer_version: str = TOPIC_LINK_SCORER_VERSION
    frontier_state: TopicFrontierState | None = None
    canonical_key: str | None = None
    duplicate_of_frontier_id: int | None = None
    robots_policy_evidence: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class FrontierClaimUpdate:
    attempt_status: str
    lease_status: str

    _PROFILE: ClassVar[str] = "frontier-claim-update-contract-v1"
    _STAGE_NAMES: ClassVar[tuple[str, ...]] = (
        "scheduler_claim",
        "capture_execute",
        "frontier_state_update",
    )
    _ALLOWED_LEASE_STATUSES: ClassVar[tuple[str, ...]] = (
        "claimed",
        "completed",
        "failed",
        "blocked",
        "expired",
    )
    _ATTEMPT_TO_LEASE_STATUS: ClassVar[dict[str, str]] = {
        "captured": "completed",
        "trial_captured": "completed",
        "failed": "failed",
        "trial_failed": "failed",
        "blocked_trial_quota": "blocked",
        "expired": "expired",
    }

    @classmethod
    def stage_names(cls) -> tuple[str, ...]:
        return cls._STAGE_NAMES

    @classmethod
    def allowed_lease_statuses(cls) -> tuple[str, ...]:
        return cls._ALLOWED_LEASE_STATUSES

    @classmethod
    def for_attempt_status(cls, attempt_status: str) -> "FrontierClaimUpdate":
        try:
            lease_status = cls._ATTEMPT_TO_LEASE_STATUS[attempt_status]
        except KeyError as exc:
            raise ValueError(f"unsupported frontier attempt status: {attempt_status}") from exc
        return cls(attempt_status=attempt_status, lease_status=lease_status)

    def as_json(self) -> dict[str, object]:
        return {
            "profile": self._PROFILE,
            "stage_names": list(self._STAGE_NAMES),
            "attempt_status": self.attempt_status,
            "lease_status": self.lease_status,
            "stage_statuses": {
                "scheduler_claim": "claimed",
                "capture_execute": self.attempt_status,
                "frontier_state_update": self.lease_status,
            },
        }


@dataclass(slots=True)
class _FrontierRow:
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    frontier_state: TopicFrontierState | None


@dataclass(frozen=True, slots=True)
class _DomainAttemptInfo:
    count_in_quota_window: int = 0
    oldest_in_quota_window: datetime | None = None
    latest_in_quota_window: datetime | None = None
    attempted_at: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class _BranchYieldMaps:
    by_host: dict[str, int]
    by_path_signature: dict[str, int]


def _domain_policy_suppression(apex_domain: ApexDomain) -> str | None:
    status = str(getattr(apex_domain, "status", "active") or "active").strip().lower()
    if status == "banned":
        return "domain-banned"
    if status == "paused":
        return "domain-paused"
    return None


def _topic_score_bucket(value: object) -> str:
    if isinstance(value, bool):
        score = 0
    elif isinstance(value, int):
        score = max(0, min(100, value))
    else:
        score = 0
    if score < 25:
        return "0-24"
    if score < 50:
        return "25-49"
    if score < 75:
        return "50-74"
    return "75-100"


def _safe_ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 3)


def _safe_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _bucket_count(value: int) -> str:
    if value < 0:
        return "negative"
    if value < 1024:
        return "0-1KiB"
    if value < 1024 * 1024:
        return "1KiB-1MiB"
    if value < 1024 * 1024 * 1024:
        return "1MiB-1GiB"
    return "1GiB+"


def _duration_bucket(seconds: int) -> str:
    if seconds < 300:
        return "0-5m"
    if seconds < 3600:
        return "5m-1h"
    if seconds < 86_400:
        return "1h-1d"
    if seconds < 604_800:
        return "1d-7d"
    return "7d+"


_POSTGRES_INT_MIN = -2_147_483_648
_POSTGRES_INT_MAX = 2_147_483_647


def _ready_queue_topic_score_bucket(value: object) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    score = int(value)
    if score < 0:
        score = 0
    elif score > 100:
        score = 100
    bucket = score // 10
    if bucket < 0:
        return 0
    if bucket > 10:
        return 10
    return bucket


def _ready_queue_branch_yield_score(value: object) -> int:
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    rounded = int(round(value))
    if rounded < _POSTGRES_INT_MIN:
        return _POSTGRES_INT_MIN
    if rounded > _POSTGRES_INT_MAX:
        return _POSTGRES_INT_MAX
    return rounded


def _ready_queue_claim_ordering(*, single_shard_scan: bool) -> list[object]:
    if single_shard_scan:
        return [
            FrontierReadyQueue.shard_id.asc(),
            FrontierReadyQueue.ready_bucket.asc(),
            FrontierReadyQueue.topic_score_bucket.desc(),
            FrontierReadyQueue.branch_yield_score.desc(),
            FrontierReadyQueue.ready_at.asc(),
            FrontierReadyQueue.priority_desc.asc(),
            FrontierReadyQueue.url_id.asc(),
        ]
    return [
        FrontierReadyQueue.ready_bucket.asc(),
        FrontierReadyQueue.topic_score_bucket.desc(),
        FrontierReadyQueue.branch_yield_score.desc(),
        FrontierReadyQueue.ready_at.asc(),
        FrontierReadyQueue.priority_desc.asc(),
        FrontierReadyQueue.shard_id.asc(),
        FrontierReadyQueue.url_id.asc(),
    ]


def _ready_queue_claim_order_policy(*, single_shard_scan: bool) -> dict[str, object]:
    if single_shard_scan:
        return {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
            "scope": "single_shard_hot_key_order",
            "ordering_fields": [
                "shard_id",
                "ready_bucket",
                "topic_score_bucket_desc",
                "branch_yield_score_desc",
                "ready_at",
                "priority_desc",
                "url_id",
            ],
            "fairness_policy": "caller_or_worker_owned_shard_scope",
        }
    return {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1",
        "scope": "global_ready_bucket_topic_order",
        "ordering_fields": [
            "ready_bucket",
            "topic_score_bucket_desc",
            "branch_yield_score_desc",
            "ready_at",
            "priority_desc",
            "shard_id",
            "url_id",
        ],
        "fairness_policy": "shard_id_tie_breaker_only_to_avoid_low_shard_bias",
    }


def _full_domain_identity(full_domain: FullDomain, apex_domain: ApexDomain) -> str:
    apex = str(getattr(apex_domain, "apex_hostname", "") or "unknown")
    subdomain = getattr(full_domain, "subdomain", None)
    subdomain_text = str(subdomain).strip() if subdomain is not None else ""
    if subdomain_text:
        return f"{subdomain_text}.{apex}"
    return apex


class FrontierRunner:
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        evaluate_path_heuristics_fn: Callable[[str, LatestUrlState], Any] = evaluate_path_heuristics,
        record_domain_failure_fn: Callable[..., None] = record_domain_failure,
        record_domain_success_fn: Callable[..., None] = record_domain_success,
        is_retry_candidate_fn: Callable[[LatestUrlState], bool] = is_retry_candidate,
        is_revisit_candidate_fn: Callable[[LatestUrlState], bool] = is_revisit_candidate,
        monotonic_fn: Callable[[], float] = perf_counter,
        require_ready_queue_worker_lease: bool = False,
        allow_runtime_projection_fallback: bool = False,
    ) -> None:
        if not isinstance(require_ready_queue_worker_lease, bool):
            raise ValueError("require_ready_queue_worker_lease must be a boolean")
        if not isinstance(allow_runtime_projection_fallback, bool):
            raise ValueError("allow_runtime_projection_fallback must be a boolean")
        self.script_execution = script_execution or ScriptExecutionService()
        self._evaluate_path_heuristics = evaluate_path_heuristics_fn
        self._record_domain_failure = record_domain_failure_fn
        self._record_domain_success = record_domain_success_fn
        self._is_retry_candidate = is_retry_candidate_fn
        self._is_revisit_candidate = is_revisit_candidate_fn
        self._monotonic = monotonic_fn
        self.require_ready_queue_worker_lease = require_ready_queue_worker_lease
        self.allow_runtime_projection_fallback = allow_runtime_projection_fallback
        self._runtime_frontier_strategy = DEFAULT_FRONTIER_STRATEGY
        self._runtime_frontier_strategy_resolution: dict[str, object] | None = None
        self._runtime_frontier_strategy_source = "default"
        self._active_frontier_strategy_source = "default"

    def create_crawl_job(
        self,
        db: Session,
        *,
        name: str,
        topic: str | None = None,
        objective: str | None = None,
        seed_urls: list[str] | None = None,
        frontier_strategy: str = "single-topic-best-first",
        scorer_version: str | None = None,
        policy_snapshot: dict | None = None,
    ) -> CrawlJob:
        now = datetime.now(UTC)
        strategy = frontier_strategy_descriptor(frontier_strategy)
        job = CrawlJob(
            name=name.strip() or "frontier-job",
            status="active",
            topic=topic,
            objective=objective,
            seed_urls_json=list(seed_urls or []),
            frontier_strategy=strategy.name,
            scorer_version=scorer_version,
            policy_snapshot_json=policy_snapshot or strategy.to_policy_snapshot(),
            started_at=now,
        )
        db.add(job)
        db.commit()
        return job

    def enqueue_crawl_job_seed_urls(
        self,
        db: Session,
        *,
        crawl_job_id: int,
        seed_urls: list[str] | None = None,
        limit: int = 1000,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(crawl_job_id, bool) or crawl_job_id < 1:
            raise ValueError("crawl_job_id must be >= 1")
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 5000:
            raise ValueError("limit must be <= 5000")
        enqueued_at = now or datetime.now(UTC)
        if enqueued_at.tzinfo is None:
            enqueued_at = enqueued_at.replace(tzinfo=UTC)
        job = self._ensure_active_crawl_job(db, crawl_job_id=crawl_job_id, now=enqueued_at)
        raw_seed_urls = seed_urls if isinstance(seed_urls, list) else getattr(job, "seed_urls_json", None)
        candidate_seed_urls = [str(url).strip() for url in raw_seed_urls] if isinstance(raw_seed_urls, list) else []
        seed_urls_to_process = [url for url in candidate_seed_urls if url][:limit]
        skipped_seed_url_count = max(0, len(candidate_seed_urls) - len(seed_urls_to_process))
        ready_status_counts: Counter[str] = Counter()
        invalid_seed_url_count = 0
        enqueued_seed_url_count = 0

        for seed_url in seed_urls_to_process:
            split = urlsplit(seed_url)
            if split.scheme not in {"http", "https"} or not split.netloc:
                invalid_seed_url_count += 1
                continue
            try:
                url_row = self._ingest_crawl_job_seed_url(db, seed_url, now=enqueued_at)
                row = self._normalize_frontier_row(
                    db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
                    .join(FullDomain, FullDomain.id == Url.full_domain_id)
                    .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
                    .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
                    .filter(Url.id == url_row.id, Url.is_deleted.is_(False))
                    .one_or_none()
                )
            except Exception:
                invalid_seed_url_count += 1
                continue
            if row is None:
                invalid_seed_url_count += 1
                continue
            frontier_state = row.frontier_state
            if frontier_state is None:
                frontier_state = TopicFrontierState(
                    url_id=row.url.id,
                    discovered_at=enqueued_at,
                    discovery_depth=0,
                    crawl_status="queued",
                    priority_score=0,
                    topic_score=0,
                    uncertainty_score=100,
                    score_breakdown_json={
                        "profile": "generated-site-crawler-seed-frontier-state-v1",
                        "source": "crawl_job_seed_url",
                        "crawl_job_id": crawl_job_id,
                    },
                    next_eligible_at=None,
                )
                db.add(frontier_state)
                self._flush_if_possible(db)
                row = _FrontierRow(
                    url=row.url,
                    full_domain=row.full_domain,
                    apex_domain=row.apex_domain,
                    frontier_state=frontier_state,
                )
            elif frontier_state.suppression_reason is None:
                frontier_state.crawl_status = "queued"
                frontier_state.retry_after = None
                frontier_state.revisit_after = None
                frontier_state.next_eligible_at = None

            item = self._build_projection(
                row.url,
                row.full_domain,
                row.apex_domain,
                frontier_state=frontier_state,
                now=enqueued_at,
                recent_domain_attempt_count=0,
                oldest_attempt_in_window=None,
                latest_attempt_in_window=None,
                domain_attempted_at=(),
            )
            self.sync_frontier_ready_queue_item(db, item, projection_now=enqueued_at)
            ready_status_counts[str(item.status or "unknown")] += 1
            enqueued_seed_url_count += 1

        self._flush_if_possible(db)
        return {
            "profile": "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1",
            "source": "crawl_job_seed_urls",
            "crawl_job_id": crawl_job_id,
            "seed_url_count": len(candidate_seed_urls),
            "processed_seed_url_count": len(seed_urls_to_process),
            "enqueued_seed_url_count": enqueued_seed_url_count,
            "invalid_seed_url_count": invalid_seed_url_count,
            "skipped_seed_url_count": skipped_seed_url_count,
            "ready_status_counts": dict(sorted(ready_status_counts.items())),
            "raw_seed_urls_returned": False,
            "limitations": [
                "bounded_seed_url_enqueue",
                "ready_queue_materialization_only",
                "not_frontier_worker_execution",
                "not_crawler_execution",
                "not_payload_writer",
                "raw_seed_urls_not_returned",
            ],
        }

    def _ingest_crawl_job_seed_url(self, db: Session, seed_url: str, *, now: datetime) -> Url:
        apex, subdomain = extract_domain_parts(seed_url)
        if not apex:
            raise ValueError("seed URL host is required")
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is None:
            apex_row = ApexDomain(apex_hostname=apex)
            db.add(apex_row)
            self._flush_if_possible(db)
        scheme = (urlsplit(seed_url).scheme or "").lower()
        if scheme == "http":
            apex_row.seen_http = True
        if scheme == "https":
            apex_row.seen_https = True
        full_domain = (
            db.query(FullDomain)
            .filter(
                FullDomain.apex_domain_id == apex_row.id,
                FullDomain.subdomain == subdomain,
            )
            .one_or_none()
        )
        if full_domain is None:
            full_domain = FullDomain(apex_domain_id=apex_row.id, subdomain=subdomain)
            db.add(full_domain)
            self._flush_if_possible(db)
        scheme_code = scheme_codes.get_or_create(db, scheme or "https")
        method_code = request_method_codes.get_or_create(db, "get")
        path = _url_path_with_query(seed_url)
        row = (
            db.query(Url)
            .filter(
                Url.full_domain_id == full_domain.id,
                Url.scheme_code == scheme_code,
                Url.method_code == method_code,
                Url.path == path,
            )
            .one_or_none()
        )
        if row is None:
            row = Url(
                full_domain_id=full_domain.id,
                scheme_code=scheme_code,
                method_code=method_code,
                path=path,
                original_url=seed_url,
                first_seen_at=now,
                last_seen_at=now,
            )
            db.add(row)
            self._flush_if_possible(db)
        else:
            if row.first_seen_at is None:
                row.first_seen_at = now
            row.last_seen_at = now
        return row

    def list_crawl_jobs(self, db: Session, *, limit: int = 50) -> list[CrawlJob]:
        return db.query(CrawlJob).order_by(CrawlJob.id.desc()).limit(limit).all()

    def list_frontier_strategy_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(FrontierStrategyVersion)
            .order_by(FrontierStrategyVersion.id.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_frontier_strategy_version(row) for row in rows]

    def create_frontier_strategy_version(
        self,
        db: Session,
        *,
        name: str,
        version: str,
        descriptor_json: dict | None,
        created_by: str | None,
        metadata_json: dict | None,
    ) -> dict[str, object]:
        strategy_name = str(name).strip()
        strategy_version = str(version).strip()
        if not strategy_name:
            raise ValueError("frontier strategy name is required")
        if not strategy_version:
            raise ValueError("frontier strategy version is required")
        if strategy_name != DEFAULT_FRONTIER_STRATEGY.name:
            raise ValueError(f"unsupported frontier strategy name: {strategy_name}")
        validate_frontier_strategy_descriptor_json(descriptor_json)
        descriptor = dict(descriptor_json or {})
        metadata = dict(metadata_json or {})
        event = FrontierLearningEvent(
            event_type="frontier_strategy_candidate_created",
            source="human",
            reviewed=False,
            reviewer=created_by,
            review_status="pending",
            policy_version=strategy_version,
            after_json={"strategy_version": strategy_version, "status": "candidate"},
            evidence_json={"frontier_strategy_name": strategy_name},
        )
        db.add(event)
        db.flush()
        strategy = FrontierStrategyVersion(
            name=strategy_name,
            version=strategy_version,
            status="candidate",
            descriptor_json=descriptor,
            created_by_event_id=event.id,
            metadata_json=metadata,
        )
        db.add(strategy)
        db.commit()
        return self._serialize_frontier_strategy_version(strategy)

    def activate_frontier_strategy_version(
        self,
        db: Session,
        *,
        strategy_version_id: int,
        reviewer: str | None,
    ) -> dict[str, object] | None:
        strategy = db.query(FrontierStrategyVersion).filter(FrontierStrategyVersion.id == strategy_version_id).one_or_none()
        if strategy is None:
            return None
        if strategy.name != DEFAULT_FRONTIER_STRATEGY.name:
            raise ValueError(f"unsupported frontier strategy name: {strategy.name}")
        validate_frontier_strategy_descriptor_json(strategy.descriptor_json)
        scorecard = self.evaluate_frontier_strategy_scorecard(
            db,
            descriptor_json=strategy.descriptor_json,
            name=strategy.name,
            version=strategy.version,
        )
        if not scorecard["eligible_for_activation"]:
            blockers = ", ".join(str(item) for item in scorecard["activation_blockers"])
            raise ValueError(f"frontier strategy activation blocked: {blockers}")
        now = datetime.now(UTC)
        active_rows = (
            db.query(FrontierStrategyVersion)
            .filter(
                FrontierStrategyVersion.name == strategy.name,
                FrontierStrategyVersion.status == "active",
            )
            .all()
        )
        for row in active_rows:
            if row.id != strategy.id:
                row.status = "inactive"
        strategy.status = "active"
        strategy.activated_at = now
        db.add(
            FrontierLearningEvent(
                event_type="frontier_strategy_manually_activated",
                source="human",
                reviewed=True,
                reviewed_at=now,
                reviewer=reviewer,
                review_status="accepted",
                policy_version=strategy.version,
                effective_at=now,
                after_json={"strategy_version": strategy.version, "status": "active"},
                evidence_json={"frontier_strategy_version_id": strategy.id},
            )
        )
        db.commit()
        return self._serialize_frontier_strategy_version(strategy)

    def evaluate_frontier_strategy_scorecard(
        self,
        db: Session,
        *,
        descriptor_json: dict | None = None,
        name: str = DEFAULT_FRONTIER_STRATEGY.name,
        version: str = DEFAULT_FRONTIER_STRATEGY.version,
    ) -> dict[str, object]:
        validate_frontier_strategy_descriptor_json(descriptor_json)
        descriptor = frontier_strategy_descriptor_from_json(
            name=name,
            version=version,
            descriptor_json=descriptor_json,
        )
        policy = descriptor.evaluation_policy
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.id.desc())
            .limit(int(policy["lookback_attempts"]))
            .all()
        )
        search_index_document_counts = self._frontier_attempt_search_index_document_counts(db, attempts)
        readable_search_index_document_counts = self._frontier_attempt_readable_search_index_document_counts(
            db,
            attempts,
        )
        low_noise_search_index_document_counts = self._frontier_attempt_low_noise_search_index_document_counts(
            db,
            attempts,
        )
        quality_evidence_search_index_document_counts = (
            self._frontier_attempt_quality_evidence_search_index_document_counts(
                db,
                attempts,
            )
        )
        counts = self._frontier_attempt_scorecard_counts(
            attempts,
            search_index_document_counts=search_index_document_counts,
            readable_search_index_document_counts=readable_search_index_document_counts,
            low_noise_search_index_document_counts=low_noise_search_index_document_counts,
            quality_evidence_search_index_document_counts=quality_evidence_search_index_document_counts,
        )
        metrics = self._frontier_attempt_scorecard_metrics(
            attempts,
            counts,
            policy,
            search_index_document_counts=search_index_document_counts,
            readable_search_index_document_counts=readable_search_index_document_counts,
            low_noise_search_index_document_counts=low_noise_search_index_document_counts,
        )
        shadow_replay = self._frontier_attempt_shadow_replay(
            attempts,
            candidate_descriptor=descriptor,
            policy=policy,
        )
        decision_audits = self._frontier_strategy_scorecard_decision_audits(
            db,
            attempts=attempts,
            decision_kind="run_next",
            limit=int(policy["lookback_attempts"]),
        )
        candidate_snapshot_replay = self._frontier_candidate_snapshot_replay(
            decision_audits,
            candidate_descriptor=descriptor,
            policy=policy,
        )
        activation_blockers: list[str] = []
        if counts["labeled_outcomes"] < int(policy["minimum_labeled_outcomes"]):
            activation_blockers.append("minimum_labeled_outcomes_not_met")
        if descriptor.ranking_factors != DEFAULT_FRONTIER_STRATEGY.ranking_factors:
            if candidate_snapshot_replay.get("status") != "available":
                if candidate_snapshot_replay.get("reason") == "unsupported_baseline_strategy_version":
                    activation_blockers.append("candidate_snapshot_replay_unsupported_baseline")
                elif candidate_snapshot_replay.get("reason") == "comparison_mode_not_shadow_replay":
                    activation_blockers.append("candidate_snapshot_replay_comparison_mode_not_shadow_replay")
                else:
                    activation_blockers.append("candidate_snapshot_replay_evidence_missing")
            else:
                if int(candidate_snapshot_replay.get("truncated_snapshots") or 0) > 0:
                    activation_blockers.append("candidate_snapshot_replay_truncated")
                if int(candidate_snapshot_replay.get("skipped_decisions") or 0) > 0:
                    activation_blockers.append("candidate_snapshot_replay_incomplete")
                if int(candidate_snapshot_replay.get("baseline_selected_url_changes") or 0) > 0:
                    activation_blockers.append("candidate_snapshot_replay_baseline_mismatch")
        evidence_coverage = _frontier_scorecard_evidence_coverage(counts)
        return {
            "strategy": {
                "name": descriptor.name,
                "version": descriptor.version,
            },
            "evaluation_policy": policy,
            "counts": counts,
            "evidence_coverage": evidence_coverage,
            "evidence_gaps": _frontier_scorecard_evidence_gaps(evidence_coverage),
            "metrics": metrics,
            "quality_yield_policy": {
                "readable_search_index_signal": "readability_signal.is_probably_readable",
                "low_noise_template_noise_ratio_max": _LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX,
                "source": "capture_search_documents.indexed_fields_json.readable_text_extraction",
            },
            "shadow_replay": shadow_replay,
            "candidate_snapshot_replay": candidate_snapshot_replay,
            "eligible_for_activation": not activation_blockers,
            "activation_blockers": activation_blockers,
        }

    def compare_frontier_strategy_scorecards(
        self,
        db: Session,
        *,
        candidates: list[dict[str, object]],
    ) -> dict[str, object]:
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("strategy comparison candidates must be a non-empty list")
        if len(candidates) > 20:
            raise ValueError("strategy comparison candidates must contain at most 20 items")

        items: list[dict[str, object]] = []
        for index, candidate in enumerate(candidates):
            if not isinstance(candidate, dict):
                raise ValueError("strategy comparison candidate must be an object")
            descriptor = candidate.get("descriptor", candidate.get("descriptor_json", {}))
            if descriptor is not None and not isinstance(descriptor, dict):
                raise ValueError("strategy comparison candidate descriptor must be an object")
            scorecard = self.evaluate_frontier_strategy_scorecard(
                db,
                descriptor_json=descriptor if isinstance(descriptor, dict) else {},
                name=str(candidate.get("name") or DEFAULT_FRONTIER_STRATEGY.name),
                version=str(candidate.get("version") or f"candidate-{index + 1}"),
            )
            comparison_score = _frontier_strategy_comparison_score(scorecard)
            item = dict(scorecard)
            item["comparison_score"] = comparison_score
            items.append(item)

        items.sort(
            key=lambda item: (
                0 if item.get("eligible_for_activation") else 1,
                -float(item.get("comparison_score") or 0.0),
                str((item.get("strategy") or {}).get("version") if isinstance(item.get("strategy"), dict) else ""),
            )
        )
        for rank, item in enumerate(items, start=1):
            item["comparison_rank"] = rank
        recommended = next((item["strategy"] for item in items if item.get("eligible_for_activation")), None)
        return {
            "profile": "frontier-strategy-comparison-v1",
            "compared_count": len(items),
            "ranking_basis": {
                "eligible_first": True,
                "metric_weights": {
                    "topic_hit_rate": 0.4,
                    "capture_success_rate": 0.3,
                    "discovery_hit_rate": 0.2,
                    "low_noise_search_index_hit_rate": 0.1,
                },
            },
            "recommended_strategy": recommended,
            "items": items,
        }

    def topic_calibration_drift_profile(self, db: Session, *, limit: int = 500) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 5000)
        rows = (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )
        examples = []
        for label, _url, state in rows:
            example = _topic_calibration_example(label, state)
            if example is not None:
                examples.append(example)
        label_counts = Counter(_topic_label_value(label.label) for label, _url, _state in rows)
        positive_count = sum(1 for item in examples if item["positive_label"])
        negative_count = len(examples) - positive_count
        calibration = _topic_calibration_summary(examples)
        return {
            "profile": "evidently-river-inspired-topic-calibration-drift-profile-v1",
            "source": "topic_page_labels_joined_to_frontier_state",
            "limit": bounded_limit,
            "counts": {
                "input_labels": len(rows),
                "profiled_labels": len(examples),
                "unprofiled_labels": len(rows) - len(examples),
                "positive_labels": positive_count,
                "negative_labels": negative_count,
            },
            "label_counts": {
                "strong": int(label_counts.get("strong", 0)),
                "weak": int(label_counts.get("weak", 0)),
                "irrelevant": int(label_counts.get("irrelevant", 0)),
            },
            "scorer_version_counts": dict(sorted(Counter(str(item["scorer_version"]) for item in examples).items())),
            "score_buckets": _topic_score_buckets(examples),
            "calibration": calibration,
            "window_drift": _topic_window_drift(examples),
            "drift_flags": _topic_drift_flags(examples, calibration),
            "limitations": [
                "compact_profile_only",
                "recent_labels_only",
                "not_full_feature_store",
                "not_time_based_backtest",
                "raw_urls_not_returned",
            ],
        }

    def _serialize_frontier_strategy_version(self, row: FrontierStrategyVersion) -> dict[str, object]:
        return {
            "id": row.id,
            "name": row.name,
            "version": row.version,
            "status": row.status,
            "descriptor": row.descriptor_json,
            "descriptor_validation": self._frontier_strategy_descriptor_validation(row.descriptor_json),
            "activated_at": row.activated_at.isoformat() if row.activated_at else None,
            "metadata": row.metadata_json or {},
        }

    def _frontier_strategy_descriptor_validation(self, descriptor_json: dict | None) -> dict[str, object]:
        try:
            validate_frontier_strategy_descriptor_json(descriptor_json)
        except ValueError as exc:
            return {
                "status": "invalid",
                "validation_error": str(exc),
            }
        return {
            "status": "valid",
            "validation_error": None,
        }

    def _frontier_attempt_scorecard_counts(
        self,
        attempts: list[FrontierAttempt],
        *,
        search_index_document_counts: dict[tuple[str, int], int] | None = None,
        readable_search_index_document_counts: dict[tuple[str, int], int] | None = None,
        low_noise_search_index_document_counts: dict[tuple[str, int], int] | None = None,
        quality_evidence_search_index_document_counts: dict[tuple[str, int], int] | None = None,
    ) -> dict[str, int]:
        captured = sum(1 for attempt in attempts if attempt.status == "captured")
        failed = sum(1 for attempt in attempts if attempt.status == "failed")
        discovered_counts = [self._attempt_discovered_count(attempt) for attempt in attempts]
        saved_record_counts = [self._attempt_saved_record_count(attempt) for attempt in attempts]
        structured_field_counts = [self._attempt_structured_field_count(attempt) for attempt in attempts]
        saved_identity_digest_counts = [self._attempt_saved_identity_digest_count(attempt) for attempt in attempts]
        search_index_document_counts = search_index_document_counts or {}
        readable_search_index_document_counts = readable_search_index_document_counts or {}
        low_noise_search_index_document_counts = low_noise_search_index_document_counts or {}
        quality_evidence_search_index_document_counts = quality_evidence_search_index_document_counts or {}
        indexed_document_counts = [
            self._attempt_search_index_document_count(attempt, search_index_document_counts)
            for attempt in attempts
        ]
        readable_indexed_document_counts = [
            self._attempt_search_index_document_count(attempt, readable_search_index_document_counts)
            for attempt in attempts
        ]
        low_noise_indexed_document_counts = [
            self._attempt_search_index_document_count(attempt, low_noise_search_index_document_counts)
            for attempt in attempts
        ]
        quality_evidence_indexed_document_counts = [
            self._attempt_search_index_document_count(attempt, quality_evidence_search_index_document_counts)
            for attempt in attempts
        ]
        return {
            "attempts": len(attempts),
            "labeled_outcomes": captured + failed,
            "captured": captured,
            "failed": failed,
            "host_budget_blocked": sum(1 for attempt in attempts if self._attempt_host_budget_blocked(attempt)),
            "duplicate_suppressed": sum(1 for attempt in attempts if self._attempt_duplicate_suppressed(attempt)),
            "topic_hits": sum(1 for attempt in attempts if int(attempt.selected_topic_score or 0) > 0),
            "discovery_evidence_attempts": sum(1 for attempt in attempts if self._attempt_has_discovery_evidence(attempt)),
            "discovery_hits": sum(1 for count in discovered_counts if count > 0),
            "discovered_urls": sum(discovered_counts),
            "saved_information_summary_attempts": sum(
                1 for attempt in attempts if self._attempt_has_saved_information_summary(attempt)
            ),
            "saved_information_hits": sum(
                1 for saved_records, structured_fields in zip(saved_record_counts, structured_field_counts) if saved_records > 0 or structured_fields > 0
            ),
            "saved_records": sum(saved_record_counts),
            "structured_fields": sum(structured_field_counts),
            "saved_identity_evidence_attempts": sum(
                1 for attempt in attempts if self._attempt_has_saved_identity_evidence(attempt)
            ),
            "saved_identity_digests": sum(saved_identity_digest_counts),
            "search_index_matchable_attempts": sum(1 for attempt in attempts if self._attempt_capture_key(attempt) is not None),
            "search_index_hits": sum(1 for count in indexed_document_counts if count > 0),
            "search_index_documents": sum(indexed_document_counts),
            "readable_search_index_hits": sum(1 for count in readable_indexed_document_counts if count > 0),
            "readable_search_index_documents": sum(readable_indexed_document_counts),
            "low_noise_search_index_hits": sum(1 for count in low_noise_indexed_document_counts if count > 0),
            "low_noise_search_index_documents": sum(low_noise_indexed_document_counts),
            "search_index_quality_evidence_hits": sum(
                1 for count in quality_evidence_indexed_document_counts if count > 0
            ),
            "search_index_quality_evidence_documents": sum(quality_evidence_indexed_document_counts),
        }

    def _frontier_attempt_scorecard_metrics(
        self,
        attempts: list[FrontierAttempt],
        counts: dict[str, int],
        policy: dict[str, object],
        *,
        search_index_document_counts: dict[tuple[str, int], int] | None = None,
        readable_search_index_document_counts: dict[tuple[str, int], int] | None = None,
        low_noise_search_index_document_counts: dict[tuple[str, int], int] | None = None,
    ) -> dict[str, float]:
        metrics: dict[str, float] = {}
        attempt_count = counts["attempts"]
        for metric in policy["metrics"]:
            if metric == "topic_hit_rate":
                metrics[metric] = _scorecard_rate(counts["topic_hits"], attempt_count)
            elif metric == "capture_success_rate":
                metrics[metric] = _scorecard_rate(counts["captured"], attempt_count)
            elif metric == "mean_selected_priority":
                metrics[metric] = _scorecard_mean([int(attempt.selected_priority or 0) for attempt in attempts])
            elif metric == "host_budget_block_rate":
                metrics[metric] = _scorecard_rate(counts["host_budget_blocked"], attempt_count)
            elif metric == "duplicate_suppression_rate":
                metrics[metric] = _scorecard_rate(counts["duplicate_suppressed"], attempt_count)
            elif metric == "discovery_hit_rate":
                metrics[metric] = _scorecard_rate(counts["discovery_hits"], attempt_count)
            elif metric == "mean_discovered_url_count":
                metrics[metric] = _scorecard_mean([self._attempt_discovered_count(attempt) for attempt in attempts])
            elif metric == "saved_information_hit_rate":
                metrics[metric] = _scorecard_rate(counts["saved_information_hits"], attempt_count)
            elif metric == "mean_saved_record_count":
                metrics[metric] = _scorecard_mean([self._attempt_saved_record_count(attempt) for attempt in attempts])
            elif metric == "mean_structured_field_count":
                metrics[metric] = _scorecard_mean([self._attempt_structured_field_count(attempt) for attempt in attempts])
            elif metric == "saved_identity_evidence_hit_rate":
                metrics[metric] = _scorecard_rate(counts["saved_identity_evidence_attempts"], attempt_count)
            elif metric == "mean_saved_identity_digest_count":
                metrics[metric] = _scorecard_mean([self._attempt_saved_identity_digest_count(attempt) for attempt in attempts])
            elif metric == "search_index_hit_rate":
                metrics[metric] = _scorecard_rate(counts["search_index_hits"], attempt_count)
            elif metric == "mean_search_index_document_count":
                metrics[metric] = _scorecard_mean(
                    [
                        self._attempt_search_index_document_count(
                            attempt,
                            search_index_document_counts,
                        )
                        for attempt in attempts
                    ]
                )
            elif metric == "readable_search_index_hit_rate":
                metrics[metric] = _scorecard_rate(counts["readable_search_index_hits"], attempt_count)
            elif metric == "mean_readable_search_index_document_count":
                metrics[metric] = _scorecard_mean(
                    [
                        self._attempt_search_index_document_count(
                            attempt,
                            readable_search_index_document_counts,
                        )
                        for attempt in attempts
                    ]
                )
            elif metric == "low_noise_search_index_hit_rate":
                metrics[metric] = _scorecard_rate(counts["low_noise_search_index_hits"], attempt_count)
            elif metric == "mean_low_noise_search_index_document_count":
                metrics[metric] = _scorecard_mean(
                    [
                        self._attempt_search_index_document_count(
                            attempt,
                            low_noise_search_index_document_counts,
                        )
                        for attempt in attempts
                    ]
                )
        return metrics

    def _attempt_host_budget_blocked(self, attempt: FrontierAttempt) -> bool:
        snapshot = attempt.host_budget_snapshot_json or {}
        return isinstance(snapshot, dict) and snapshot.get("eligible_by_domain") is False

    def _attempt_duplicate_suppressed(self, attempt: FrontierAttempt) -> bool:
        result = attempt.result_json or {}
        return isinstance(result, dict) and result.get("duplicate_of_frontier_id") is not None

    def _attempt_discovered_count(self, attempt: FrontierAttempt) -> int:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        if "discovered_count" in result:
            return max(0, _int_or_default(result.get("discovered_count"), 0))
        summary = result.get("saved_information_summary")
        if isinstance(summary, dict):
            return max(0, _int_or_default(summary.get("discovered_count"), 0))
        return 0

    def _attempt_has_discovery_evidence(self, attempt: FrontierAttempt) -> bool:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        if "discovered_count" in result:
            return True
        summary = result.get("saved_information_summary")
        return isinstance(summary, dict) and "discovered_count" in summary

    def _attempt_has_saved_information_summary(self, attempt: FrontierAttempt) -> bool:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        return isinstance(result.get("saved_information_summary"), dict)

    def _attempt_saved_information_summary(self, attempt: FrontierAttempt) -> dict[str, object]:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        summary = result.get("saved_information_summary")
        return summary if isinstance(summary, dict) else {}

    def _attempt_saved_record_count(self, attempt: FrontierAttempt) -> int:
        return max(0, _int_or_default(self._attempt_saved_information_summary(attempt).get("saved_record_count"), 0))

    def _attempt_structured_field_count(self, attempt: FrontierAttempt) -> int:
        return max(0, _int_or_default(self._attempt_saved_information_summary(attempt).get("structured_field_count"), 0))

    def _attempt_has_saved_identity_evidence(self, attempt: FrontierAttempt) -> bool:
        summary = self._attempt_saved_information_summary(attempt)
        return isinstance(summary.get("record_identity_evidence"), dict)

    def _attempt_saved_identity_digest_count(self, attempt: FrontierAttempt) -> int:
        summary = self._attempt_saved_information_summary(attempt)
        evidence = summary.get("record_identity_evidence")
        if not isinstance(evidence, dict):
            return 0
        return max(0, _int_or_default(evidence.get("identity_digest_count"), 0))

    def _frontier_attempt_search_index_document_counts(
        self,
        db: Session,
        attempts: list[FrontierAttempt],
    ) -> dict[tuple[str, int], int]:
        capture_keys = {
            capture_key
            for attempt in attempts
            if (capture_key := self._attempt_capture_key(attempt)) is not None
        }
        if not capture_keys:
            return {}

        capture_kinds = sorted({kind for kind, _capture_id in capture_keys})
        capture_ids = sorted({capture_id for _kind, capture_id in capture_keys})
        rows = (
            db.query(CaptureSearchDocument)
            .filter(
                CaptureSearchDocument.capture_kind.in_(capture_kinds),
                CaptureSearchDocument.capture_id.in_(capture_ids),
            )
            .all()
        )
        counts: dict[tuple[str, int], int] = {}
        for row in rows:
            kind = getattr(row, "capture_kind", None)
            capture_id = getattr(row, "capture_id", None)
            if not isinstance(kind, str) or not isinstance(capture_id, int):
                continue
            key = (kind, capture_id)
            if key not in capture_keys:
                continue
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _frontier_attempt_readable_search_index_document_counts(
        self,
        db: Session,
        attempts: list[FrontierAttempt],
    ) -> dict[tuple[str, int], int]:
        capture_keys = {
            capture_key
            for attempt in attempts
            if (capture_key := self._attempt_capture_key(attempt)) is not None
        }
        if not capture_keys:
            return {}

        capture_kinds = sorted({kind for kind, _capture_id in capture_keys})
        capture_ids = sorted({capture_id for _kind, capture_id in capture_keys})
        rows = (
            db.query(CaptureSearchDocument)
            .filter(
                CaptureSearchDocument.capture_kind.in_(capture_kinds),
                CaptureSearchDocument.capture_id.in_(capture_ids),
            )
            .all()
        )
        counts: dict[tuple[str, int], int] = {}
        for row in rows:
            kind = getattr(row, "capture_kind", None)
            capture_id = getattr(row, "capture_id", None)
            if not isinstance(kind, str) or not isinstance(capture_id, int):
                continue
            key = (kind, capture_id)
            if key not in capture_keys or not self._search_document_probably_readable(row):
                continue
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _frontier_attempt_low_noise_search_index_document_counts(
        self,
        db: Session,
        attempts: list[FrontierAttempt],
    ) -> dict[tuple[str, int], int]:
        capture_keys = {
            capture_key
            for attempt in attempts
            if (capture_key := self._attempt_capture_key(attempt)) is not None
        }
        if not capture_keys:
            return {}

        capture_kinds = sorted({kind for kind, _capture_id in capture_keys})
        capture_ids = sorted({capture_id for _kind, capture_id in capture_keys})
        rows = (
            db.query(CaptureSearchDocument)
            .filter(
                CaptureSearchDocument.capture_kind.in_(capture_kinds),
                CaptureSearchDocument.capture_id.in_(capture_ids),
            )
            .all()
        )
        counts: dict[tuple[str, int], int] = {}
        for row in rows:
            kind = getattr(row, "capture_kind", None)
            capture_id = getattr(row, "capture_id", None)
            if not isinstance(kind, str) or not isinstance(capture_id, int):
                continue
            key = (kind, capture_id)
            if key not in capture_keys or not self._search_document_low_noise(row):
                continue
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _frontier_attempt_quality_evidence_search_index_document_counts(
        self,
        db: Session,
        attempts: list[FrontierAttempt],
    ) -> dict[tuple[str, int], int]:
        capture_keys = {
            capture_key
            for attempt in attempts
            if (capture_key := self._attempt_capture_key(attempt)) is not None
        }
        if not capture_keys:
            return {}

        capture_kinds = sorted({kind for kind, _capture_id in capture_keys})
        capture_ids = sorted({capture_id for _kind, capture_id in capture_keys})
        rows = (
            db.query(CaptureSearchDocument)
            .filter(
                CaptureSearchDocument.capture_kind.in_(capture_kinds),
                CaptureSearchDocument.capture_id.in_(capture_ids),
            )
            .all()
        )
        counts: dict[tuple[str, int], int] = {}
        for row in rows:
            kind = getattr(row, "capture_kind", None)
            capture_id = getattr(row, "capture_id", None)
            if not isinstance(kind, str) or not isinstance(capture_id, int):
                continue
            key = (kind, capture_id)
            if key not in capture_keys or not self._search_document_has_readability_signal(row):
                continue
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _search_document_has_readability_signal(self, row: CaptureSearchDocument) -> bool:
        fields = getattr(row, "indexed_fields_json", None)
        if not isinstance(fields, dict):
            return False
        readable_text_extraction = fields.get("readable_text_extraction")
        if not isinstance(readable_text_extraction, dict):
            return False
        return isinstance(readable_text_extraction.get("readability_signal"), dict)

    def _search_document_probably_readable(self, row: CaptureSearchDocument) -> bool:
        fields = getattr(row, "indexed_fields_json", None)
        if not isinstance(fields, dict):
            return False
        readable_text_extraction = fields.get("readable_text_extraction")
        if not isinstance(readable_text_extraction, dict):
            return False
        readability_signal = readable_text_extraction.get("readability_signal")
        return isinstance(readability_signal, dict) and readability_signal.get("is_probably_readable") is True

    def _search_document_low_noise(self, row: CaptureSearchDocument) -> bool:
        fields = getattr(row, "indexed_fields_json", None)
        if not isinstance(fields, dict):
            return False
        readable_text_extraction = fields.get("readable_text_extraction")
        if not isinstance(readable_text_extraction, dict):
            return False
        readability_signal = readable_text_extraction.get("readability_signal")
        if not isinstance(readability_signal, dict):
            return False
        template_noise_ratio = readability_signal.get("template_noise_ratio")
        if isinstance(template_noise_ratio, bool):
            return False
        try:
            return float(template_noise_ratio) <= _LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX
        except (TypeError, ValueError):
            return False

    def _attempt_search_index_document_count(
        self,
        attempt: FrontierAttempt,
        search_index_document_counts: dict[tuple[str, int], int] | None = None,
    ) -> int:
        capture_key = self._attempt_capture_key(attempt)
        if capture_key is None:
            return 0
        return max(0, int((search_index_document_counts or {}).get(capture_key, 0)))

    def _attempt_capture_key(self, attempt: FrontierAttempt) -> tuple[str, int] | None:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        capture_kind = result.get("capture_kind")
        capture_id = result.get("capture_id")
        if not isinstance(capture_kind, str) or not capture_kind:
            return None
        if isinstance(capture_id, bool):
            return None
        try:
            parsed_capture_id = int(capture_id)
        except (TypeError, ValueError):
            return None
        if parsed_capture_id <= 0:
            return None
        return capture_kind, parsed_capture_id

    def _frontier_attempt_shadow_replay(
        self,
        attempts: list[FrontierAttempt],
        *,
        candidate_descriptor: FrontierStrategyDescriptor,
        policy: dict[str, object],
    ) -> dict[str, object]:
        if policy.get("comparison_mode") != "shadow-replay":
            return {
                "status": "not_applicable",
                "comparison_mode": policy.get("comparison_mode"),
                "reason": "comparison_mode_not_shadow_replay",
            }
        baseline_strategy_version = str(policy.get("baseline_strategy_version") or DEFAULT_FRONTIER_STRATEGY.version)
        if baseline_strategy_version != DEFAULT_FRONTIER_STRATEGY.version:
            return {
                "status": "not_applicable",
                "comparison_mode": "shadow-replay",
                "baseline_strategy_version": baseline_strategy_version,
                "supported_baseline_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
                "reason": "unsupported_baseline_strategy_version",
            }

        evaluated: list[tuple[int, int]] = []
        skipped = 0
        for attempt in attempts:
            if not self._attempt_shadow_replay_eligible(attempt):
                skipped += 1
                continue
            baseline_score = self._attempt_strategy_shadow_score(
                attempt,
                ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
            )
            candidate_score = self._attempt_strategy_shadow_score(
                attempt,
                ranking_factors=candidate_descriptor.ranking_factors,
            )
            evaluated.append((baseline_score, candidate_score))

        deltas = [candidate - baseline for baseline, candidate in evaluated]
        return {
            "status": "available" if evaluated else "insufficient_evidence",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": baseline_strategy_version,
            "candidate_strategy_version": candidate_descriptor.version,
            "source": str(policy.get("source") or "historical_frontier_attempts"),
            "evaluated_attempts": len(evaluated),
            "skipped_attempts": skipped,
            "improved_attempts": sum(1 for delta in deltas if delta > 0),
            "regressed_attempts": sum(1 for delta in deltas if delta < 0),
            "unchanged_attempts": sum(1 for delta in deltas if delta == 0),
            "mean_baseline_score": _scorecard_mean([baseline for baseline, _candidate in evaluated]),
            "mean_candidate_score": _scorecard_mean([candidate for _baseline, candidate in evaluated]),
            "mean_score_delta": _scorecard_mean(deltas),
            "limitations": [
                "selected_attempt_only",
                "no_full_candidate_set_replay",
                "no_fetch_side_effect_replay",
            ],
        }

    def _attempt_shadow_replay_eligible(self, attempt: FrontierAttempt) -> bool:
        if attempt.status not in {"captured", "failed", "trial_failed", "trial_captured"}:
            return False
        snapshot = attempt.host_budget_snapshot_json if isinstance(attempt.host_budget_snapshot_json, dict) else {}
        return snapshot.get("eligible_by_domain") is not False

    def _attempt_strategy_shadow_score(
        self,
        attempt: FrontierAttempt,
        *,
        ranking_factors: tuple[str, ...],
    ) -> int:
        score = 0
        snapshot = attempt.host_budget_snapshot_json if isinstance(attempt.host_budget_snapshot_json, dict) else {}
        for factor in ranking_factors:
            if factor == "domain_eligibility":
                score += 0 if snapshot.get("eligible_by_domain") is not False else -1000
            elif factor == "suppression":
                score += -1000 if self._attempt_duplicate_suppressed(attempt) else 0
            elif factor == "topic_score":
                score += int(attempt.selected_topic_score or 0)
            elif factor == "branch_yield_adjustment":
                score += self._attempt_shadow_branch_yield_adjustment(snapshot)
            elif factor == "uncertainty":
                score += int(attempt.selected_uncertainty_score or 0)
            elif factor == "path_priority":
                score += int(attempt.selected_priority or 0)
            elif factor == "render_hint":
                score += 1 if self._attempt_shadow_render_hint(attempt) else 0
        return score

    def _attempt_shadow_branch_yield_adjustment(self, snapshot: dict[str, object]) -> int:
        raw = snapshot.get("rolling_yield_score")
        if raw is None:
            return 0
        try:
            return max(-10, min(10, round(int(raw) / 8)))
        except (TypeError, ValueError):
            return 0

    def _attempt_shadow_render_hint(self, attempt: FrontierAttempt) -> bool:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        rendering_evidence = result.get("rendering_policy_evidence")
        if not isinstance(rendering_evidence, dict):
            return False
        return rendering_evidence.get("should_render") is True

    def _frontier_candidate_snapshot_replay(
        self,
        decision_audits: list[object],
        *,
        candidate_descriptor: FrontierStrategyDescriptor,
        policy: dict[str, object],
    ) -> dict[str, object]:
        if policy.get("comparison_mode") != "shadow-replay":
            return {
                "status": "not_applicable",
                "comparison_mode": policy.get("comparison_mode"),
                "reason": "comparison_mode_not_shadow_replay",
            }
        baseline_strategy_version = str(policy.get("baseline_strategy_version") or DEFAULT_FRONTIER_STRATEGY.version)
        if baseline_strategy_version != DEFAULT_FRONTIER_STRATEGY.version:
            return {
                "status": "not_applicable",
                "comparison_mode": "shadow-replay",
                "baseline_strategy_version": baseline_strategy_version,
                "supported_baseline_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
                "reason": "unsupported_baseline_strategy_version",
            }

        evaluated: list[dict[str, object]] = []
        skipped = 0
        skipped_reasons: dict[str, int] = {}
        truncated_snapshots = 0
        total_decisions = len(decision_audits)
        for audit in decision_audits:
            decision_json = audit.decision_json if isinstance(getattr(audit, "decision_json", None), dict) else {}
            snapshot = decision_json.get("candidate_snapshot")
            if not isinstance(snapshot, dict):
                skipped += 1
                _increment_counter(skipped_reasons, "missing_candidate_snapshot")
                continue
            if self._candidate_snapshot_truncated(snapshot):
                truncated_snapshots += 1
            selected_url = self._decision_audit_selected_url(audit, decision_json)
            if selected_url is None:
                skipped += 1
                _increment_counter(skipped_reasons, "missing_selected_url")
                continue
            if not self._candidate_snapshot_url_fetchable(selected_url):
                skipped += 1
                _increment_counter(skipped_reasons, "non_fetchable_selected_url")
                continue
            items = snapshot.get("items")
            if not isinstance(items, list) or not items:
                skipped += 1
                _increment_counter(skipped_reasons, "empty_candidate_snapshot")
                continue
            if any(not isinstance(item, dict) for item in items):
                skipped += 1
                _increment_counter(skipped_reasons, "malformed_candidate_snapshot_items")
                continue
            candidates = [item for item in items if isinstance(item, dict)]
            if not candidates:
                skipped += 1
                _increment_counter(skipped_reasons, "empty_candidate_snapshot")
                continue

            baseline_selected = self._top_candidate_snapshot_item(
                candidates,
                ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
            )
            candidate_selected = self._top_candidate_snapshot_item(
                candidates,
                ranking_factors=candidate_descriptor.ranking_factors,
            )
            if baseline_selected is None or candidate_selected is None:
                skipped += 1
                _increment_counter(skipped_reasons, "no_selectable_candidate_snapshot_items")
                continue

            baseline_url = self._candidate_snapshot_item_url(baseline_selected)
            candidate_url = self._candidate_snapshot_item_url(candidate_selected)
            evaluated.append(
                {
                    "selected_url": selected_url,
                    "baseline_url": baseline_url,
                    "candidate_url": candidate_url,
                    "selected_url_key": self._candidate_snapshot_url_comparison_key(selected_url),
                    "baseline_url_key": self._candidate_snapshot_url_comparison_key(baseline_url),
                    "candidate_url_key": self._candidate_snapshot_url_comparison_key(candidate_url),
                    "baseline_score": self._candidate_snapshot_shadow_score(
                        baseline_selected,
                        ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
                    ),
                    "candidate_score": self._candidate_snapshot_shadow_score(
                        candidate_selected,
                        ranking_factors=candidate_descriptor.ranking_factors,
                    ),
                }
            )

        evaluated_decisions = len(evaluated)
        baseline_selected_url_changes = sum(
            1
            for item in evaluated
            if item["selected_url_key"] is not None and item["baseline_url_key"] != item["selected_url_key"]
        )
        candidate_selected_url_changes = sum(
            1
            for item in evaluated
            if item["selected_url_key"] is not None and item["candidate_url_key"] != item["selected_url_key"]
        )
        changed_decisions = sum(1 for item in evaluated if item["baseline_url_key"] != item["candidate_url_key"])
        unchanged_decisions = sum(1 for item in evaluated if item["baseline_url_key"] == item["candidate_url_key"])

        return {
            "status": "available" if evaluated else "insufficient_evidence",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": baseline_strategy_version,
            "candidate_strategy_version": candidate_descriptor.version,
            "source": "frontier_decision_audits.candidate_snapshot",
            "total_decisions": total_decisions,
            "evaluated_decisions": evaluated_decisions,
            "skipped_decisions": skipped,
            "replay_coverage_rate": _scorecard_rate(evaluated_decisions, total_decisions),
            "skipped_decision_rate": _scorecard_rate(skipped, total_decisions),
            "skipped_reasons": skipped_reasons,
            "truncated_snapshots": truncated_snapshots,
            "truncated_snapshot_rate": _scorecard_rate(truncated_snapshots, total_decisions),
            "baseline_selected_url_changes": baseline_selected_url_changes,
            "baseline_selected_url_change_rate": _scorecard_rate(baseline_selected_url_changes, evaluated_decisions),
            "candidate_selected_url_changes": candidate_selected_url_changes,
            "candidate_selected_url_change_rate": _scorecard_rate(candidate_selected_url_changes, evaluated_decisions),
            "changed_decisions": changed_decisions,
            "changed_decision_rate": _scorecard_rate(changed_decisions, evaluated_decisions),
            "unchanged_decisions": unchanged_decisions,
            "unchanged_decision_rate": _scorecard_rate(unchanged_decisions, evaluated_decisions),
            "mean_baseline_top_score": _scorecard_mean([int(item["baseline_score"]) for item in evaluated]),
            "mean_candidate_top_score": _scorecard_mean([int(item["candidate_score"]) for item in evaluated]),
            "mean_top_score_delta": _scorecard_mean(
                [int(item["candidate_score"]) - int(item["baseline_score"]) for item in evaluated]
            ),
            "limitations": [
                "bounded_candidate_snapshot_only",
                "no_full_candidate_set_replay",
                "no_fetch_side_effect_replay",
            ],
        }

    def _decision_audit_selected_url(self, audit: object, decision_json: dict[str, object]) -> str | None:
        selected = decision_json.get("selected")
        if isinstance(selected, dict):
            selected_url = selected.get("url")
            if isinstance(selected_url, str) and selected_url.strip():
                return selected_url.strip()
        selected_url = getattr(audit, "selected_url", None)
        return selected_url.strip() if isinstance(selected_url, str) and selected_url.strip() else None

    def _frontier_strategy_scorecard_decision_audits(
        self,
        db: Session,
        *,
        attempts: list[FrontierAttempt],
        decision_kind: str,
        limit: int,
    ) -> list[object]:
        if not _is_sqlalchemy_session(db):
            try:
                legacy_rows = db.query(FrontierDecisionAudit).order_by().limit(limit).all()
            except Exception:
                legacy_rows = []
            if legacy_rows:
                return list(legacy_rows)
        return self._frontier_attempt_decision_audits(attempts, decision_kind=decision_kind, limit=limit)

    def _top_candidate_snapshot_item(
        self,
        items: list[dict[str, object]],
        *,
        ranking_factors: tuple[str, ...],
    ) -> dict[str, object] | None:
        eligible_items = [item for item in items if self._candidate_snapshot_item_selectable(item)]
        if not eligible_items:
            return None
        return max(
            eligible_items,
            key=lambda item: (
                self._candidate_snapshot_ranking_key(item, ranking_factors=ranking_factors),
                -self._candidate_snapshot_item_tiebreaker(item),
            ),
        )

    def _candidate_snapshot_item_selectable(self, item: dict[str, object]) -> bool:
        url = self._candidate_snapshot_item_url(item)
        status = self._candidate_snapshot_item_status(item)
        suppression_hint = self._candidate_snapshot_item_suppression_hint(item)
        next_eligible_at = self._candidate_snapshot_item_next_eligible_at(item)
        eligible_by_domain = self._candidate_snapshot_item_eligible_by_domain(item)
        return (
            self._candidate_snapshot_url_fetchable(url)
            and status in {"queued", "retry", "revisit"}
            and suppression_hint is None
            and next_eligible_at is None
            and eligible_by_domain is not False
        )

    def _candidate_snapshot_item_url(self, item: dict[str, object]) -> str | None:
        raw = item.get("url")
        if not isinstance(raw, str):
            return None
        normalized = raw.strip()
        return normalized or None

    def _candidate_snapshot_url_fetchable(self, url: str | None) -> bool:
        if not isinstance(url, str) or not url.strip():
            return False
        try:
            parts = urlsplit(url.strip())
            hostname = parts.hostname
            _ = parts.port
        except ValueError:
            return False
        return parts.scheme in {"http", "https"} and bool(hostname)

    def _candidate_snapshot_url_comparison_key(self, url: str | None) -> str | None:
        if not isinstance(url, str) or not url.strip():
            return None
        normalized = url.strip()
        try:
            return canonical_frontier_key(normalized)
        except ValueError:
            return normalized

    def _candidate_snapshot_truncated(self, snapshot: dict[str, object]) -> bool:
        raw = snapshot.get("truncated")
        if raw is True:
            return True
        if isinstance(raw, str):
            return raw.strip().lower() == "true"
        return False

    def _candidate_snapshot_item_status(self, item: dict[str, object]) -> str:
        raw = item.get("status")
        return raw.strip().lower() if isinstance(raw, str) else ""

    def _candidate_snapshot_item_suppression_hint(self, item: dict[str, object]) -> object | None:
        raw = item.get("suppression_hint")
        if raw is False:
            return None
        if isinstance(raw, (int, float)) and raw == 0:
            return None
        if isinstance(raw, str):
            normalized = raw.strip()
            if normalized.lower() in {"false", "0"}:
                return None
            return normalized or None
        return raw

    def _candidate_snapshot_item_next_eligible_at(self, item: dict[str, object]) -> object | None:
        raw = item.get("next_eligible_at")
        if raw is False:
            return None
        if isinstance(raw, (int, float)) and raw == 0:
            return None
        if isinstance(raw, str):
            normalized = raw.strip()
            if normalized.lower() in {"false", "0"}:
                return None
            return normalized or None
        return raw

    def _candidate_snapshot_item_eligible_by_domain(self, item: dict[str, object]) -> bool | None:
        raw = item.get("eligible_by_domain")
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)) and raw == 0:
            return False
        if isinstance(raw, str):
            normalized = raw.strip().lower()
            if normalized in {"false", "0"}:
                return False
            if normalized == "true":
                return True
        return None

    def _candidate_snapshot_shadow_score(
        self,
        item: dict[str, object],
        *,
        ranking_factors: tuple[str, ...],
    ) -> int:
        score = 0
        status = self._candidate_snapshot_item_status(item)
        for factor in ranking_factors:
            if factor == "domain_eligibility":
                score += 0 if status != "blocked" else -1000
            elif factor == "suppression":
                score += -1000 if self._candidate_snapshot_item_suppression_hint(item) is not None else 0
            elif factor == "topic_score":
                score += self._candidate_snapshot_numeric_factor(item, "topic_hit_score")
            elif factor == "branch_yield_adjustment":
                score += self._candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
            elif factor == "uncertainty":
                score += self._candidate_snapshot_numeric_factor(item, "topic_uncertainty_score")
            elif factor == "path_priority":
                score += self._candidate_snapshot_numeric_factor(item, "suggested_priority")
            elif factor == "render_hint":
                score += 1 if item.get("should_render") is True else 0
        return score

    def _candidate_snapshot_ranking_key(
        self,
        item: dict[str, object],
        *,
        ranking_factors: tuple[str, ...],
    ) -> tuple[int, ...]:
        return tuple(
            self._candidate_snapshot_ranking_factor_value(item, factor, ranking_factors)
            for factor in ranking_factors
            if factor not in {"domain_eligibility", "suppression"}
        )

    def _candidate_snapshot_ranking_factor_value(
        self,
        item: dict[str, object],
        factor: str,
        ranking_factors: tuple[str, ...],
    ) -> int:
        if factor == "topic_score":
            score = self._candidate_snapshot_numeric_factor(item, "topic_hit_score")
            if "branch_yield_adjustment" in ranking_factors:
                score += self._candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
            return score
        if factor == "branch_yield_adjustment":
            if "topic_score" in ranking_factors:
                return 0
            return self._candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
        if factor == "uncertainty":
            return self._candidate_snapshot_numeric_factor(item, "topic_uncertainty_score")
        if factor == "path_priority":
            return self._candidate_snapshot_numeric_factor(item, "suggested_priority")
        if factor == "render_hint":
            return int(item.get("should_render") is True)
        return 0

    def _candidate_snapshot_numeric_factor(self, item: dict[str, object], key: str) -> int:
        raw = item.get(key)
        if isinstance(raw, bool):
            return 0
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float):
            return int(raw) if raw.is_integer() else 0
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return 0
        return _int_or_default(raw, 0)

    def _candidate_snapshot_item_tiebreaker(self, item: dict[str, object]) -> int:
        for key in ("frontier_id", "url_id"):
            value = self._candidate_snapshot_item_positive_int(item, key)
            if value is not None:
                return value
        return 0

    def _candidate_snapshot_item_positive_int(self, item: dict[str, object], key: str) -> int | None:
        raw = item.get(key)
        if isinstance(raw, bool) or raw is None:
            return None
        if isinstance(raw, float):
            return None
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return None
        try:
            parsed = int(raw)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def pause_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "paused"
        job.paused_at = datetime.now(UTC)
        db.commit()
        return job

    def resume_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "active"
        job.paused_at = None
        db.commit()
        return job

    def finish_crawl_job(
        self,
        db: Session,
        crawl_job_id: int,
        *,
        stop_reason: str | None = None,
    ) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "finished"
        job.finished_at = datetime.now(UTC)
        job.stop_reason = stop_reason
        db.commit()
        return job

    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
        _batch_size: int = 5000,
    ) -> list[RuntimeFrontierItem]:
        now = datetime.now(UTC)
        raw_rows = self._candidate_rows(db, batch_size=_batch_size, include_suppressed=include_suppressed)
        rows = [row for row in (self._normalize_frontier_row(raw_row) for raw_row in raw_rows) if row is not None]
        self._refresh_runtime_frontier_strategy(db)
        frontier_state_by_url_id = {
            row.frontier_state.url_id: row.frontier_state for row in rows if row.frontier_state is not None
        }
        attempt_info = self._recent_domain_attempt_info(rows, now=now)
        empty_attempt_info = _DomainAttemptInfo()
        scorer_version = self._active_topic_scorer_version(db)
        branch_yield_maps = self._branch_yield_maps(db, scorer_version=scorer_version)
        projected = [
            item
            for item in (
                self._build_projection(
                    row.url,
                    row.full_domain,
                    row.apex_domain,
                    frontier_state=row.frontier_state,
                    source_frontier_state=frontier_state_by_url_id.get(row.frontier_state.discovery_source_url_id)
                    if row.frontier_state is not None
                    else None,
                    now=now,
                    recent_domain_attempt_count=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).count_in_quota_window,
                    oldest_attempt_in_window=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).oldest_in_quota_window,
                    latest_attempt_in_window=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).latest_in_quota_window,
                    domain_attempted_at=attempt_info.get(row.apex_domain.id, empty_attempt_info).attempted_at,
                    branch_yield_maps=branch_yield_maps,
                    scorer_version=scorer_version,
                )
                for row in rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        projected.sort(key=self._projection_sort_key)
        projected = self._dedupe_projected_items(projected, include_suppressed=include_suppressed)
        return projected[:limit] if limit is not None else projected

    def project_frontier_page(
        self,
        db: Session,
        *,
        after_url_id: int | None = None,
        limit: int = 100,
        include_suppressed: bool = True,
        partition_count: int | None = None,
        include_locality_key: bool = False,
        include_ready_key: bool = False,
        ready_bucket_seconds: int = 300,
        worker_ids: list[str] | None = None,
        ring_version: str = "default",
        replica_count: int = 1,
    ) -> dict[str, object]:
        if limit < 1:
            raise ValueError("frontier page limit must be >= 1")
        if limit > 1000:
            raise ValueError("frontier page limit must be <= 1000")
        if after_url_id is not None and after_url_id < 0:
            raise ValueError("after_url_id must be >= 0")
        if partition_count is not None and partition_count < 1:
            raise ValueError("partition_count must be >= 1")
        if ready_bucket_seconds < 1:
            raise ValueError("ready_bucket_seconds must be >= 1")
        if replica_count < 1:
            raise ValueError("replica_count must be >= 1")
        normalized_worker_ids = (
            sorted({worker_id.strip() for worker_id in worker_ids if worker_id.strip()}) if worker_ids is not None else []
        )
        if worker_ids is not None and not normalized_worker_ids:
            raise ValueError("worker_ids must include at least one non-empty worker id")

        now = datetime.now(UTC)
        raw_rows = self._candidate_rows_paginated(
            db,
            batch_size=limit + 1,
            after_url_id=after_url_id,
            include_suppressed=include_suppressed,
        )
        rows = [row for row in (self._normalize_frontier_row(raw_row) for raw_row in raw_rows) if row is not None]
        page_rows = rows[:limit]
        self._refresh_runtime_frontier_strategy(db)
        frontier_state_by_url_id = {
            row.frontier_state.url_id: row.frontier_state for row in page_rows if row.frontier_state is not None
        }
        attempt_info = self._recent_domain_attempt_info(page_rows, now=now)
        empty_attempt_info = _DomainAttemptInfo()
        scorer_version = self._active_topic_scorer_version(db)
        branch_yield_maps = self._branch_yield_maps(db, scorer_version=scorer_version)
        projected = [
            item
            for item in (
                self._build_projection(
                    row.url,
                    row.full_domain,
                    row.apex_domain,
                    frontier_state=row.frontier_state,
                    source_frontier_state=frontier_state_by_url_id.get(row.frontier_state.discovery_source_url_id)
                    if row.frontier_state is not None
                    else None,
                    now=now,
                    recent_domain_attempt_count=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).count_in_quota_window,
                    oldest_attempt_in_window=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).oldest_in_quota_window,
                    latest_attempt_in_window=attempt_info.get(
                        row.apex_domain.id, empty_attempt_info
                    ).latest_in_quota_window,
                    domain_attempted_at=attempt_info.get(row.apex_domain.id, empty_attempt_info).attempted_at,
                    branch_yield_maps=branch_yield_maps,
                    scorer_version=scorer_version,
                )
                for row in page_rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        projected = self._dedupe_projected_items(projected, include_suppressed=include_suppressed)
        next_cursor = page_rows[-1].url.id if page_rows else after_url_id
        has_more = len(rows) > limit
        items = [self._serialize_decision_item(item) for item in projected]
        if partition_count is not None:
            for payload, item in zip(items, projected):
                payload["frontier_partition"] = frontier_host_partition(
                    item.url.original_url,
                    partition_count=partition_count,
                )
        if include_locality_key:
            for payload, item in zip(items, projected):
                payload["frontier_locality_key"] = mercator_host_locality_key(item.url.original_url)
        if include_ready_key:
            effective_partition_count = partition_count if partition_count is not None else 1024
            for payload, item in zip(items, projected):
                payload["frontier_ready_row_key"] = frontier_ready_row_key(
                    item.url.original_url,
                    url_id=int(item.url.id),
                    frontier_state_id=item.frontier_id,
                    next_eligible_at=item.next_eligible_at,
                    priority=int(item.hints.priority_hint),
                    status=str(item.status),
                    eligible_by_domain=bool(item.eligible_by_domain),
                    suppression_hint=item.hints.suppression_hint,
                    should_render=bool(item.hints.should_render_hint),
                    partition_count=effective_partition_count,
                    ready_bucket_seconds=ready_bucket_seconds,
                    projection_now=now,
                )
        if worker_ids is not None:
            for payload, item in zip(items, projected):
                payload["frontier_worker_assignment"] = frontier_worker_assignment(
                    item.url.original_url,
                    worker_ids=normalized_worker_ids,
                    ring_version=ring_version,
                    replica_count=replica_count,
                )
        worker_assignment = None
        if worker_ids is not None:
            worker_assignment = {
                "profile": "ubicrawler-inspired-frontier-worker-assignment-page-v1",
                "algorithm": "highest-random-weight",
                "ring_version": ring_version.strip() or "default",
                "replica_count": replica_count,
                "worker_count": len(normalized_worker_ids),
                "limitations": [
                    "diagnostic_assignment_only",
                    "not_live_selection_order",
                    "not_worker_lease",
                    "not_frontier_claim",
                ],
            }
        return {
            "profile": "frontera-inspired-keyset-frontier-page-v1",
            "source": "runtime_frontier_projection",
            "ordering": "url_id_keyset",
            "after_url_id": after_url_id,
            "limit": limit,
            "include_suppressed": include_suppressed,
            "partition_count": partition_count,
            "include_locality_key": include_locality_key,
            "include_ready_key": include_ready_key,
            "ready_bucket_seconds": ready_bucket_seconds,
            "worker_assignment": worker_assignment,
            "truncated": has_more,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "items": items,
            "limitations": [
                "url_id_order_not_priority_order",
                "bounded_page_only",
                "not_live_selection_order",
            ],
        }

    def sync_frontier_ready_queue_item(
        self,
        db: Session,
        item: RuntimeFrontierItem,
        *,
        partition_count: int = 1024,
        ready_bucket_seconds: int = 300,
        projection_now: datetime | None = None,
    ) -> FrontierReadyQueue:
        now = projection_now or datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        ready_key = frontier_ready_row_key(
            item.url.original_url,
            url_id=int(item.url.id),
            frontier_state_id=getattr(item.frontier_state, "id", None),
            next_eligible_at=item.next_eligible_at,
            priority=int(item.hints.priority_hint),
            status=str(item.status),
            eligible_by_domain=bool(item.eligible_by_domain),
            suppression_hint=item.hints.suppression_hint,
            should_render=bool(item.hints.should_render_hint),
            partition_count=partition_count,
            ready_bucket_seconds=ready_bucket_seconds,
            projection_now=now,
        )
        ready_at = item.next_eligible_at or now
        if ready_at.tzinfo is None:
            ready_at = ready_at.replace(tzinfo=UTC)
        row = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.url_id == int(item.url.id))
            .one_or_none()
        )
        if row is None:
            row = FrontierReadyQueue(url_id=int(item.url.id))
            db.add(row)

        topic_score_bucket = _ready_queue_topic_score_bucket(
            getattr(item, "topic_hit_score", 0)
        )
        branch_yield_score_int = _ready_queue_branch_yield_score(
            getattr(item, "branch_yield_score", None)
        )
        ready_key_with_evidence = dict(ready_key)
        ready_key_with_evidence["claim_ordering_evidence"] = {
            "profile": "frontier-ready-queue-topic-aware-claim-ordering-v1",
            "topic_score_bucket": topic_score_bucket,
            "branch_yield_score": branch_yield_score_int,
            "limitations": [
                "bucketed_topic_score_only",
                "not_runtime_recompute_at_claim",
                "not_replacement_for_priority_score",
            ],
        }

        row.topic_frontier_state_id = getattr(item.frontier_state, "id", None)
        row.apex_domain_id = int(item.apex_domain.id)
        row.full_domain_id = int(item.full_domain.id)
        row.shard_id = int(ready_key["partition_key"]["shard_id"])
        row.ready_bucket = int(ready_key["partition_key"]["ready_bucket"])
        row.ready_at = ready_at
        row.priority_desc = int(ready_key["clustering_key"]["priority_desc"])
        row.priority_score = int(item.hints.priority_hint)
        row.topic_score_bucket = topic_score_bucket
        row.branch_yield_score = branch_yield_score_int
        row.crawl_status = str(item.status)
        row.eligible_by_domain = bool(item.eligible_by_domain)
        row.suppression_hint = item.hints.suppression_hint
        row.should_render = bool(item.hints.should_render_hint)
        row.canonical_hash_prefix = str(ready_key["value_shape"]["url_digest64"])
        row.host_hash_prefix = str(ready_key["value_shape"]["host_hash64"])
        row.row_key_json = ready_key_with_evidence
        return row

    def sync_frontier_ready_queue(
        self,
        db: Session,
        *,
        limit: int = 500,
        partition_count: int = 1024,
        ready_bucket_seconds: int = 300,
        projection_now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if isinstance(partition_count, bool) or partition_count < 1:
            raise ValueError("partition_count must be >= 1")
        if isinstance(ready_bucket_seconds, bool) or ready_bucket_seconds < 1:
            raise ValueError("ready_bucket_seconds must be >= 1")
        now = projection_now or datetime.now(UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=False)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        status_counts: Counter[str] = Counter()
        ready_at_values: list[datetime] = []
        for item in projected:
            status_counts[str(item.status or "unknown")] += 1
            ready_at = item.next_eligible_at or now
            if ready_at.tzinfo is None:
                ready_at = ready_at.replace(tzinfo=UTC)
            ready_at_values.append(ready_at)
            self.sync_frontier_ready_queue_item(
                db,
                item,
                partition_count=partition_count,
                ready_bucket_seconds=ready_bucket_seconds,
                projection_now=now,
            )
        db.flush()
        return {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-sync-v1",
            "source": "runtime_frontier_projection",
            "limit": limit,
            "partition_count": partition_count,
            "ready_bucket_seconds": ready_bucket_seconds,
            "projection_limit": limit,
            "projected_count": len(projected),
            "projection_truncated": projection_truncated,
            "synced_count": len(projected),
            "status_counts": dict(sorted(status_counts.items())),
            "ready_at_min": min(ready_at_values).isoformat() if ready_at_values else None,
            "ready_at_max": max(ready_at_values).isoformat() if ready_at_values else None,
            "limitations": [
                "bounded_projection_sync_only",
                "not_live_claim_source",
                "not_worker_lease",
                "not_queue_delete_reconciliation",
            ],
        }

    def frontier_ready_queue_claim_preview(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        ready_at_lte = now or datetime.now(UTC)
        if ready_at_lte.tzinfo is None:
            ready_at_lte = ready_at_lte.replace(tzinfo=UTC)
        query = db.query(FrontierReadyQueue).filter(
            FrontierReadyQueue.ready_at <= ready_at_lte,
            FrontierReadyQueue.eligible_by_domain.is_(True),
            FrontierReadyQueue.suppression_hint.is_(None),
            FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
        )
        if shard_id is not None:
            query = query.filter(FrontierReadyQueue.shard_id == shard_id)
        claim_order_policy = _ready_queue_claim_order_policy(single_shard_scan=shard_id is not None)
        rows = (
            query.order_by(*_ready_queue_claim_ordering(single_shard_scan=shard_id is not None))
            .limit(limit + 1)
            .all()
        )
        returned_rows = rows[:limit]
        return {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-preview-v1",
            "source": "frontier_ready_queue",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": ready_at_lte.isoformat(),
            "ready_row_count": len(returned_rows),
            "preview_limit": limit,
            "preview_count": len(returned_rows),
            "preview_truncated": len(rows) > limit,
            "claim_order_policy": claim_order_policy,
            "items": [self._serialize_ready_queue_row(row) for row in returned_rows],
            "limitations": [
                "preview_only",
                "bounded_preview",
                "not_live_claim",
                "not_worker_lease",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_claim_pressure_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        self._validate_ready_queue_worker_claim_request(
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)
        worker_shard_filter_evidence = self._ready_queue_worker_shard_filter_evidence(
            db,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            explicit_shard_id=shard_id,
            now=profile_now,
        )
        effective_worker_shard_ids: list[int] | None = None
        if worker_shard_filter_evidence is not None:
            owned_shard_ids = worker_shard_filter_evidence.get("owned_shard_ids", [])
            effective_worker_shard_ids = [int(value) for value in owned_shard_ids]
            if shard_id is not None:
                effective_worker_shard_ids = [value for value in effective_worker_shard_ids if value == shard_id]
        single_shard_scan = shard_id is not None or (
            effective_worker_shard_ids is not None and len(effective_worker_shard_ids) == 1
        )
        claim_order_policy = _ready_queue_claim_order_policy(single_shard_scan=single_shard_scan)
        if effective_worker_shard_ids is not None and not effective_worker_shard_ids:
            payload = self._empty_ready_queue_claim_pressure_profile(
                limit=limit,
                shard_id=shard_id,
                now=profile_now,
                claim_order_policy=claim_order_policy,
            )
            payload["worker_shard_filter_evidence"] = worker_shard_filter_evidence
            return payload

        query = db.query(FrontierReadyQueue).filter(
            FrontierReadyQueue.ready_at <= profile_now,
            FrontierReadyQueue.eligible_by_domain.is_(True),
            FrontierReadyQueue.suppression_hint.is_(None),
            FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
        )
        if shard_id is not None:
            query = query.filter(FrontierReadyQueue.shard_id == shard_id)
        if effective_worker_shard_ids is not None:
            query = query.filter(FrontierReadyQueue.shard_id.in_(effective_worker_shard_ids))
        rows = (
            query.order_by(*_ready_queue_claim_ordering(single_shard_scan=single_shard_scan))
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        candidate_profiles = [
            self._ready_queue_claim_pressure_candidate_profile(
                db,
                ready_row=row,
                worker_id=worker_id,
                worker_lease_generation=worker_lease_generation,
                now=profile_now,
            )
            for row in sampled_rows
        ]
        claimability_counts = Counter(str(item["claimability"]) for item in candidate_profiles)
        reason_counts = Counter(str(item["reason"]) for item in candidate_profiles if item.get("reason") is not None)
        first_claimable_position = next(
            (
                index
                for index, item in enumerate(candidate_profiles, start=1)
                if item["claimability"] == "claimable"
            ),
            None,
        )
        payload = {
            "profile": "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1",
            "source": "frontier_ready_queue",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": profile_now.isoformat(),
            "sampled_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "claim_order_policy": claim_order_policy,
            "claimability_counts": dict(sorted(claimability_counts.items())),
            "reason_counts": dict(sorted(reason_counts.items())),
            "single_row_dequeue_readiness": {
                "profile": "solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1",
                "top_candidate_claimable": bool(candidate_profiles and candidate_profiles[0]["claimability"] == "claimable"),
                "claimable_within_sample": first_claimable_position is not None,
                "first_claimable_position": first_claimable_position,
                "would_single_row_dequeue_stall_on_top_candidate": bool(
                    candidate_profiles
                    and candidate_profiles[0]["claimability"] != "claimable"
                    and first_claimable_position is not None
                ),
                "bounded_scan_required_to_find_first_claimable": bool(
                    first_claimable_position is not None and first_claimable_position > 1
                ),
            },
            "candidate_profiles": candidate_profiles,
            "limitations": [
                "read_only_pressure_profile",
                "bounded_ready_rows_only",
                "not_live_claim",
                "not_row_lock",
                "not_queue_mutation",
                "not_single_sql_dequeue_update",
                "raw_urls_not_returned",
            ],
        }
        if worker_shard_filter_evidence is not None:
            payload["worker_shard_filter_evidence"] = worker_shard_filter_evidence
        return payload

    def frontier_ready_queue_single_sql_claim_plan(
        self,
        *,
        expected_ready_row_count: int = 50_000_000,
        expected_claims_per_second: int = 100_000,
        visibility_timeout_seconds: int = 300,
        average_claim_row_bytes: int = 256,
        shard_count: int = 4096,
        worker_count: int = 512,
    ) -> dict[str, object]:
        if isinstance(expected_ready_row_count, bool) or expected_ready_row_count < 1:
            raise ValueError("expected_ready_row_count must be >= 1")
        if isinstance(expected_claims_per_second, bool) or expected_claims_per_second < 1:
            raise ValueError("expected_claims_per_second must be >= 1")
        if isinstance(visibility_timeout_seconds, bool) or visibility_timeout_seconds < 1:
            raise ValueError("visibility_timeout_seconds must be >= 1")
        if isinstance(average_claim_row_bytes, bool) or average_claim_row_bytes < 1:
            raise ValueError("average_claim_row_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")
        if isinstance(worker_count, bool) or worker_count < 1:
            raise ValueError("worker_count must be >= 1")

        rows_per_shard = (expected_ready_row_count + shard_count - 1) // shard_count
        claims_per_second_per_shard = expected_claims_per_second / shard_count
        claims_per_second_per_worker = expected_claims_per_second / worker_count
        in_flight_visibility_rows = expected_claims_per_second * visibility_timeout_seconds
        in_flight_rows_per_shard = (in_flight_visibility_rows + shard_count - 1) // shard_count
        claim_state_bytes = in_flight_visibility_rows * average_claim_row_bytes

        return {
            "profile": "pgmq-inspired-ready-queue-single-sql-claim-plan-v1",
            "source": "frontier_runner.frontier_ready_queue_single_sql_claim_plan",
            "claim_model": "select_for_update_skip_locked_plus_update_returning_visibility_timeout",
            "expected_ready_row_count": expected_ready_row_count,
            "expected_claims_per_second": expected_claims_per_second,
            "visibility_timeout_seconds": visibility_timeout_seconds,
            "average_claim_row_bytes": average_claim_row_bytes,
            "estimated_ready_rows_per_shard": rows_per_shard,
            "estimated_claims_per_second_per_shard": round(claims_per_second_per_shard, 3),
            "worker_count": worker_count,
            "estimated_claims_per_second_per_worker": round(claims_per_second_per_worker, 3),
            "estimated_in_flight_visibility_row_count": in_flight_visibility_rows,
            "estimated_in_flight_visibility_rows_per_shard": in_flight_rows_per_shard,
            "estimated_claim_state_bytes": claim_state_bytes,
            "estimated_claim_state_gibibytes": round(claim_state_bytes / (1024**3), 3),
            "single_sql_claim_contract": {
                "reference_model": "pgmq_read_select_for_update_skip_locked_update_vt_returning",
                "candidate_selection": "claim_order_policy_then_select_for_update_skip_locked_limit_1",
                "mutation": "update_ready_row_to_claimed_and_set_visibility_timeout_in_same_statement",
                "returning_shape": [
                    "ready_queue_id",
                    "url_id",
                    "topic_frontier_state_id",
                    "apex_domain_id",
                    "shard_id",
                    "frontier_lease_id",
                    "frontier_attempt_id",
                    "claim_expires_at",
                ],
                "must_preserve_worker_claim_evidence": True,
                "must_preserve_host_budget_gate": True,
                "must_preserve_topic_claim_ordering": True,
            },
            "migration_requirements": [
                "add_or_reuse_claim_expires_at_visibility_column",
                "single_statement_candidate_lock_and_claim_update",
                "stale_projection_rejection_before_attempt_creation",
                "host_budget_capacity_check_before_returning_claim",
                "idempotent_result_commit_key_remains_frontier_lease_attempt_url",
                "manual_rollout_after_claim_pressure_profile_is_healthy",
            ],
            "current_runtime_mapping": {
                "current_claim_next": "bounded_scan_plus_locked_candidate_helper",
                "current_locking": "for_update_skip_locked_candidate_rows",
                "current_visibility_reclaim": "manual_expire_stale_leases_endpoint",
                "current_commit_boundary": "frontier_leases_attempts_and_result_commit_ledger",
            },
            "limitations": [
                "capacity_plan_only",
                "contract_plan_only",
                "not_pgmq_extension_install",
                "not_single_sql_claim_runtime",
                "not_ready_queue_migration",
                "not_visibility_timeout_column_migration",
                "not_background_reclaim_scheduler",
                "not_claim_order_change",
                "not_frontier_claim",
                "not_crawler_execution",
                "not_exactly_once_commit",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_ready_queue_worker_commit_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        attempt_limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if isinstance(attempt_limit, bool) or attempt_limit < 1:
            raise ValueError("attempt_limit must be >= 1")
        if attempt_limit > 1000:
            raise ValueError("attempt_limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")

        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)

        ready_query = db.query(FrontierReadyQueue).filter(FrontierReadyQueue.crawl_status == "claimed")
        if shard_id is not None:
            ready_query = ready_query.filter(FrontierReadyQueue.shard_id == shard_id)
        ready_rows = (
            ready_query.order_by(FrontierReadyQueue.ready_at.asc(), FrontierReadyQueue.id.asc())
            .limit(limit + 1)
            .all()
        )
        sampled_ready_rows = ready_rows[:limit]

        terminal_statuses = (
            "captured",
            "trial_captured",
            "failed",
            "trial_failed",
            "blocked_trial_quota",
            "expired",
        )
        attempt_rows = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.status.in_(terminal_statuses))
            .order_by(FrontierAttempt.finished_at.desc().nullslast(), FrontierAttempt.id.desc())
            .limit(attempt_limit + 1)
            .all()
        )
        sampled_attempts = attempt_rows[:attempt_limit]
        sampled_attempt_ids = [
            int(attempt.id)
            for attempt in sampled_attempts
            if getattr(attempt, "id", None) is not None
        ]
        ledger_rows = []
        if sampled_attempt_ids:
            ledger_rows = (
                db.query(FrontierResultCommit)
                .filter(FrontierResultCommit.frontier_attempt_id.in_(sampled_attempt_ids))
                .all()
            )
        ledger_attempt_ids = {
            int(row.frontier_attempt_id)
            for row in ledger_rows
            if getattr(row, "frontier_attempt_id", None) is not None
        }

        ready_profiles = [
            self._ready_queue_worker_commit_ready_row_profile(row, now=profile_now)
            for row in sampled_ready_rows
        ]
        attempt_profiles = [
            self._ready_queue_worker_commit_attempt_profile(
                attempt,
                ledger_attempt_ids=ledger_attempt_ids,
            )
            for attempt in sampled_attempts
        ]

        ready_counts = Counter()
        for item in ready_profiles:
            ready_counts["claimed_ready_rows"] += 1
            if item["has_worker_claim_evidence"]:
                ready_counts["worker_claim_evidence_rows"] += 1
            else:
                ready_counts["missing_worker_claim_evidence_rows"] += 1
            if item["has_frontier_lease_id"]:
                ready_counts["claim_frontier_lease_id_rows"] += 1
            if item["has_frontier_attempt_id"]:
                ready_counts["claim_frontier_attempt_id_rows"] += 1
            if item["claim_status"] != "claimed":
                ready_counts["non_claimed_claim_status_rows"] += 1

        attempt_counts = Counter()
        ledger_status_counts = Counter()
        attempt_status_counts = Counter(str(item["attempt_status"]) for item in attempt_profiles)
        for item in attempt_profiles:
            attempt_counts["terminal_attempts"] += 1
            if item["has_result_commit_evidence"]:
                attempt_counts["result_commit_evidence_attempts"] += 1
            else:
                attempt_counts["missing_result_commit_evidence_attempts"] += 1
            if item["has_commit_key"]:
                attempt_counts["commit_key_attempts"] += 1
            if item["has_ledger_status"]:
                attempt_counts["ledger_status_attempts"] += 1
                ledger_status_counts[str(item["ledger_status"])] += 1
            else:
                attempt_counts["missing_ledger_status_attempts"] += 1
            if item["has_frontier_result_commit_ledger_row"]:
                attempt_counts["frontier_result_commit_ledger_rows"] += 1

        claimed_row_count = int(ready_counts["claimed_ready_rows"])
        terminal_attempt_count = int(attempt_counts["terminal_attempts"])
        return {
            "profile": "sidekiq-temporal-inspired-frontier-worker-commit-profile-v1",
            "source": "frontier_ready_queue_and_frontier_attempts",
            "limit": limit,
            "attempt_limit": attempt_limit,
            "shard_id": shard_id,
            "sampled_at": profile_now.isoformat(),
            "claimed_ready_row_sample_count": len(sampled_ready_rows),
            "claimed_ready_row_sample_truncated": len(ready_rows) > limit,
            "terminal_attempt_sample_count": len(sampled_attempts),
            "terminal_attempt_sample_truncated": len(attempt_rows) > attempt_limit,
            "worker_claim_coverage": {
                **dict(sorted(ready_counts.items())),
                "worker_claim_evidence_rate": _safe_ratio(
                    ready_counts["worker_claim_evidence_rows"],
                    claimed_row_count,
                ),
                "claim_frontier_lease_id_rate": _safe_ratio(
                    ready_counts["claim_frontier_lease_id_rows"],
                    claimed_row_count,
                ),
                "claim_frontier_attempt_id_rate": _safe_ratio(
                    ready_counts["claim_frontier_attempt_id_rows"],
                    claimed_row_count,
                ),
                "worker_lease_policy_required": self.require_ready_queue_worker_lease,
            },
            "result_commit_coverage": {
                **dict(sorted(attempt_counts.items())),
                "attempt_status_counts": dict(sorted(attempt_status_counts.items())),
                "ledger_status_counts": dict(sorted(ledger_status_counts.items())),
                "result_commit_evidence_rate": _safe_ratio(
                    attempt_counts["result_commit_evidence_attempts"],
                    terminal_attempt_count,
                ),
                "ledger_status_rate": _safe_ratio(
                    attempt_counts["ledger_status_attempts"],
                    terminal_attempt_count,
                ),
                "frontier_result_commit_ledger_row_rate": _safe_ratio(
                    attempt_counts["frontier_result_commit_ledger_rows"],
                    terminal_attempt_count,
                ),
            },
            "idempotency_contract": {
                "reference_model": "sidekiq_at_least_once_idempotent_jobs",
                "current_commit_evidence": "frontier_result_commit",
                "ledger_table": "frontier_result_commits",
                "unique_constraint": "uq_frontier_result_commits_commit_key",
                "commit_key_scope": "frontier_lease_attempt_url",
                "worker_claim_source": "frontier_worker_leases",
                "retry_policy": "late_or_duplicate_worker_results_must_reuse_commit_key",
                "raw_worker_identity_returned": False,
                "raw_urls_returned": False,
            },
            "ready_queue_claim_profiles": ready_profiles,
            "terminal_attempt_profiles": attempt_profiles,
            "limitations": [
                "read_only_profile",
                "bounded_claimed_ready_rows_only",
                "bounded_recent_terminal_attempts_only",
                "not_live_claim",
                "not_worker_tick",
                "not_lease_renewal",
                "not_result_commit_writer",
                "not_exactly_once_commit",
                "raw_urls_not_returned",
                "raw_worker_identity_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def record_frontier_attempt_cold_export_manifest(
        self,
        db: Session,
        *,
        cutoff_before: datetime,
        limit: int = 1000,
        partition_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if cutoff_before.tzinfo is None:
            cutoff_before = cutoff_before.replace(tzinfo=UTC)
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 10000:
            raise ValueError("limit must be <= 10000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        terminal_statuses = (
            "captured",
            "trial_captured",
            "failed",
            "trial_failed",
            "blocked_trial_quota",
            "expired",
        )
        rows = (
            db.query(FrontierAttempt)
            .filter(
                FrontierAttempt.status.in_(terminal_statuses),
                FrontierAttempt.finished_at.is_not(None),
                FrontierAttempt.finished_at < cutoff_before,
            )
            .order_by(FrontierAttempt.finished_at.asc(), FrontierAttempt.id.asc())
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        finished_values = [
            value
            for value in (getattr(row, "finished_at", None) for row in sampled_rows)
            if isinstance(value, datetime)
        ]
        if finished_values:
            normalized_finished_values = [value.replace(tzinfo=UTC) if value.tzinfo is None else value for value in finished_values]
            min_finished_at = min(normalized_finished_values)
            max_finished_at = max(normalized_finished_values)
        else:
            min_finished_at = None
            max_finished_at = None
        if partition_key is None:
            partition_source = min_finished_at or cutoff_before
            partition_key = f"finished_day={partition_source.date().isoformat()}"
        attempt_ids = [int(row.id) for row in sampled_rows if getattr(row, "id", None) is not None]
        status_counts = Counter(str(getattr(row, "status", "unknown") or "unknown") for row in sampled_rows)
        crawl_job_counts = Counter(str(getattr(row, "crawl_job_id", "unknown") or "unknown") for row in sampled_rows)
        manifest_entries = []
        for row in sampled_rows:
            finished_at = getattr(row, "finished_at", None)
            if isinstance(finished_at, datetime) and finished_at.tzinfo is None:
                finished_at = finished_at.replace(tzinfo=UTC)
            url_id = getattr(row, "url_id", None)
            manifest_entries.append(
                {
                    "attempt_id": getattr(row, "id", None),
                    "url_id_hash_prefix": hashlib.sha256(str(url_id or "").encode("utf-8")).hexdigest()[:16],
                    "crawl_job_id": getattr(row, "crawl_job_id", None),
                    "status": str(getattr(row, "status", "unknown") or "unknown"),
                    "finished_at": finished_at.isoformat() if isinstance(finished_at, datetime) else None,
                    "frontier_lease_id_present": getattr(row, "frontier_lease_id", None) is not None,
                    "result_commit_evidence_present": isinstance(getattr(row, "result_json", None), dict)
                    and isinstance(getattr(row, "result_json", {}).get("frontier_result_commit"), dict),
                }
            )
        manifest = {
            "profile": "frontier-attempt-cold-export-manifest-v1",
            "source": "frontier_attempts",
            "partition_key": partition_key,
            "cutoff_before": cutoff_before.isoformat(),
            "attempt_count": len(sampled_rows),
            "attempt_sample_truncated": len(rows) > limit,
            "min_attempt_id": min(attempt_ids) if attempt_ids else None,
            "max_attempt_id": max(attempt_ids) if attempt_ids else None,
            "min_finished_at": min_finished_at.isoformat() if min_finished_at else None,
            "max_finished_at": max_finished_at.isoformat() if max_finished_at else None,
            "status_counts": dict(sorted(status_counts.items())),
            "crawl_job_counts": dict(sorted(crawl_job_counts.items())),
            "entries": manifest_entries,
            "storage_contract": {
                "target_layout": "cold_columnar_exports",
                "suggested_format": "parquet_or_iceberg",
                "partition_key": "attempt_finished_day_plus_optional_operator_partition",
                "raw_urls_returned": False,
                "payload_bytes_read": False,
            },
        }
        manifest_digest_prefix = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()[:16]
        export_key = f"frontier-attempts-cold-export/{partition_key}/{manifest_digest_prefix}"
        if _is_sqlalchemy_session(db):
            return {
                "profile": "frontier-attempt-cold-export-manifest-record-v1",
                "source": "frontier_attempts",
                "ledger_table": None,
                "removed_table": "frontier_attempt_cold_export_manifests",
                "ledger_status": "not_persisted_removed_ledger",
                "removed_ledger_table_query": False,
                "frontier_attempt_cold_export_manifest_id": None,
                "export_key": export_key,
                "partition_key": partition_key,
                "cutoff_before": cutoff_before.isoformat(),
                "recorded_at": record_now.isoformat(),
                "attempt_count": len(sampled_rows),
                "attempt_sample_truncated": len(rows) > limit,
                "manifest_digest_prefix": manifest_digest_prefix,
                "source_watermark_finished_at": max_finished_at.isoformat() if max_finished_at else None,
                "manifest": manifest,
                "execution_policy": {
                    "metadata_only": True,
                    "bounded_terminal_attempt_scan": True,
                    "removed_ledger_table_query": False,
                    "payload_bytes_read": False,
                    "raw_urls_returned": False,
                    "hot_row_delete": False,
                },
                "limitations": [
                    "bounded_frontier_attempt_cold_export_manifest",
                    "metadata_only_terminal_attempt_scan",
                    "frontier_attempt_cold_export_manifest_ledger_removed",
                    "not_persisted_manifest_ledger",
                    "not_parquet_writer",
                    "not_iceberg_commit",
                    "not_hot_row_delete",
                    "not_retention_enforcement",
                    "not_full_attempt_history_export",
                    "raw_urls_not_returned",
                    "payload_bytes_not_read",
                ],
            }
        existing = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.export_key == export_key)
            .one_or_none()
        )
        if isinstance(existing, FrontierAttemptColdExportManifest):
            ledger_status = "already_recorded"
            ledger_row = existing
        else:
            ledger_row = FrontierAttemptColdExportManifest(
                export_key=export_key,
                partition_key=partition_key,
                status="manifest_recorded",
                attempt_count=len(sampled_rows),
                min_attempt_id=min(attempt_ids) if attempt_ids else None,
                max_attempt_id=max(attempt_ids) if attempt_ids else None,
                min_finished_at=min_finished_at,
                max_finished_at=max_finished_at,
                cutoff_before=cutoff_before,
                source_watermark_finished_at=max_finished_at,
                manifest_digest_prefix=manifest_digest_prefix,
                manifest_json=manifest,
            )
            db.add(ledger_row)
            db.commit()
            ledger_status = "inserted"
        return {
            "profile": "frontier-attempt-cold-export-manifest-record-v1",
            "source": "frontier_attempts",
            "ledger_table": "frontier_attempt_cold_export_manifests",
            "ledger_status": ledger_status,
            "frontier_attempt_cold_export_manifest_id": getattr(ledger_row, "id", None),
            "export_key": export_key,
            "partition_key": partition_key,
            "cutoff_before": cutoff_before.isoformat(),
            "recorded_at": record_now.isoformat(),
            "attempt_count": len(sampled_rows),
            "attempt_sample_truncated": len(rows) > limit,
            "manifest_digest_prefix": manifest_digest_prefix,
            "source_watermark_finished_at": max_finished_at.isoformat() if max_finished_at else None,
            "manifest": manifest,
            "execution_policy": {
                "metadata_only": True,
                "bounded_terminal_attempt_scan": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_frontier_attempt_cold_export_manifest",
                "metadata_only_terminal_attempt_scan",
                "not_parquet_writer",
                "not_iceberg_commit",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "not_full_attempt_history_export",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def export_frontier_attempt_cold_export_artifact(
        self,
        db: Session,
        *,
        manifest_id: int | None = None,
        export_key: str | None = None,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Write a compact cold-export artifact for an existing attempt manifest ledger row."""

        if manifest_id is None and not export_key:
            raise ValueError("manifest_id or export_key is required")
        if manifest_id is not None and (isinstance(manifest_id, bool) or manifest_id < 1):
            raise ValueError("manifest_id must be >= 1")
        if export_key is not None and not str(export_key).strip():
            raise ValueError("export_key must be non-empty")
        if _is_sqlalchemy_session(db):
            raise ValueError("frontier attempt cold export manifest ledger table has been removed")
        query = db.query(FrontierAttemptColdExportManifest)
        if manifest_id is not None:
            query = query.filter(FrontierAttemptColdExportManifest.id == manifest_id)
        if export_key is not None:
            query = query.filter(FrontierAttemptColdExportManifest.export_key == str(export_key).strip())
        row = query.one_or_none()
        if not isinstance(row, FrontierAttemptColdExportManifest):
            raise ValueError("frontier attempt cold export manifest not found")

        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        manifest_json = dict(getattr(row, "manifest_json", None) or {})
        existing_artifact = manifest_json.get("cold_export_artifact")
        if isinstance(existing_artifact, dict) and existing_artifact.get("storage_key_hash_prefix"):
            public_existing_artifact = self._public_frontier_attempt_cold_export_artifact(existing_artifact)
            return {
                "profile": "frontier-attempt-cold-export-artifact-write-v1",
                "source": "frontier_attempt_cold_export_manifests",
                "ledger_status": "already_exported",
                "frontier_attempt_cold_export_manifest_id": row.id,
                "export_key": row.export_key,
                "partition_key": row.partition_key,
                "manifest_digest_prefix": row.manifest_digest_prefix,
                "cold_export_artifact": public_existing_artifact,
                "recorded_at": record_now.isoformat(),
                "execution_policy": {
                    "metadata_only": True,
                    "payload_bytes_read": False,
                    "raw_urls_returned": False,
                    "hot_row_delete": False,
                },
                "limitations": [
                    "compact_jsonl_gzip_cold_export_artifact",
                    "not_parquet_writer",
                    "not_iceberg_commit",
                    "not_hot_row_delete",
                    "not_retention_enforcement",
                    "raw_urls_not_returned",
                    "payload_bytes_not_read",
                ],
            }

        manifest = manifest_json if isinstance(manifest_json, dict) else {}
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            entries = []
        lines: list[dict[str, object]] = [
            {
                "record_type": "manifest_header",
                "profile": "frontier-attempt-cold-export-artifact-v1",
                "source": "frontier_attempts",
                "ledger_id": row.id,
                "export_key": row.export_key,
                "partition_key": row.partition_key,
                "cutoff_before": row.cutoff_before.isoformat() if row.cutoff_before else None,
                "source_watermark_finished_at": (
                    row.source_watermark_finished_at.isoformat() if row.source_watermark_finished_at else None
                ),
                "attempt_count": row.attempt_count,
                "manifest_digest_prefix": row.manifest_digest_prefix,
                "raw_urls_returned": False,
                "payload_bytes_read": False,
            }
        ]
        for entry in entries:
            if isinstance(entry, dict):
                lines.append({"record_type": "attempt_entry", **entry})
        lines.append(
            {
                "record_type": "manifest_footer",
                "entry_count": len(entries),
                "status_counts": manifest.get("status_counts", {}),
                "crawl_job_counts": manifest.get("crawl_job_counts", {}),
            }
        )
        payload = (
            "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines) + "\n"
        ).encode("utf-8")
        import gzip

        compressed_payload = gzip.compress(payload)
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        safe_partition_key = re.sub(r"[^A-Za-z0-9_.=-]+", "_", str(row.partition_key or "unpartitioned")).strip("_")
        if not safe_partition_key:
            safe_partition_key = "unpartitioned"
        object_key = (
            "frontier-attempt-cold-exports/"
            f"{safe_partition_key}/{row.manifest_digest_prefix}.jsonl.gz"
        )
        stored = storage_client.put_bytes(
            object_key,
            compressed_payload,
            content_type="application/gzip",
        )
        stored_key = str(getattr(stored, "storage_key", object_key) or object_key)
        stored_hash = str(
            getattr(stored, "content_hash", hashlib.sha256(compressed_payload).hexdigest())
            or hashlib.sha256(compressed_payload).hexdigest()
        )
        stored_size = int(getattr(stored, "size_bytes", len(compressed_payload)) or len(compressed_payload))
        artifact = {
            "profile": "frontier-attempt-cold-export-artifact-v1",
            "format": "jsonl_gzip",
            "content_type": "application/gzip",
            "storage_backend": type(storage_client).__name__,
            "storage_key": stored_key,
            "storage_key_hash_prefix": hashlib.sha256(stored_key.encode("utf-8")).hexdigest()[:16],
            "content_hash": stored_hash,
            "size_bytes": stored_size,
            "line_count": len(lines),
            "entry_count": len(entries),
            "raw_urls_returned": False,
            "payload_bytes_read": False,
        }
        manifest_json["cold_export_artifact"] = artifact
        manifest_json["cold_export_artifact_recorded_at"] = record_now.isoformat()
        row.manifest_json = manifest_json
        row.status = "artifact_exported"
        db.commit()
        public_artifact = self._public_frontier_attempt_cold_export_artifact(artifact)
        return {
            "profile": "frontier-attempt-cold-export-artifact-write-v1",
            "source": "frontier_attempt_cold_export_manifests",
            "ledger_status": "artifact_exported",
            "frontier_attempt_cold_export_manifest_id": row.id,
            "export_key": row.export_key,
            "partition_key": row.partition_key,
            "manifest_digest_prefix": row.manifest_digest_prefix,
            "recorded_at": record_now.isoformat(),
            "cold_export_artifact": public_artifact,
            "execution_policy": {
                "metadata_only": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "compact_jsonl_gzip_cold_export_artifact",
                "not_parquet_writer",
                "not_iceberg_commit",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    @staticmethod
    def _public_frontier_attempt_cold_export_artifact(artifact: dict[str, object]) -> dict[str, object]:
        return {key: value for key, value in artifact.items() if key != "storage_key"}

    def export_frontier_attempt_full_fidelity_cold_export_artifact(
        self,
        db: Session,
        *,
        manifest_id: int | None = None,
        export_key: str | None = None,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Write a full-fidelity JSONL artifact for hot frontier_attempt rows before deletion."""

        if manifest_id is None and not export_key:
            raise ValueError("manifest_id or export_key is required")
        if manifest_id is not None and (isinstance(manifest_id, bool) or manifest_id < 1):
            raise ValueError("manifest_id must be >= 1")
        if export_key is not None and not str(export_key).strip():
            raise ValueError("export_key must be non-empty")
        if _is_sqlalchemy_session(db):
            raise ValueError("frontier attempt cold export manifest ledger table has been removed")
        query = db.query(FrontierAttemptColdExportManifest)
        if manifest_id is not None:
            query = query.filter(FrontierAttemptColdExportManifest.id == manifest_id)
        if export_key is not None:
            query = query.filter(FrontierAttemptColdExportManifest.export_key == str(export_key).strip())
        row = query.one_or_none()
        if not isinstance(row, FrontierAttemptColdExportManifest):
            raise ValueError("frontier attempt cold export manifest not found")
        if row.status not in {"artifact_verified", "hot_delete_candidate_blocked"}:
            raise ValueError("frontier attempt cold export manifest must be artifact_verified before full fidelity export")

        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        manifest_json = dict(getattr(row, "manifest_json", None) or {})
        existing_artifact = manifest_json.get("full_fidelity_cold_export_artifact")
        if isinstance(existing_artifact, dict) and existing_artifact.get("storage_key_hash_prefix"):
            return {
                "profile": "frontier-attempt-full-fidelity-cold-export-artifact-write-v1",
                "source": "frontier_attempt_cold_export_manifests_and_frontier_attempts",
                "ledger_status": "already_exported",
                "frontier_attempt_cold_export_manifest_id": row.id,
                "export_key": row.export_key,
                "partition_key": row.partition_key,
                "manifest_digest_prefix": row.manifest_digest_prefix,
                "full_fidelity_cold_export_artifact": self._public_frontier_attempt_cold_export_artifact(existing_artifact),
                "recorded_at": record_now.isoformat(),
                "execution_policy": {
                    "hot_attempt_rows_read": False,
                    "payload_bytes_read": False,
                    "raw_storage_keys_returned": False,
                    "raw_urls_returned": False,
                    "hot_row_delete": False,
                },
                "limitations": [
                    "jsonl_gzip_full_fidelity_attempt_artifact",
                    "not_parquet_writer",
                    "not_iceberg_commit",
                    "not_hot_row_delete",
                    "not_retention_scheduler",
                    "raw_storage_keys_not_returned",
                    "raw_urls_not_returned",
                    "payload_bytes_not_read",
                ],
            }

        entries = manifest_json.get("entries")
        if not isinstance(entries, list):
            entries = []
        expected_by_id: dict[int, str] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            attempt_id = entry.get("attempt_id")
            if isinstance(attempt_id, bool) or not isinstance(attempt_id, int):
                continue
            expected_by_id[int(attempt_id)] = str(entry.get("status") or "unknown")
        attempt_ids = sorted(expected_by_id)
        attempts: list[FrontierAttempt] = []
        if attempt_ids:
            attempts = (
                db.query(FrontierAttempt)
                .filter(FrontierAttempt.id.in_(attempt_ids))
                .all()
            )
        attempts_by_id = {
            int(attempt.id): attempt
            for attempt in attempts
            if getattr(attempt, "id", None) is not None
        }
        missing_count = max(len(attempt_ids) - len(attempts_by_id), 0)
        status_mismatch_count = 0
        for attempt_id, expected_status in expected_by_id.items():
            attempt = attempts_by_id.get(attempt_id)
            if attempt is None:
                continue
            actual_status = str(getattr(attempt, "status", "unknown") or "unknown")
            if actual_status != expected_status:
                status_mismatch_count += 1
        if missing_count:
            raise ValueError("frontier attempt hot rows missing for full fidelity export")
        if status_mismatch_count:
            raise ValueError("frontier attempt hot row status mismatch for full fidelity export")

        def _dt(value: object) -> str | None:
            if isinstance(value, datetime):
                return value.isoformat()
            return None

        full_attempt_rows = []
        for attempt_id in attempt_ids:
            attempt = attempts_by_id[attempt_id]
            full_attempt_rows.append(
                {
                    "record_type": "frontier_attempt_full_row",
                    "profile": "frontier-attempt-full-fidelity-cold-export-row-v1",
                    "id": attempt.id,
                    "crawl_job_id": attempt.crawl_job_id,
                    "url_id": attempt.url_id,
                    "topic_frontier_state_id": attempt.topic_frontier_state_id,
                    "frontier_lease_id": attempt.frontier_lease_id,
                    "status": attempt.status,
                    "selected_priority": attempt.selected_priority,
                    "selected_topic_score": attempt.selected_topic_score,
                    "selected_uncertainty_score": attempt.selected_uncertainty_score,
                    "selected_frontier_status": attempt.selected_frontier_status,
                    "decision_reason": attempt.decision_reason,
                    "host_budget_snapshot_json": attempt.host_budget_snapshot_json,
                    "result_json": attempt.result_json,
                    "error_kind": attempt.error_kind,
                    "error_message": attempt.error_message,
                    "started_at": _dt(attempt.started_at),
                    "finished_at": _dt(attempt.finished_at),
                    "raw_url_persisted": False,
                }
            )
        lines: list[dict[str, object]] = [
            {
                "record_type": "full_fidelity_manifest_header",
                "profile": "frontier-attempt-full-fidelity-cold-export-artifact-v1",
                "source": "frontier_attempts",
                "ledger_id": row.id,
                "export_key": row.export_key,
                "partition_key": row.partition_key,
                "manifest_digest_prefix": row.manifest_digest_prefix,
                "attempt_count": len(full_attempt_rows),
                "raw_urls_returned": False,
                "payload_bytes_read": False,
            },
            *full_attempt_rows,
            {
                "record_type": "full_fidelity_manifest_footer",
                "entry_count": len(full_attempt_rows),
                "full_fidelity_columns": [
                    "id",
                    "crawl_job_id",
                    "url_id",
                    "topic_frontier_state_id",
                    "frontier_lease_id",
                    "status",
                    "selected_priority",
                    "selected_topic_score",
                    "selected_uncertainty_score",
                    "selected_frontier_status",
                    "decision_reason",
                    "host_budget_snapshot_json",
                    "result_json",
                    "error_kind",
                    "error_message",
                    "started_at",
                    "finished_at",
                ],
            },
        ]
        payload = (
            "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines) + "\n"
        ).encode("utf-8")
        import gzip

        compressed_payload = gzip.compress(payload)
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        safe_partition_key = re.sub(r"[^A-Za-z0-9_.=-]+", "_", str(row.partition_key or "unpartitioned")).strip("_")
        if not safe_partition_key:
            safe_partition_key = "unpartitioned"
        object_key = (
            "frontier-attempt-full-fidelity-cold-exports/"
            f"{safe_partition_key}/{row.manifest_digest_prefix}.jsonl.gz"
        )
        stored = storage_client.put_bytes(
            object_key,
            compressed_payload,
            content_type="application/gzip",
        )
        stored_key = str(getattr(stored, "storage_key", object_key) or object_key)
        stored_hash = str(
            getattr(stored, "content_hash", hashlib.sha256(compressed_payload).hexdigest())
            or hashlib.sha256(compressed_payload).hexdigest()
        )
        stored_size = int(getattr(stored, "size_bytes", len(compressed_payload)) or len(compressed_payload))
        artifact = {
            "profile": "frontier-attempt-full-fidelity-cold-export-artifact-v1",
            "format": "jsonl_gzip",
            "content_type": "application/gzip",
            "storage_backend": type(storage_client).__name__,
            "storage_key": stored_key,
            "storage_key_hash_prefix": hashlib.sha256(stored_key.encode("utf-8")).hexdigest()[:16],
            "content_hash": stored_hash,
            "size_bytes": stored_size,
            "line_count": len(lines),
            "entry_count": len(full_attempt_rows),
            "full_fidelity_columns": lines[-1]["full_fidelity_columns"],
            "raw_urls_returned": False,
            "payload_bytes_read": False,
        }
        manifest_json["full_fidelity_cold_export_artifact"] = artifact
        manifest_json["full_fidelity_cold_export_artifact_recorded_at"] = record_now.isoformat()
        row.manifest_json = manifest_json
        row.status = "full_fidelity_artifact_exported"
        db.commit()
        return {
            "profile": "frontier-attempt-full-fidelity-cold-export-artifact-write-v1",
            "source": "frontier_attempt_cold_export_manifests_and_frontier_attempts",
            "ledger_status": "full_fidelity_artifact_exported",
            "frontier_attempt_cold_export_manifest_id": row.id,
            "export_key": row.export_key,
            "partition_key": row.partition_key,
            "manifest_digest_prefix": row.manifest_digest_prefix,
            "recorded_at": record_now.isoformat(),
            "full_fidelity_cold_export_artifact": self._public_frontier_attempt_cold_export_artifact(artifact),
            "execution_policy": {
                "hot_attempt_rows_read": True,
                "payload_bytes_read": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "jsonl_gzip_full_fidelity_attempt_artifact",
                "not_parquet_writer",
                "not_iceberg_commit",
                "not_hot_row_delete",
                "not_retention_scheduler",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def export_pending_frontier_attempt_cold_export_artifacts(
        self,
        db: Session,
        *,
        limit: int = 10,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Write cold-export artifacts for a bounded batch of recorded manifest rows."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-cold-export-artifact-batch-write-v1",
                limit_key="requested_limit",
                limit=limit,
                now=record_now,
            )
            payload.update(
                {
                    "exported_manifest_count": 0,
                    "already_exported_manifest_count": 0,
                    "ledger_status_counts": {"skipped_removed_ledger": 1},
                    "artifact_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.status == "manifest_recorded")
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit)
            .all()
        )
        export_results = []
        for row in rows:
            export_results.append(
                self.export_frontier_attempt_cold_export_artifact(
                    db,
                    manifest_id=int(row.id),
                    storage=storage,
                    now=record_now,
                )
            )
        status_counts = Counter(str(result.get("ledger_status", "unknown")) for result in export_results)
        return {
            "profile": "frontier-attempt-cold-export-artifact-batch-write-v1",
            "source": "frontier_attempt_cold_export_manifests",
            "requested_limit": limit,
            "selected_manifest_count": len(rows),
            "exported_manifest_count": sum(
                1 for result in export_results if result.get("ledger_status") == "artifact_exported"
            ),
            "already_exported_manifest_count": sum(
                1 for result in export_results if result.get("ledger_status") == "already_exported"
            ),
            "ledger_status_counts": dict(sorted(status_counts.items())),
            "recorded_at": record_now.isoformat(),
            "artifact_profiles": [
                {
                    "frontier_attempt_cold_export_manifest_id": result.get(
                        "frontier_attempt_cold_export_manifest_id"
                    ),
                    "ledger_status": result.get("ledger_status"),
                    "partition_key": result.get("partition_key"),
                    "manifest_digest_prefix": result.get("manifest_digest_prefix"),
                    "cold_export_artifact": result.get("cold_export_artifact"),
                }
                for result in export_results
            ],
            "execution_policy": {
                "bounded_pending_manifest_scan": True,
                "metadata_only": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_pending_frontier_attempt_cold_export_artifacts",
                "compact_jsonl_gzip_cold_export_artifact",
                "not_parquet_writer",
                "not_iceberg_commit",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def frontier_attempt_cold_export_artifact_fixity_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify bounded cold-export artifact object fixity from internal ledger pointers."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-cold-export-artifact-fixity-profile-v1",
                limit_key="sample_limit",
                limit=limit,
            )
            payload.update(
                {
                    "sampled_artifact_count": 0,
                    "sample_truncated": False,
                    "verification_status_counts": {"skipped_removed_ledger": 1},
                    "verification_error_kind_counts": {},
                    "payload_bytes_read_total": 0,
                    "artifact_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(
                FrontierAttemptColdExportManifest.status.in_(
                    ("artifact_exported", "artifact_verified", "artifact_fixity_failed")
                )
            )
            .order_by(FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(), FrontierAttemptColdExportManifest.id.asc())
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        artifact_profiles: list[dict[str, object]] = []
        status_counts: Counter[str] = Counter()
        error_kind_counts: Counter[str] = Counter()
        bytes_read_total = 0
        for row in sampled_rows:
            manifest_json = getattr(row, "manifest_json", None)
            artifact = manifest_json.get("cold_export_artifact") if isinstance(manifest_json, dict) else None
            if not isinstance(artifact, dict):
                artifact = {}
            storage_key = str(artifact.get("storage_key") or "")
            expected_hash = str(artifact.get("content_hash") or "")
            expected_size = artifact.get("size_bytes")
            storage_key_hash_prefix = str(
                artifact.get("storage_key_hash_prefix")
                or hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
            )
            verification_status = "missing_storage_key"
            error_kind: str | None = "missing_storage_key"
            actual_hash_prefix: str | None = None
            actual_size_bucket: str | None = None
            bytes_read = 0
            if storage_key:
                try:
                    payload = storage_client.get_bytes(storage_key)
                except FileNotFoundError:
                    verification_status = "missing_object"
                    error_kind = "missing_object"
                except Exception as exc:  # pragma: no cover - exact backend errors vary
                    verification_status = "read_error"
                    error_kind = type(exc).__name__
                else:
                    bytes_read = len(payload)
                    bytes_read_total += bytes_read
                    actual_hash = hashlib.sha256(payload).hexdigest()
                    actual_hash_prefix = actual_hash[:16]
                    actual_size_bucket = _bucket_count(bytes_read)
                    if expected_hash and actual_hash != expected_hash:
                        verification_status = "digest_mismatch"
                        error_kind = "digest_mismatch"
                    elif isinstance(expected_size, int) and expected_size >= 0 and bytes_read != expected_size:
                        verification_status = "size_mismatch"
                        error_kind = "size_mismatch"
                    else:
                        verification_status = "verified"
                        error_kind = None
            status_counts[verification_status] += 1
            if error_kind:
                error_kind_counts[error_kind] += 1
            artifact_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "storage_key_hash_prefix": storage_key_hash_prefix or None,
                    "expected_content_hash_prefix": expected_hash[:16] if expected_hash else None,
                    "actual_content_hash_prefix": actual_hash_prefix,
                    "expected_size_bucket": _bucket_count(expected_size) if isinstance(expected_size, int) else None,
                    "actual_size_bucket": actual_size_bucket,
                    "verification_status": verification_status,
                    "error_kind": error_kind,
                    "bytes_read": bytes_read,
                }
            )
        return {
            "profile": "frontier-attempt-cold-export-artifact-fixity-profile-v1",
            "source": "frontier_attempt_cold_export_manifests",
            "sample_limit": limit,
            "sampled_artifact_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "verification_status_counts": dict(sorted(status_counts.items())),
            "verification_error_kind_counts": dict(sorted(error_kind_counts.items())),
            "payload_bytes_read_total": bytes_read_total,
            "artifact_profiles": artifact_profiles,
            "execution_policy": {
                "bounded_artifact_scan": True,
                "payload_bytes_read": True,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_frontier_attempt_cold_export_artifact_fixity",
                "payload_bytes_read",
                "not_parquet_footer_validation",
                "not_iceberg_snapshot_validation",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_frontier_attempt_cold_export_artifact_fixity(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Verify cold-export artifacts and persist compact fixity evidence to the manifest ledger."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-cold-export-artifact-fixity-record-batch-v1",
                limit_key="requested_limit",
                limit=limit,
                now=record_now,
            )
            payload.update(
                {
                    "selected_artifact_count": 0,
                    "verification_status_counts": {"skipped_removed_ledger": 1},
                    "verified_artifact_count": 0,
                    "failed_artifact_count": 0,
                    "payload_bytes_read_total": 0,
                    "artifact_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(
                FrontierAttemptColdExportManifest.status.in_(
                    ("artifact_exported", "artifact_fixity_failed")
                )
            )
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        artifact_profiles: list[dict[str, object]] = []
        status_counts: Counter[str] = Counter()
        bytes_read_total = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            artifact = manifest_json.get("cold_export_artifact")
            if not isinstance(artifact, dict):
                artifact = {}
            storage_key = str(artifact.get("storage_key") or "")
            expected_hash = str(artifact.get("content_hash") or "")
            expected_size = artifact.get("size_bytes")
            storage_key_hash_prefix = str(
                artifact.get("storage_key_hash_prefix")
                or hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
            )
            verification_status = "missing_storage_key"
            error_kind: str | None = "missing_storage_key"
            actual_hash_prefix: str | None = None
            actual_size_bucket: str | None = None
            bytes_read = 0
            if storage_key:
                try:
                    payload = storage_client.get_bytes(storage_key)
                except FileNotFoundError:
                    verification_status = "missing_object"
                    error_kind = "missing_object"
                except Exception as exc:  # pragma: no cover - backend-specific failures
                    verification_status = "read_error"
                    error_kind = type(exc).__name__
                else:
                    bytes_read = len(payload)
                    bytes_read_total += bytes_read
                    actual_hash = hashlib.sha256(payload).hexdigest()
                    actual_hash_prefix = actual_hash[:16]
                    actual_size_bucket = _bucket_count(bytes_read)
                    if expected_hash and actual_hash != expected_hash:
                        verification_status = "digest_mismatch"
                        error_kind = "digest_mismatch"
                    elif isinstance(expected_size, int) and expected_size >= 0 and bytes_read != expected_size:
                        verification_status = "size_mismatch"
                        error_kind = "size_mismatch"
                    else:
                        verification_status = "verified"
                        error_kind = None
            status_counts[verification_status] += 1
            fixity_summary = {
                "profile": "frontier-attempt-cold-export-artifact-fixity-record-v1",
                "verified_at": record_now.isoformat(),
                "verification_status": verification_status,
                "error_kind": error_kind,
                "storage_key_hash_prefix": storage_key_hash_prefix or None,
                "expected_content_hash_prefix": expected_hash[:16] if expected_hash else None,
                "actual_content_hash_prefix": actual_hash_prefix,
                "expected_size_bucket": _bucket_count(expected_size) if isinstance(expected_size, int) else None,
                "actual_size_bucket": actual_size_bucket,
                "bytes_read": bytes_read,
                "raw_storage_key_returned": False,
                "raw_urls_returned": False,
            }
            manifest_json["cold_export_artifact_fixity"] = fixity_summary
            row.manifest_json = manifest_json
            row.status = "artifact_verified" if verification_status == "verified" else "artifact_fixity_failed"
            artifact_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "ledger_status": row.status,
                    "partition_key": row.partition_key,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "fixity": fixity_summary,
                }
            )
        if sampled_rows:
            db.commit()
        return {
            "profile": "frontier-attempt-cold-export-artifact-fixity-record-batch-v1",
            "source": "frontier_attempt_cold_export_manifests",
            "requested_limit": limit,
            "selected_artifact_count": len(sampled_rows),
            "selection_truncated": len(rows) > limit,
            "verification_status_counts": dict(sorted(status_counts.items())),
            "verified_artifact_count": status_counts.get("verified", 0),
            "failed_artifact_count": len(sampled_rows) - status_counts.get("verified", 0),
            "payload_bytes_read_total": bytes_read_total,
            "recorded_at": record_now.isoformat(),
            "artifact_profiles": artifact_profiles,
            "execution_policy": {
                "bounded_artifact_scan": True,
                "fixity_evidence_persisted": True,
                "payload_bytes_read": True,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_frontier_attempt_cold_export_artifact_fixity_record",
                "payload_bytes_read",
                "not_parquet_footer_validation",
                "not_iceberg_snapshot_validation",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def frontier_attempt_hot_row_delete_candidate_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        """Return a bounded dry-run profile for terminal attempt hot-row deletion eligibility."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-hot-row-delete-candidate-profile-v1",
                limit_key="sample_limit",
                limit=limit,
            )
            payload.update(
                {
                    "sampled_manifest_count": 0,
                    "sample_truncated": False,
                    "coverage_status_counts": {"skipped_removed_ledger": 1},
                    "expected_attempt_count": 0,
                    "existing_hot_attempt_count": 0,
                    "delete_candidate_attempt_count": 0,
                    "manifest_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(
                FrontierAttemptColdExportManifest.status.in_(
                    ("artifact_verified", "full_fidelity_artifact_exported")
                )
            )
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        manifest_profiles: list[dict[str, object]] = []
        coverage_counts: Counter[str] = Counter()
        total_expected_attempts = 0
        total_existing_hot_attempts = 0
        total_delete_candidate_attempts = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            expected_by_id: dict[int, str] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                attempt_id = entry.get("attempt_id")
                if isinstance(attempt_id, bool) or not isinstance(attempt_id, int):
                    continue
                expected_by_id[int(attempt_id)] = str(entry.get("status") or "unknown")
            attempt_ids = sorted(expected_by_id)
            total_expected_attempts += len(attempt_ids)
            existing_attempts: list[FrontierAttempt] = []
            if attempt_ids:
                existing_attempts = (
                    db.query(FrontierAttempt)
                    .filter(FrontierAttempt.id.in_(attempt_ids))
                    .all()
                )
            existing_by_id = {
                int(attempt.id): attempt
                for attempt in existing_attempts
                if getattr(attempt, "id", None) is not None
            }
            existing_count = len(existing_by_id)
            missing_count = max(len(attempt_ids) - existing_count, 0)
            status_mismatch_count = 0
            terminal_match_count = 0
            for attempt_id, expected_status in expected_by_id.items():
                attempt = existing_by_id.get(attempt_id)
                if attempt is None:
                    continue
                actual_status = str(getattr(attempt, "status", "unknown") or "unknown")
                if actual_status == expected_status:
                    terminal_match_count += 1
                else:
                    status_mismatch_count += 1
            if not attempt_ids:
                coverage_status = "empty_manifest"
            elif status_mismatch_count:
                coverage_status = "status_mismatch"
            elif missing_count:
                coverage_status = "partially_already_removed"
            else:
                coverage_status = "delete_candidate"
            coverage_counts[coverage_status] += 1
            total_existing_hot_attempts += existing_count
            if coverage_status == "delete_candidate":
                total_delete_candidate_attempts += terminal_match_count
            manifest_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "coverage_status": coverage_status,
                    "expected_attempt_count": len(attempt_ids),
                    "existing_hot_attempt_count": existing_count,
                    "missing_hot_attempt_count": missing_count,
                    "status_mismatch_count": status_mismatch_count,
                    "delete_candidate_attempt_count": (
                        terminal_match_count if coverage_status == "delete_candidate" else 0
                    ),
                    "attempt_id_range": {
                        "min": min(attempt_ids) if attempt_ids else None,
                        "max": max(attempt_ids) if attempt_ids else None,
                    },
                    "raw_urls_returned": False,
                }
            )
        return {
            "profile": "frontier-attempt-hot-row-delete-candidate-profile-v1",
            "source": "frontier_attempt_cold_export_manifests_and_frontier_attempts",
            "requested_limit": limit,
            "sampled_manifest_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "coverage_status_counts": dict(sorted(coverage_counts.items())),
            "expected_attempt_count": total_expected_attempts,
            "existing_hot_attempt_count": total_existing_hot_attempts,
            "delete_candidate_attempt_count": total_delete_candidate_attempts,
            "manifest_profiles": manifest_profiles,
            "execution_policy": {
                "metadata_only": True,
                "bounded_verified_manifest_scan": True,
                "bounded_hot_attempt_lookup": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_frontier_attempt_hot_row_delete_candidate_profile",
                "metadata_only_hot_row_delete_dry_run",
                "requires_artifact_verified_ledger_status",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "not_partition_detach",
                "not_full_attempt_history_export",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def record_frontier_attempt_hot_row_delete_candidates(
        self,
        db: Session,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Persist compact hot-row deletion candidate evidence for verified cold-export manifests."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-hot-row-delete-candidate-record-batch-v1",
                limit_key="requested_limit",
                limit=limit,
                now=record_now,
            )
            payload.update(
                {
                    "selected_manifest_count": 0,
                    "selection_truncated": False,
                    "coverage_status_counts": {"skipped_removed_ledger": 1},
                    "candidate_manifest_count": 0,
                    "blocked_manifest_count": 0,
                    "delete_candidate_attempt_count": 0,
                    "manifest_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(
                FrontierAttemptColdExportManifest.status.in_(
                    ("artifact_verified", "full_fidelity_artifact_exported", "hot_delete_candidate_blocked")
                )
            )
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        manifest_profiles: list[dict[str, object]] = []
        coverage_counts: Counter[str] = Counter()
        recorded_count = 0
        blocked_count = 0
        delete_candidate_attempt_count = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            expected_by_id: dict[int, str] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                attempt_id = entry.get("attempt_id")
                if isinstance(attempt_id, bool) or not isinstance(attempt_id, int):
                    continue
                expected_by_id[int(attempt_id)] = str(entry.get("status") or "unknown")
            attempt_ids = sorted(expected_by_id)
            existing_attempts: list[FrontierAttempt] = []
            if attempt_ids:
                existing_attempts = (
                    db.query(FrontierAttempt)
                    .filter(FrontierAttempt.id.in_(attempt_ids))
                    .all()
                )
            existing_by_id = {
                int(attempt.id): attempt
                for attempt in existing_attempts
                if getattr(attempt, "id", None) is not None
            }
            missing_count = max(len(attempt_ids) - len(existing_by_id), 0)
            status_mismatch_count = 0
            terminal_match_count = 0
            for attempt_id, expected_status in expected_by_id.items():
                attempt = existing_by_id.get(attempt_id)
                if attempt is None:
                    continue
                actual_status = str(getattr(attempt, "status", "unknown") or "unknown")
                if actual_status == expected_status:
                    terminal_match_count += 1
                else:
                    status_mismatch_count += 1
            if not attempt_ids:
                coverage_status = "empty_manifest"
            elif status_mismatch_count:
                coverage_status = "status_mismatch"
            elif missing_count:
                coverage_status = "partially_already_removed"
            else:
                coverage_status = "delete_candidate"
            coverage_counts[coverage_status] += 1
            is_candidate = coverage_status == "delete_candidate"
            if is_candidate:
                recorded_count += 1
                delete_candidate_attempt_count += terminal_match_count
            else:
                blocked_count += 1
            evidence = {
                "profile": "frontier-attempt-hot-row-delete-candidate-record-v1",
                "recorded_at": record_now.isoformat(),
                "coverage_status": coverage_status,
                "expected_attempt_count": len(attempt_ids),
                "existing_hot_attempt_count": len(existing_by_id),
                "missing_hot_attempt_count": missing_count,
                "status_mismatch_count": status_mismatch_count,
                "delete_candidate_attempt_count": terminal_match_count if is_candidate else 0,
                "attempt_id_range": {
                    "min": min(attempt_ids) if attempt_ids else None,
                    "max": max(attempt_ids) if attempt_ids else None,
                },
                "raw_urls_returned": False,
                "payload_bytes_read": False,
                "hot_row_delete": False,
            }
            manifest_json["hot_row_delete_candidate"] = evidence
            row.manifest_json = manifest_json
            row.status = "hot_delete_candidate_recorded" if is_candidate else "hot_delete_candidate_blocked"
            manifest_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "hot_row_delete_candidate": evidence,
                }
            )
        if sampled_rows:
            db.commit()
        return {
            "profile": "frontier-attempt-hot-row-delete-candidate-record-batch-v1",
            "source": "frontier_attempt_cold_export_manifests_and_frontier_attempts",
            "requested_limit": limit,
            "selected_manifest_count": len(sampled_rows),
            "selection_truncated": len(rows) > limit,
            "recorded_candidate_manifest_count": recorded_count,
            "blocked_candidate_manifest_count": blocked_count,
            "delete_candidate_attempt_count": delete_candidate_attempt_count,
            "coverage_status_counts": dict(sorted(coverage_counts.items())),
            "recorded_at": record_now.isoformat(),
            "manifest_profiles": manifest_profiles,
            "execution_policy": {
                "metadata_only": True,
                "candidate_evidence_persisted": True,
                "bounded_verified_manifest_scan": True,
                "bounded_hot_attempt_lookup": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": False,
            },
            "limitations": [
                "bounded_frontier_attempt_hot_row_delete_candidate_record",
                "metadata_only_hot_row_delete_candidate_evidence",
                "requires_artifact_verified_ledger_status",
                "not_hot_row_delete",
                "not_retention_enforcement",
                "not_partition_detach",
                "not_full_attempt_history_export",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def execute_frontier_attempt_hot_row_deletes(
        self,
        db: Session,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Delete bounded hot frontier_attempt rows whose verified cold-export evidence is rechecked."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-hot-row-delete-execution-batch-v1",
                limit_key="requested_limit",
                limit=limit,
                now=record_now,
            )
            payload.update(
                {
                    "selected_manifest_count": 0,
                    "selection_truncated": False,
                    "delete_status_counts": {"skipped_removed_ledger": 1},
                    "deleted_attempt_count": 0,
                    "manifest_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.status == "hot_delete_candidate_recorded")
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        manifest_profiles: list[dict[str, object]] = []
        execution_counts: Counter[str] = Counter()
        deleted_attempt_count = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            candidate_evidence = manifest_json.get("hot_row_delete_candidate")
            if not isinstance(candidate_evidence, dict):
                candidate_evidence = {}
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            expected_by_id: dict[int, str] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                attempt_id = entry.get("attempt_id")
                if isinstance(attempt_id, bool) or not isinstance(attempt_id, int):
                    continue
                expected_by_id[int(attempt_id)] = str(entry.get("status") or "unknown")
            attempt_ids = sorted(expected_by_id)
            attempts: list[FrontierAttempt] = []
            if attempt_ids:
                attempts = (
                    db.query(FrontierAttempt)
                    .filter(FrontierAttempt.id.in_(attempt_ids))
                    .all()
                )
            attempts_by_id = {
                int(attempt.id): attempt
                for attempt in attempts
                if getattr(attempt, "id", None) is not None
            }
            missing_count = max(len(attempt_ids) - len(attempts_by_id), 0)
            status_mismatch_count = 0
            for attempt_id, expected_status in expected_by_id.items():
                attempt = attempts_by_id.get(attempt_id)
                if attempt is None:
                    continue
                actual_status = str(getattr(attempt, "status", "unknown") or "unknown")
                if actual_status != expected_status:
                    status_mismatch_count += 1
            candidate_status = str(candidate_evidence.get("coverage_status") or "")
            expected_candidate_count = candidate_evidence.get("delete_candidate_attempt_count")
            candidate_count_matches = (
                isinstance(expected_candidate_count, int)
                and not isinstance(expected_candidate_count, bool)
                and expected_candidate_count == len(attempts_by_id)
            )
            if not attempt_ids:
                execution_status = "blocked_empty_manifest"
            elif candidate_status != "delete_candidate":
                execution_status = "blocked_candidate_evidence"
            elif missing_count:
                execution_status = "blocked_missing_hot_rows"
            elif status_mismatch_count:
                execution_status = "blocked_status_mismatch"
            elif not candidate_count_matches:
                execution_status = "blocked_candidate_count_mismatch"
            else:
                execution_status = "hot_rows_deleted"
                for attempt_id in attempt_ids:
                    attempt = attempts_by_id.get(attempt_id)
                    if attempt is not None:
                        db.delete(attempt)
                deleted_attempt_count += len(attempt_ids)
            execution_counts[execution_status] += 1
            delete_summary = {
                "profile": "frontier-attempt-hot-row-delete-execution-v1",
                "executed_at": record_now.isoformat(),
                "execution_status": execution_status,
                "candidate_evidence_status": candidate_status or None,
                "expected_attempt_count": len(attempt_ids),
                "existing_hot_attempt_count": len(attempts_by_id),
                "missing_hot_attempt_count": missing_count,
                "status_mismatch_count": status_mismatch_count,
                "deleted_attempt_count": len(attempt_ids) if execution_status == "hot_rows_deleted" else 0,
                "attempt_id_range": {
                    "min": min(attempt_ids) if attempt_ids else None,
                    "max": max(attempt_ids) if attempt_ids else None,
                },
                "raw_urls_returned": False,
                "payload_bytes_read": False,
                "hot_row_delete": execution_status == "hot_rows_deleted",
            }
            manifest_json["hot_row_delete_execution"] = delete_summary
            row.manifest_json = manifest_json
            row.status = "hot_rows_deleted" if execution_status == "hot_rows_deleted" else "hot_delete_blocked"
            manifest_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "hot_row_delete_execution": delete_summary,
                }
            )
        if sampled_rows:
            db.commit()
        return {
            "profile": "frontier-attempt-hot-row-delete-execution-batch-v1",
            "source": "frontier_attempt_cold_export_manifests_and_frontier_attempts",
            "requested_limit": limit,
            "selected_manifest_count": len(sampled_rows),
            "selection_truncated": len(rows) > limit,
            "deleted_attempt_count": deleted_attempt_count,
            "execution_status_counts": dict(sorted(execution_counts.items())),
            "executed_at": record_now.isoformat(),
            "manifest_profiles": manifest_profiles,
            "execution_policy": {
                "bounded_candidate_manifest_scan": True,
                "candidate_evidence_rechecked": True,
                "bounded_hot_attempt_lookup": True,
                "payload_bytes_read": False,
                "raw_urls_returned": False,
                "hot_row_delete": True,
            },
            "limitations": [
                "bounded_frontier_attempt_hot_row_delete_execution",
                "requires_hot_delete_candidate_recorded",
                "candidate_evidence_rechecked",
                "not_partition_detach",
                "not_retention_scheduler",
                "not_full_attempt_history_export",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def frontier_attempt_cold_restore_verification_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify deleted hot attempt batches still have readable cold-export attempt entries."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-cold-restore-verification-profile-v1",
                limit_key="requested_limit",
                limit=limit,
            )
            payload.update(
                {
                    "sampled_manifest_count": 0,
                    "sample_truncated": False,
                    "restore_status_counts": {"skipped_removed_ledger": 1},
                    "verified_manifest_count": 0,
                    "verified_attempt_entry_count": 0,
                    "payload_bytes_read_total": 0,
                    "restore_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.status == "hot_rows_deleted")
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        restore_profiles: list[dict[str, object]] = []
        restore_status_counts: Counter[str] = Counter()
        bytes_read_total = 0
        verified_attempt_entry_count = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            artifact = manifest_json.get("cold_export_artifact")
            if not isinstance(artifact, dict):
                artifact = {}
            storage_key = str(artifact.get("storage_key") or "")
            storage_key_hash_prefix = str(
                artifact.get("storage_key_hash_prefix")
                or hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
            )
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            expected_entry_count = len([entry for entry in entries if isinstance(entry, dict)])
            execution = manifest_json.get("hot_row_delete_execution")
            if not isinstance(execution, dict):
                execution = {}
            expected_deleted_count = execution.get("deleted_attempt_count")
            expected_artifact_hash = str(artifact.get("content_hash") or "")
            expected_artifact_size = artifact.get("size_bytes")
            restore_status = "missing_storage_key"
            error_kind: str | None = "missing_storage_key"
            actual_entry_count = 0
            footer_entry_count: int | None = None
            actual_hash_prefix: str | None = None
            actual_size_bucket: str | None = None
            bytes_read = 0
            if storage_key:
                try:
                    compressed_payload = storage_client.get_bytes(storage_key)
                except FileNotFoundError:
                    restore_status = "missing_object"
                    error_kind = "missing_object"
                except Exception as exc:  # pragma: no cover - backend-specific failures
                    restore_status = "read_error"
                    error_kind = type(exc).__name__
                else:
                    bytes_read = len(compressed_payload)
                    bytes_read_total += bytes_read
                    actual_hash = hashlib.sha256(compressed_payload).hexdigest()
                    actual_hash_prefix = actual_hash[:16]
                    actual_size_bucket = _bucket_count(bytes_read)
                    try:
                        import gzip

                        jsonl_payload = gzip.decompress(compressed_payload).decode("utf-8")
                        parsed_lines = [json.loads(line) for line in jsonl_payload.splitlines() if line.strip()]
                    except Exception as exc:
                        restore_status = "artifact_parse_error"
                        error_kind = type(exc).__name__
                    else:
                        for line in parsed_lines:
                            if not isinstance(line, dict):
                                continue
                            record_type = line.get("record_type")
                            if record_type == "attempt_entry":
                                actual_entry_count += 1
                            elif record_type == "manifest_footer":
                                entry_count = line.get("entry_count")
                                if isinstance(entry_count, int) and not isinstance(entry_count, bool):
                                    footer_entry_count = entry_count
                        if expected_artifact_hash and actual_hash != expected_artifact_hash:
                            restore_status = "digest_mismatch"
                            error_kind = "digest_mismatch"
                        elif isinstance(expected_artifact_size, int) and expected_artifact_size >= 0 and bytes_read != expected_artifact_size:
                            restore_status = "size_mismatch"
                            error_kind = "size_mismatch"
                        elif actual_entry_count != expected_entry_count:
                            restore_status = "entry_count_mismatch"
                            error_kind = "entry_count_mismatch"
                        elif footer_entry_count is not None and footer_entry_count != expected_entry_count:
                            restore_status = "footer_count_mismatch"
                            error_kind = "footer_count_mismatch"
                        elif isinstance(expected_deleted_count, int) and not isinstance(expected_deleted_count, bool) and expected_deleted_count != expected_entry_count:
                            restore_status = "delete_evidence_count_mismatch"
                            error_kind = "delete_evidence_count_mismatch"
                        else:
                            restore_status = "restore_verified"
                            error_kind = None
                            verified_attempt_entry_count += actual_entry_count
            restore_status_counts[restore_status] += 1
            restore_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "storage_key_hash_prefix": storage_key_hash_prefix or None,
                    "restore_status": restore_status,
                    "error_kind": error_kind,
                    "expected_entry_count": expected_entry_count,
                    "actual_entry_count": actual_entry_count,
                    "footer_entry_count": footer_entry_count,
                    "expected_deleted_attempt_count": expected_deleted_count if isinstance(expected_deleted_count, int) else None,
                    "actual_artifact_hash_prefix": actual_hash_prefix,
                    "actual_size_bucket": actual_size_bucket,
                    "bytes_read": bytes_read,
                    "raw_storage_key_returned": False,
                    "raw_urls_returned": False,
                }
            )
        return {
            "profile": "frontier-attempt-cold-restore-verification-profile-v1",
            "source": "frontier_attempt_cold_export_manifests_and_cold_artifacts",
            "requested_limit": limit,
            "sampled_manifest_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "restore_status_counts": dict(sorted(restore_status_counts.items())),
            "verified_manifest_count": restore_status_counts.get("restore_verified", 0),
            "verified_attempt_entry_count": verified_attempt_entry_count,
            "payload_bytes_read_total": bytes_read_total,
            "restore_profiles": restore_profiles,
            "execution_policy": {
                "bounded_deleted_manifest_scan": True,
                "cold_artifact_bytes_read": True,
                "gzip_jsonl_attempt_entries_parsed": True,
                "hot_row_delete": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "bounded_frontier_attempt_cold_restore_verification_profile",
                "compact_jsonl_gzip_restore_verification",
                "payload_bytes_read",
                "not_full_attempt_history_restore",
                "not_parquet_footer_validation",
                "not_iceberg_snapshot_validation",
                "not_partition_detach",
                "not_retention_scheduler",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def frontier_attempt_full_fidelity_cold_restore_verification_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify full-fidelity cold artifacts contain restorable frontier_attempt rows."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if _is_sqlalchemy_session(db):
            required_columns = [
                "id",
                "crawl_job_id",
                "url_id",
                "topic_frontier_state_id",
                "frontier_lease_id",
                "status",
                "selected_priority",
                "selected_topic_score",
                "selected_uncertainty_score",
                "selected_frontier_status",
                "decision_reason",
                "host_budget_snapshot_json",
                "result_json",
                "error_kind",
                "error_message",
                "started_at",
                "finished_at",
            ]
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-full-fidelity-cold-restore-verification-profile-v1",
                limit_key="requested_limit",
                limit=limit,
            )
            payload.update(
                {
                    "sampled_manifest_count": 0,
                    "sample_truncated": False,
                    "verification_status_counts": {"skipped_removed_ledger": 1},
                    "verified_manifest_count": 0,
                    "verified_full_row_count": 0,
                    "payload_bytes_read_total": 0,
                    "required_columns": required_columns,
                    "verification_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(
                FrontierAttemptColdExportManifest.status.in_(
                    ("full_fidelity_artifact_exported", "hot_delete_candidate_recorded", "hot_rows_deleted")
                )
            )
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        required_columns = [
            "id",
            "crawl_job_id",
            "url_id",
            "topic_frontier_state_id",
            "frontier_lease_id",
            "status",
            "selected_priority",
            "selected_topic_score",
            "selected_uncertainty_score",
            "selected_frontier_status",
            "decision_reason",
            "host_budget_snapshot_json",
            "result_json",
            "error_kind",
            "error_message",
            "started_at",
            "finished_at",
        ]
        verification_profiles: list[dict[str, object]] = []
        verification_status_counts: Counter[str] = Counter()
        bytes_read_total = 0
        verified_full_row_count = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            artifact = manifest_json.get("full_fidelity_cold_export_artifact")
            if not isinstance(artifact, dict):
                artifact = {}
            storage_key = str(artifact.get("storage_key") or "")
            storage_key_hash_prefix = str(
                artifact.get("storage_key_hash_prefix")
                or hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
            )
            expected_artifact_hash = str(artifact.get("content_hash") or "")
            expected_artifact_size = artifact.get("size_bytes")
            expected_entry_count = artifact.get("entry_count")
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            manifest_entry_count = len([entry for entry in entries if isinstance(entry, dict)])
            verification_status = "missing_storage_key"
            error_kind: str | None = "missing_storage_key"
            actual_full_row_count = 0
            footer_entry_count: int | None = None
            actual_hash_prefix: str | None = None
            actual_size_bucket: str | None = None
            missing_column_names: list[str] = []
            bytes_read = 0
            if storage_key:
                try:
                    compressed_payload = storage_client.get_bytes(storage_key)
                except FileNotFoundError:
                    verification_status = "missing_object"
                    error_kind = "missing_object"
                except Exception as exc:  # pragma: no cover - backend-specific failures
                    verification_status = "read_error"
                    error_kind = type(exc).__name__
                else:
                    bytes_read = len(compressed_payload)
                    bytes_read_total += bytes_read
                    actual_hash = hashlib.sha256(compressed_payload).hexdigest()
                    actual_hash_prefix = actual_hash[:16]
                    actual_size_bucket = _bucket_count(bytes_read)
                    try:
                        import gzip

                        jsonl_payload = gzip.decompress(compressed_payload).decode("utf-8")
                        parsed_lines = [json.loads(line) for line in jsonl_payload.splitlines() if line.strip()]
                    except Exception as exc:
                        verification_status = "artifact_parse_error"
                        error_kind = type(exc).__name__
                    else:
                        for line in parsed_lines:
                            if not isinstance(line, dict):
                                continue
                            record_type = line.get("record_type")
                            if record_type == "frontier_attempt_full_row":
                                actual_full_row_count += 1
                                for column in required_columns:
                                    if column not in line and column not in missing_column_names:
                                        missing_column_names.append(column)
                            elif record_type == "full_fidelity_manifest_footer":
                                entry_count = line.get("entry_count")
                                if isinstance(entry_count, int) and not isinstance(entry_count, bool):
                                    footer_entry_count = entry_count
                        if expected_artifact_hash and actual_hash != expected_artifact_hash:
                            verification_status = "digest_mismatch"
                            error_kind = "digest_mismatch"
                        elif isinstance(expected_artifact_size, int) and expected_artifact_size >= 0 and bytes_read != expected_artifact_size:
                            verification_status = "size_mismatch"
                            error_kind = "size_mismatch"
                        elif isinstance(expected_entry_count, int) and not isinstance(expected_entry_count, bool) and actual_full_row_count != expected_entry_count:
                            verification_status = "entry_count_mismatch"
                            error_kind = "entry_count_mismatch"
                        elif footer_entry_count is not None and footer_entry_count != actual_full_row_count:
                            verification_status = "footer_count_mismatch"
                            error_kind = "footer_count_mismatch"
                        elif actual_full_row_count != manifest_entry_count:
                            verification_status = "manifest_count_mismatch"
                            error_kind = "manifest_count_mismatch"
                        elif missing_column_names:
                            verification_status = "required_columns_missing"
                            error_kind = "required_columns_missing"
                        else:
                            verification_status = "full_fidelity_restore_verified"
                            error_kind = None
                            verified_full_row_count += actual_full_row_count
            verification_status_counts[verification_status] += 1
            verification_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "storage_key_hash_prefix": storage_key_hash_prefix or None,
                    "verification_status": verification_status,
                    "error_kind": error_kind,
                    "expected_entry_count": expected_entry_count if isinstance(expected_entry_count, int) else None,
                    "manifest_entry_count": manifest_entry_count,
                    "actual_full_row_count": actual_full_row_count,
                    "footer_entry_count": footer_entry_count,
                    "actual_artifact_hash_prefix": actual_hash_prefix,
                    "actual_size_bucket": actual_size_bucket,
                    "missing_column_names": missing_column_names,
                    "bytes_read": bytes_read,
                    "raw_storage_key_returned": False,
                    "raw_urls_returned": False,
                }
            )
        return {
            "profile": "frontier-attempt-full-fidelity-cold-restore-verification-profile-v1",
            "source": "frontier_attempt_cold_export_manifests_and_full_fidelity_cold_artifacts",
            "requested_limit": limit,
            "sampled_manifest_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "verification_status_counts": dict(sorted(verification_status_counts.items())),
            "verified_manifest_count": verification_status_counts.get("full_fidelity_restore_verified", 0),
            "verified_full_row_count": verified_full_row_count,
            "payload_bytes_read_total": bytes_read_total,
            "required_columns": required_columns,
            "verification_profiles": verification_profiles,
            "execution_policy": {
                "bounded_manifest_scan": True,
                "full_fidelity_artifact_bytes_read": True,
                "gzip_jsonl_full_rows_parsed": True,
                "hot_row_write": False,
                "hot_row_delete": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "bounded_frontier_attempt_full_fidelity_cold_restore_verification_profile",
                "jsonl_gzip_full_fidelity_restore_verification",
                "payload_bytes_read",
                "not_restore_executor",
                "not_parquet_footer_validation",
                "not_iceberg_snapshot_validation",
                "not_retention_scheduler",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def restore_frontier_attempts_from_full_fidelity_cold_export(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Restore bounded deleted frontier_attempt rows from verified full-fidelity cold artifacts."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        record_now = now or datetime.now(UTC)
        if record_now.tzinfo is None:
            record_now = record_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-full-fidelity-restore-execution-batch-v1",
                limit_key="requested_limit",
                limit=limit,
                now=record_now,
            )
            payload.update(
                {
                    "selected_manifest_count": 0,
                    "selection_truncated": False,
                    "restored_attempt_count": 0,
                    "restore_status_counts": {"skipped_removed_ledger": 1},
                    "executed_at": record_now.isoformat(),
                    "manifest_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.status == "hot_rows_deleted")
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        storage_client = storage
        if storage_client is None:
            from webarchiver.storage.factory import build_artifact_storage

            storage_client = build_artifact_storage()
        restored_attempt_count = 0
        restore_status_counts: Counter[str] = Counter()
        manifest_profiles: list[dict[str, object]] = []
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            artifact = manifest_json.get("full_fidelity_cold_export_artifact")
            if not isinstance(artifact, dict):
                artifact = {}
            storage_key = str(artifact.get("storage_key") or "")
            expected_artifact_hash = str(artifact.get("content_hash") or "")
            expected_artifact_size = artifact.get("size_bytes")
            expected_entry_count = artifact.get("entry_count")
            storage_key_hash_prefix = str(
                artifact.get("storage_key_hash_prefix")
                or hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
            )
            restore_status = "missing_storage_key"
            error_kind: str | None = "missing_storage_key"
            full_rows: list[dict[str, object]] = []
            footer_entry_count: int | None = None
            existing_hot_attempt_count = 0
            restored_for_manifest = 0
            invalid_full_row_count = 0
            bytes_read = 0
            if storage_key:
                try:
                    compressed_payload = storage_client.get_bytes(storage_key)
                except FileNotFoundError:
                    restore_status = "missing_object"
                    error_kind = "missing_object"
                except Exception as exc:  # pragma: no cover - backend-specific failures
                    restore_status = "read_error"
                    error_kind = type(exc).__name__
                else:
                    bytes_read = len(compressed_payload)
                    actual_hash = hashlib.sha256(compressed_payload).hexdigest()
                    try:
                        import gzip

                        jsonl_payload = gzip.decompress(compressed_payload).decode("utf-8")
                        parsed_lines = [json.loads(line) for line in jsonl_payload.splitlines() if line.strip()]
                    except Exception as exc:
                        restore_status = "artifact_parse_error"
                        error_kind = type(exc).__name__
                    else:
                        for line in parsed_lines:
                            if not isinstance(line, dict):
                                continue
                            if line.get("record_type") == "frontier_attempt_full_row":
                                full_rows.append(line)
                            elif line.get("record_type") == "full_fidelity_manifest_footer":
                                entry_count = line.get("entry_count")
                                if isinstance(entry_count, int) and not isinstance(entry_count, bool):
                                    footer_entry_count = entry_count
                        attempt_ids = []
                        for line in full_rows:
                            restore_error = _frontier_attempt_full_row_restore_error(line)
                            if restore_error is not None:
                                invalid_full_row_count += 1
                                continue
                            attempt_id = _strict_int(line.get("id"))
                            if attempt_id is not None:
                                attempt_ids.append(attempt_id)
                        if expected_artifact_hash and actual_hash != expected_artifact_hash:
                            restore_status = "digest_mismatch"
                            error_kind = "digest_mismatch"
                        elif isinstance(expected_artifact_size, int) and expected_artifact_size >= 0 and bytes_read != expected_artifact_size:
                            restore_status = "size_mismatch"
                            error_kind = "size_mismatch"
                        elif isinstance(expected_entry_count, int) and not isinstance(expected_entry_count, bool) and len(full_rows) != expected_entry_count:
                            restore_status = "entry_count_mismatch"
                            error_kind = "entry_count_mismatch"
                        elif footer_entry_count is not None and footer_entry_count != len(full_rows):
                            restore_status = "footer_count_mismatch"
                            error_kind = "footer_count_mismatch"
                        elif invalid_full_row_count:
                            restore_status = "invalid_full_row"
                            error_kind = "invalid_full_row"
                        elif len(attempt_ids) != len(full_rows) or len(set(attempt_ids)) != len(attempt_ids):
                            restore_status = "invalid_attempt_ids"
                            error_kind = "invalid_attempt_ids"
                        elif attempt_ids:
                            existing_rows = (
                                db.query(FrontierAttempt)
                                .filter(FrontierAttempt.id.in_(attempt_ids))
                                .all()
                            )
                            existing_hot_attempt_count = len(existing_rows)
                            if existing_hot_attempt_count:
                                restore_status = "blocked_existing_hot_rows"
                                error_kind = "blocked_existing_hot_rows"
                            else:
                                for full_row in full_rows:
                                    attempt = FrontierAttempt(
                                        id=int(full_row["id"]),
                                        crawl_job_id=int(full_row["crawl_job_id"]),
                                        url_id=int(full_row["url_id"]),
                                        topic_frontier_state_id=(
                                            int(full_row["topic_frontier_state_id"])
                                            if isinstance(full_row.get("topic_frontier_state_id"), int)
                                            and not isinstance(full_row.get("topic_frontier_state_id"), bool)
                                            else None
                                        ),
                                        frontier_lease_id=(
                                            int(full_row["frontier_lease_id"])
                                            if isinstance(full_row.get("frontier_lease_id"), int)
                                            and not isinstance(full_row.get("frontier_lease_id"), bool)
                                            else None
                                        ),
                                        status=str(full_row.get("status") or "selected"),
                                        selected_priority=int(full_row.get("selected_priority") or 0),
                                        selected_topic_score=int(full_row.get("selected_topic_score") or 0),
                                        selected_uncertainty_score=int(full_row.get("selected_uncertainty_score") or 100),
                                        selected_frontier_status=(
                                            str(full_row["selected_frontier_status"])
                                            if full_row.get("selected_frontier_status") is not None
                                            else None
                                        ),
                                        decision_reason=(
                                            str(full_row["decision_reason"])
                                            if full_row.get("decision_reason") is not None
                                            else None
                                        ),
                                        host_budget_snapshot_json=(
                                            full_row.get("host_budget_snapshot_json")
                                            if isinstance(full_row.get("host_budget_snapshot_json"), dict)
                                            else None
                                        ),
                                        result_json=(
                                            full_row.get("result_json")
                                            if isinstance(full_row.get("result_json"), dict)
                                            else None
                                        ),
                                        error_kind=(
                                            str(full_row["error_kind"])
                                            if full_row.get("error_kind") is not None
                                            else None
                                        ),
                                        error_message=(
                                            str(full_row["error_message"])
                                            if full_row.get("error_message") is not None
                                            else None
                                        ),
                                        started_at=_parse_optional_datetime(full_row.get("started_at")),
                                        finished_at=_parse_optional_datetime(full_row.get("finished_at")),
                                    )
                                    db.add(attempt)
                                    restored_for_manifest += 1
                                restore_status = "hot_rows_restored"
                                error_kind = None
                        else:
                            restore_status = "empty_full_fidelity_artifact"
                            error_kind = "empty_full_fidelity_artifact"
            restore_status_counts[restore_status] += 1
            restored_attempt_count += restored_for_manifest
            restore_summary = {
                "profile": "frontier-attempt-full-fidelity-restore-execution-v1",
                "executed_at": record_now.isoformat(),
                "restore_status": restore_status,
                "error_kind": error_kind,
                "storage_key_hash_prefix": storage_key_hash_prefix or None,
                "full_row_count": len(full_rows),
                "invalid_full_row_count": invalid_full_row_count,
                "footer_entry_count": footer_entry_count,
                "existing_hot_attempt_count": existing_hot_attempt_count,
                "restored_attempt_count": restored_for_manifest,
                "bytes_read": bytes_read,
                "raw_storage_key_returned": False,
                "raw_urls_returned": False,
            }
            manifest_json["full_fidelity_restore_execution"] = restore_summary
            row.manifest_json = manifest_json
            row.status = "hot_rows_restored" if restore_status == "hot_rows_restored" else "hot_restore_blocked"
            manifest_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "full_fidelity_restore_execution": restore_summary,
                }
            )
        if sampled_rows:
            db.commit()
        return {
            "profile": "frontier-attempt-full-fidelity-restore-execution-batch-v1",
            "source": "frontier_attempt_cold_export_manifests_and_full_fidelity_cold_artifacts",
            "requested_limit": limit,
            "selected_manifest_count": len(sampled_rows),
            "selection_truncated": len(rows) > limit,
            "restored_attempt_count": restored_attempt_count,
            "restore_status_counts": dict(sorted(restore_status_counts.items())),
            "executed_at": record_now.isoformat(),
            "manifest_profiles": manifest_profiles,
            "execution_policy": {
                "bounded_deleted_manifest_scan": True,
                "full_fidelity_artifact_bytes_read": True,
                "hot_row_write": True,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "bounded_frontier_attempt_full_fidelity_restore_executor",
                "jsonl_gzip_full_fidelity_restore_only",
                "not_parquet_restore_executor",
                "not_iceberg_snapshot_restore",
                "not_point_in_time_database_restore",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def frontier_attempt_cold_restore_plan(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        """Describe which frontier_attempt columns are restorable from current cold artifacts."""

        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if _is_sqlalchemy_session(db):
            restorable_columns = [
                "id_from_attempt_id",
                "crawl_job_id",
                "status",
                "finished_at",
                "frontier_lease_id_presence_only",
                "result_commit_evidence_presence_only",
            ]
            non_restorable_columns = [
                "url_id_raw",
                "topic_frontier_state_id",
                "frontier_lease_id_raw",
                "selected_priority",
                "selected_topic_score",
                "selected_uncertainty_score",
                "selected_frontier_status",
                "decision_reason",
                "host_budget_snapshot_json",
                "result_json",
                "error_kind",
                "error_message",
                "started_at",
                "created_at",
                "updated_at",
            ]
            payload = _frontier_attempt_cold_export_manifest_ledger_removed_payload(
                profile="frontier-attempt-cold-restore-plan-v1",
                limit_key="requested_limit",
                limit=limit,
            )
            payload.update(
                {
                    "sampled_manifest_count": 0,
                    "sample_truncated": False,
                    "restore_readiness_counts": {"skipped_removed_ledger": 1},
                    "attempt_entry_count": 0,
                    "full_restore_ready": False,
                    "restore_model": {
                        "current_artifact_format": None,
                        "restore_mode": "skipped_removed_manifest_ledger",
                        "requires_prior_restore_verification_profile": True,
                        "requires_full_fidelity_cold_export": True,
                        "restorable_columns": restorable_columns,
                        "non_restorable_columns": non_restorable_columns,
                    },
                    "manifest_profiles": [],
                }
            )
            return payload
        rows = (
            db.query(FrontierAttemptColdExportManifest)
            .filter(FrontierAttemptColdExportManifest.status == "hot_rows_deleted")
            .order_by(
                FrontierAttemptColdExportManifest.source_watermark_finished_at.asc(),
                FrontierAttemptColdExportManifest.id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        restorable_columns = [
            "id_from_attempt_id",
            "crawl_job_id",
            "status",
            "finished_at",
            "frontier_lease_id_presence_only",
            "result_commit_evidence_presence_only",
        ]
        non_restorable_columns = [
            "url_id_raw",
            "topic_frontier_state_id",
            "frontier_lease_id_raw",
            "selected_priority",
            "selected_topic_score",
            "selected_uncertainty_score",
            "selected_frontier_status",
            "decision_reason",
            "host_budget_snapshot_json",
            "result_json",
            "error_kind",
            "error_message",
            "started_at",
            "created_at",
            "updated_at",
        ]
        manifest_profiles: list[dict[str, object]] = []
        restore_readiness_counts: Counter[str] = Counter()
        total_entry_count = 0
        for row in sampled_rows:
            manifest_json = dict(getattr(row, "manifest_json", None) or {})
            entries = manifest_json.get("entries")
            if not isinstance(entries, list):
                entries = []
            valid_entries = [entry for entry in entries if isinstance(entry, dict)]
            artifact = manifest_json.get("cold_export_artifact")
            if not isinstance(artifact, dict):
                artifact = {}
            execution = manifest_json.get("hot_row_delete_execution")
            if not isinstance(execution, dict):
                execution = {}
            restore_verification_required = True
            full_restore_ready = False
            if not valid_entries:
                readiness = "blocked_empty_manifest"
            elif not artifact.get("storage_key_hash_prefix"):
                readiness = "blocked_missing_cold_artifact"
            elif execution.get("execution_status") != "hot_rows_deleted":
                readiness = "blocked_missing_delete_execution"
            else:
                readiness = "compact_restore_plan_only"
            restore_readiness_counts[readiness] += 1
            total_entry_count += len(valid_entries)
            manifest_profiles.append(
                {
                    "frontier_attempt_cold_export_manifest_id": row.id,
                    "partition_key": row.partition_key,
                    "ledger_status": row.status,
                    "manifest_digest_prefix": row.manifest_digest_prefix,
                    "restore_readiness": readiness,
                    "full_restore_ready": full_restore_ready,
                    "restore_verification_required": restore_verification_required,
                    "attempt_entry_count": len(valid_entries),
                    "attempt_id_range": {
                        "min": min(
                            (
                                entry.get("attempt_id")
                                for entry in valid_entries
                                if isinstance(entry.get("attempt_id"), int)
                                and not isinstance(entry.get("attempt_id"), bool)
                            ),
                            default=None,
                        ),
                        "max": max(
                            (
                                entry.get("attempt_id")
                                for entry in valid_entries
                                if isinstance(entry.get("attempt_id"), int)
                                and not isinstance(entry.get("attempt_id"), bool)
                            ),
                            default=None,
                        ),
                    },
                    "storage_key_hash_prefix": artifact.get("storage_key_hash_prefix"),
                    "restorable_columns": restorable_columns,
                    "non_restorable_columns": non_restorable_columns,
                    "raw_urls_returned": False,
                    "raw_storage_key_returned": False,
                }
            )
        return {
            "profile": "frontier-attempt-cold-restore-plan-v1",
            "source": "frontier_attempt_cold_export_manifests",
            "requested_limit": limit,
            "sampled_manifest_count": len(sampled_rows),
            "sample_truncated": len(rows) > limit,
            "restore_readiness_counts": dict(sorted(restore_readiness_counts.items())),
            "attempt_entry_count": total_entry_count,
            "full_restore_ready": False,
            "restore_model": {
                "current_artifact_format": "compact_jsonl_gzip",
                "restore_mode": "compact_attempt_entry_replay_only",
                "requires_prior_restore_verification_profile": True,
                "requires_full_fidelity_cold_export": True,
                "restorable_columns": restorable_columns,
                "non_restorable_columns": non_restorable_columns,
            },
            "manifest_profiles": manifest_profiles,
            "execution_policy": {
                "metadata_only": True,
                "cold_artifact_bytes_read": False,
                "hot_row_write": False,
                "hot_row_delete": False,
                "raw_storage_keys_returned": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "bounded_frontier_attempt_cold_restore_plan",
                "compact_jsonl_gzip_restore_plan_only",
                "not_restore_executor",
                "not_full_attempt_history_restore",
                "requires_full_fidelity_cold_export_before_restore",
                "payload_bytes_not_read",
                "raw_storage_keys_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def frontier_checkpoint_recovery_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        attempt_limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if isinstance(attempt_limit, bool) or attempt_limit < 1:
            raise ValueError("attempt_limit must be >= 1")
        if attempt_limit > 1000:
            raise ValueError("attempt_limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")

        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)

        ready_query = db.query(FrontierReadyQueue)
        if shard_id is not None:
            ready_query = ready_query.filter(FrontierReadyQueue.shard_id == shard_id)
        ready_rows = (
            ready_query.order_by(
                FrontierReadyQueue.updated_at.desc().nullslast(),
                FrontierReadyQueue.id.desc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_ready_rows = ready_rows[:limit]

        attempt_rows = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.updated_at.desc().nullslast(), FrontierAttempt.id.desc())
            .limit(attempt_limit + 1)
            .all()
        )
        sampled_attempts = attempt_rows[:attempt_limit]

        checkpoint_profiles = [
            self._checkpoint_recovery_ready_row_profile(row)
            for row in sampled_ready_rows
        ]
        replay_profiles = [
            self._checkpoint_recovery_attempt_profile(attempt, now=profile_now)
            for attempt in sampled_attempts
        ]

        checkpoint_status_counts = Counter(str(item["crawl_status"]) for item in checkpoint_profiles)
        replay_status_counts = Counter(str(item["attempt_status"]) for item in replay_profiles)
        claim_payload_rows = sum(1 for item in checkpoint_profiles if item["has_claim_payload"])
        row_key_evidence_rows = sum(1 for item in checkpoint_profiles if item["has_row_key_evidence"])
        replay_event_time_rows = sum(1 for item in replay_profiles if item["event_time_present"])
        replay_commit_evidence_rows = sum(1 for item in replay_profiles if item["has_result_commit_evidence"])
        replay_frontier_state_rows = sum(1 for item in replay_profiles if item["has_topic_frontier_state_id"])
        replay_lease_rows = sum(1 for item in replay_profiles if item["has_frontier_lease_id"])
        restore_blockers: list[str] = []
        if not checkpoint_profiles:
            restore_blockers.append("missing_hot_state_checkpoint_sample")
        if not replay_profiles:
            restore_blockers.append("missing_replay_tail_sample")
        if replay_profiles and replay_event_time_rows < len(replay_profiles):
            restore_blockers.append("replay_tail_event_time_gap")
        if checkpoint_profiles and row_key_evidence_rows < len(checkpoint_profiles):
            restore_blockers.append("checkpoint_row_key_evidence_gap")
        if replay_profiles and replay_commit_evidence_rows < len(replay_profiles):
            restore_blockers.append("result_commit_evidence_gap")

        return {
            "profile": "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1",
            "source": "frontier_ready_queue_and_frontier_attempts",
            "limit": limit,
            "attempt_limit": attempt_limit,
            "shard_id": shard_id,
            "sampled_at": profile_now.isoformat(),
            "checkpoint_state_sample_count": len(checkpoint_profiles),
            "checkpoint_state_sample_truncated": len(ready_rows) > limit,
            "replay_tail_sample_count": len(replay_profiles),
            "replay_tail_sample_truncated": len(attempt_rows) > attempt_limit,
            "recovery_readiness": {
                "status": "checkpoint_recovery_profile_ready" if not restore_blockers else "needs_checkpoint_recovery_evidence",
                "blockers": restore_blockers,
                "checkpoint_row_key_evidence_rate": _safe_ratio(row_key_evidence_rows, len(checkpoint_profiles)),
                "checkpoint_claim_payload_rate": _safe_ratio(claim_payload_rows, len(checkpoint_profiles)),
                "replay_tail_event_time_rate": _safe_ratio(replay_event_time_rows, len(replay_profiles)),
                "replay_tail_result_commit_evidence_rate": _safe_ratio(
                    replay_commit_evidence_rows,
                    len(replay_profiles),
                ),
                "replay_tail_frontier_state_link_rate": _safe_ratio(
                    replay_frontier_state_rows,
                    len(replay_profiles),
                ),
                "replay_tail_frontier_lease_link_rate": _safe_ratio(replay_lease_rows, len(replay_profiles)),
            },
            "checkpoint_state_status_counts": dict(sorted(checkpoint_status_counts.items())),
            "replay_tail_status_counts": dict(sorted(replay_status_counts.items())),
            "checkpoint_state_profiles": checkpoint_profiles,
            "replay_tail_profiles": replay_profiles,
            "checkpoint_recovery_contract": {
                "reference_model": "flink_checkpoint_plus_delta_change_feed_replay_tail",
                "checkpoint_state_source": "frontier_ready_queue_latest_hot_state_sample",
                "replay_tail_source": "frontier_attempts_ordered_by_updated_at_desc",
                "event_time_field": "finished_at_or_started_at_or_created_at",
                "restore_path": ["load_latest_completed_checkpoint", "replay_attempt_tail_after_checkpoint"],
                "state_key": ["url_id"],
                "partition_key": "shard_id_plus_url_id_hash",
                "raw_urls_returned": False,
                "raw_error_text_returned": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_hot_state_rows_only",
                "bounded_recent_attempts_only",
                "not_runtime_checkpoint",
                "not_checkpoint_writer",
                "not_recovery_executor",
                "not_point_in_time_correct_replay",
                "not_worker_lease",
                "not_exactly_once_guarantee",
                "not_failure_detector",
                "raw_urls_not_returned",
                "raw_error_text_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def _checkpoint_recovery_ready_row_profile(self, row: FrontierReadyQueue) -> dict[str, object]:
        row_key_json = row.row_key_json if isinstance(row.row_key_json, dict) else {}
        claim_payload = row_key_json.get("claim") if isinstance(row_key_json.get("claim"), dict) else {}
        return {
            "ready_queue_id": row.id,
            "url_id": row.url_id,
            "topic_frontier_state_id": row.topic_frontier_state_id,
            "shard_id": row.shard_id,
            "ready_bucket": row.ready_bucket,
            "crawl_status": row.crawl_status,
            "priority_score": row.priority_score,
            "topic_score_bucket": row.topic_score_bucket,
            "branch_yield_score": row.branch_yield_score,
            "has_row_key_evidence": bool(row_key_json),
            "has_claim_payload": bool(claim_payload),
            "has_canonical_hash_prefix": bool(row.canonical_hash_prefix),
            "has_host_hash_prefix": bool(row.host_hash_prefix),
            "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) is not None else None,
        }

    def _checkpoint_recovery_attempt_profile(
        self,
        attempt: FrontierAttempt,
        *,
        now: datetime,
    ) -> dict[str, object]:
        event_time = attempt.finished_at or attempt.started_at or attempt.created_at
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        result_commit = result.get("frontier_result_commit")
        commit_evidence = result_commit if isinstance(result_commit, dict) else {}
        event_lag_seconds = _ready_lag_seconds(now, event_time) if event_time is not None else None
        return {
            "frontier_attempt_id": attempt.id,
            "url_id": attempt.url_id,
            "topic_frontier_state_id": attempt.topic_frontier_state_id,
            "frontier_lease_id": attempt.frontier_lease_id,
            "crawl_job_id": attempt.crawl_job_id,
            "attempt_status": attempt.status,
            "selected_frontier_status": attempt.selected_frontier_status,
            "selected_priority": attempt.selected_priority,
            "selected_topic_score_bucket": _topic_score_bucket(attempt.selected_topic_score),
            "event_time": event_time.isoformat() if event_time is not None else None,
            "event_lag_seconds": event_lag_seconds,
            "event_time_present": event_time is not None,
            "has_topic_frontier_state_id": attempt.topic_frontier_state_id is not None,
            "has_frontier_lease_id": attempt.frontier_lease_id is not None,
            "has_result_json": bool(result),
            "has_result_commit_evidence": bool(commit_evidence),
            "has_error_kind_bucket": bool(attempt.error_kind),
        }

    def _ready_queue_worker_commit_ready_row_profile(
        self,
        row: FrontierReadyQueue,
        *,
        now: datetime,
    ) -> dict[str, object]:
        row_key_json = row.row_key_json if isinstance(row.row_key_json, dict) else {}
        claim = row_key_json.get("claim")
        claim_payload = claim if isinstance(claim, dict) else {}
        worker_claim_evidence = claim_payload.get("worker_claim_evidence")
        claimed_at = self._parse_iso_datetime(claim_payload.get("claimed_at"))
        return {
            "ready_queue_id": row.id,
            "url_id": row.url_id,
            "shard_id": row.shard_id,
            "crawl_status": row.crawl_status,
            "claim_status": str(claim_payload.get("status") or "missing"),
            "has_claim_payload": bool(claim_payload),
            "has_worker_claim_evidence": isinstance(worker_claim_evidence, dict),
            "has_frontier_lease_id": claim_payload.get("frontier_lease_id") is not None,
            "has_frontier_attempt_id": claim_payload.get("frontier_attempt_id") is not None,
            "has_crawl_job_id": claim_payload.get("crawl_job_id") is not None,
            "claim_age_seconds": _ready_lag_seconds(now, claimed_at),
        }

    def _ready_queue_worker_commit_attempt_profile(
        self,
        attempt: FrontierAttempt,
        *,
        ledger_attempt_ids: set[int],
    ) -> dict[str, object]:
        result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
        result_commit = result.get("frontier_result_commit")
        evidence = result_commit if isinstance(result_commit, dict) else {}
        commit_key = evidence.get("commit_key")
        commit_key_digest_prefix = None
        if isinstance(commit_key, str) and commit_key:
            commit_key_digest_prefix = hashlib.sha256(commit_key.encode("utf-8")).hexdigest()[:16]
        attempt_id = getattr(attempt, "id", None)
        return {
            "frontier_attempt_id": attempt_id,
            "url_id": attempt.url_id,
            "frontier_lease_id": attempt.frontier_lease_id,
            "attempt_status": attempt.status,
            "has_result_commit_evidence": bool(evidence),
            "has_commit_key": isinstance(commit_key, str) and bool(commit_key) and "unknown" not in commit_key,
            "commit_key_digest_prefix": commit_key_digest_prefix,
            "ledger_status": evidence.get("ledger_status") if isinstance(evidence.get("ledger_status"), str) else None,
            "has_ledger_status": isinstance(evidence.get("ledger_status"), str),
            "has_frontier_result_commit_id": evidence.get("frontier_result_commit_id") is not None,
            "has_frontier_result_commit_ledger_row": (
                attempt_id is not None and int(attempt_id) in ledger_attempt_ids
            ),
        }

    def _parse_iso_datetime(self, value: object) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed

    def _empty_ready_queue_claim_pressure_profile(
        self,
        *,
        limit: int,
        shard_id: int | None,
        now: datetime,
        claim_order_policy: dict[str, object],
    ) -> dict[str, object]:
        return {
            "profile": "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1",
            "source": "frontier_ready_queue",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": now.isoformat(),
            "sampled_count": 0,
            "sample_truncated": False,
            "claim_order_policy": claim_order_policy,
            "claimability_counts": {},
            "reason_counts": {},
            "single_row_dequeue_readiness": {
                "profile": "solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1",
                "top_candidate_claimable": False,
                "claimable_within_sample": False,
                "first_claimable_position": None,
                "would_single_row_dequeue_stall_on_top_candidate": False,
                "bounded_scan_required_to_find_first_claimable": False,
            },
            "candidate_profiles": [],
            "limitations": [
                "read_only_pressure_profile",
                "bounded_ready_rows_only",
                "not_live_claim",
                "not_row_lock",
                "not_queue_mutation",
                "not_single_sql_dequeue_update",
                "raw_urls_not_returned",
            ],
        }

    def _ready_queue_claim_pressure_candidate_profile(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        worker_id: str | None,
        worker_lease_generation: int | None,
        now: datetime,
    ) -> dict[str, object]:
        claimability, reason = self._ready_queue_claim_pressure_candidate_status(
            db,
            ready_row=ready_row,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            now=now,
        )
        return {
            "ready_queue_id": ready_row.id,
            "url_id": ready_row.url_id,
            "shard_id": ready_row.shard_id,
            "ready_bucket": ready_row.ready_bucket,
            "ready_at": ready_row.ready_at.isoformat() if ready_row.ready_at else None,
            "crawl_status": ready_row.crawl_status,
            "priority_score": ready_row.priority_score,
            "topic_score_bucket": int(getattr(ready_row, "topic_score_bucket", 0) or 0),
            "branch_yield_score": int(getattr(ready_row, "branch_yield_score", 0) or 0),
            "claimability": claimability,
            "reason": reason,
        }

    def _ready_queue_claim_pressure_candidate_status(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        worker_id: str | None,
        worker_lease_generation: int | None,
        now: datetime,
    ) -> tuple[str, str | None]:
        worker_claim_evidence = self._ready_queue_worker_claim_evidence(
            db,
            ready_row=ready_row,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            now=now,
        )
        if worker_id is not None and worker_claim_evidence is None:
            return "blocked", "worker-lease-mismatch"

        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == ready_row.url_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return "stale", "url-missing-or-deleted"

        domain_policy_suppression = _domain_policy_suppression(row.apex_domain)
        if domain_policy_suppression is not None:
            return "stale", domain_policy_suppression

        domain_cooldown_until = getattr(row.apex_domain, "cooldown_until", None)
        if isinstance(domain_cooldown_until, datetime) and domain_cooldown_until > now:
            return "blocked", "domain-cooldown"

        frontier_state = row.frontier_state
        if frontier_state is not None:
            suppression_reason = getattr(frontier_state, "suppression_reason", None)
            if isinstance(suppression_reason, str) and suppression_reason.strip():
                return "stale", suppression_reason.strip()
            frontier_status = str(getattr(frontier_state, "crawl_status", "") or "").strip()
            if frontier_status and frontier_status not in {"queued", "retry", "revisit"}:
                return "stale", f"frontier-status-{frontier_status}"
            frontier_next_eligible_at = getattr(frontier_state, "next_eligible_at", None)
            if isinstance(frontier_next_eligible_at, datetime) and frontier_next_eligible_at > now:
                return "blocked", "frontier-next-eligible-at"

        host_budget_state = (
            db.query(HostBudgetState)
            .filter(HostBudgetState.apex_domain_id == row.apex_domain.id)
            .one_or_none()
        )
        if isinstance(host_budget_state, HostBudgetState):
            if not self._host_budget_policy_allows(host_budget_state, now=now):
                return "blocked", "host-budget-policy"
            if not self._host_budget_has_capacity(host_budget_state):
                return "blocked", "host-budget-capacity"
        return "claimable", None

    def frontier_ready_queue_lag_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 10_000:
            raise ValueError("limit must be <= 10000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        ready_at_lte = now or datetime.now(UTC)
        if ready_at_lte.tzinfo is None:
            ready_at_lte = ready_at_lte.replace(tzinfo=UTC)
        query = db.query(FrontierReadyQueue).filter(
            FrontierReadyQueue.ready_at <= ready_at_lte,
            FrontierReadyQueue.eligible_by_domain.is_(True),
            FrontierReadyQueue.suppression_hint.is_(None),
            FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
        )
        if shard_id is not None:
            query = query.filter(FrontierReadyQueue.shard_id == shard_id)
        rows = (
            query.order_by(
                FrontierReadyQueue.ready_at.asc(),
                FrontierReadyQueue.shard_id.asc(),
                FrontierReadyQueue.ready_bucket.asc(),
                FrontierReadyQueue.priority_desc.asc(),
                FrontierReadyQueue.url_id.asc(),
            )
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        ready_times = [_aware_datetime(row.ready_at) for row in sampled_rows if row.ready_at is not None]
        oldest_ready_at = min(ready_times) if ready_times else None
        newest_ready_at = max(ready_times) if ready_times else None
        shard_profiles = self._ready_queue_lag_shard_profiles(sampled_rows, ready_at_lte, limit=limit)
        bucket_profiles = self._ready_queue_lag_bucket_profiles(sampled_rows, ready_at_lte, limit=limit)
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
            "source": "frontier_ready_queue",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": ready_at_lte.isoformat(),
            "ready_row_sample_limit": limit,
            "ready_row_sample_count": len(sampled_rows),
            "ready_row_sample_truncated": len(rows) > limit,
            "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
            "newest_ready_at": newest_ready_at.isoformat() if newest_ready_at is not None else None,
            "oldest_ready_lag_seconds": _ready_lag_seconds(ready_at_lte, oldest_ready_at),
            "newest_ready_lag_seconds": _ready_lag_seconds(ready_at_lte, newest_ready_at),
            "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in sampled_rows).items())),
            "shard_profile_limit": limit,
            "shard_profile_count": len(shard_profiles),
            "shard_profiles_truncated": len(shard_profiles) < len({int(row.shard_id) for row in sampled_rows}),
            "shard_profiles": shard_profiles,
            "ready_bucket_profile_limit": limit,
            "ready_bucket_profile_count": len(bucket_profiles),
            "ready_bucket_profiles_truncated": len(bucket_profiles)
            < len({(int(row.shard_id), int(row.ready_bucket)) for row in sampled_rows}),
            "ready_bucket_profiles": bucket_profiles,
            "limitations": [
                "compact_profile_only",
                "bounded_ready_rows_only",
                "not_exact_queue_depth",
                "not_throughput_metric",
                "not_worker_lease",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_alert_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        thresholds = {
            "ready_row_sample_count_warning_threshold": ready_row_sample_count_warning_threshold,
            "ready_row_sample_count_critical_threshold": ready_row_sample_count_critical_threshold,
            "oldest_ready_lag_warning_seconds": oldest_ready_lag_warning_seconds,
            "oldest_ready_lag_critical_seconds": oldest_ready_lag_critical_seconds,
            "ready_row_sample_truncated_warning_threshold": ready_row_sample_truncated_warning_threshold,
            "ready_row_sample_truncated_critical_threshold": ready_row_sample_truncated_critical_threshold,
        }
        for name, value in thresholds.items():
            _validate_alert_threshold(value, name=name)
        for warning_name, critical_name in (
            ("ready_row_sample_count_warning_threshold", "ready_row_sample_count_critical_threshold"),
            ("oldest_ready_lag_warning_seconds", "oldest_ready_lag_critical_seconds"),
            (
                "ready_row_sample_truncated_warning_threshold",
                "ready_row_sample_truncated_critical_threshold",
            ),
        ):
            if thresholds[warning_name] > thresholds[critical_name]:
                raise ValueError(f"{warning_name} must be <= {critical_name}")

        lag_profile = self.frontier_ready_queue_lag_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            now=now,
        )
        sampled_ready_rows = int(lag_profile["ready_row_sample_count"])
        oldest_ready_lag_seconds = int(lag_profile.get("oldest_ready_lag_seconds") or 0)
        ready_row_sample_truncated = 1 if lag_profile.get("ready_row_sample_truncated") is True else 0
        alert_specs = [
            (
                "sampled_ready_queue_rows",
                sampled_ready_rows,
                ready_row_sample_count_warning_threshold,
                ready_row_sample_count_critical_threshold,
            ),
            (
                "oldest_ready_queue_lag_seconds",
                oldest_ready_lag_seconds,
                oldest_ready_lag_warning_seconds,
                oldest_ready_lag_critical_seconds,
            ),
            (
                "ready_queue_lag_sample_truncated",
                ready_row_sample_truncated,
                ready_row_sample_truncated_warning_threshold,
                ready_row_sample_truncated_critical_threshold,
            ),
        ]
        severity_order = {"ok": 0, "warning": 1, "critical": 2}
        alert_status = "ok"
        alert_counts = {"ok": 0, "warning": 0, "critical": 0}
        alerts: list[dict[str, object]] = []
        for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
            severity = _severity_for_thresholds(
                observed_value,
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
            )
            alert_counts[severity] += 1
            if severity_order[severity] > severity_order[alert_status]:
                alert_status = severity
            alerts.append(
                {
                    "alert_name": alert_name,
                    "severity": severity,
                    "observed_value": observed_value,
                    "warning_threshold": warning_threshold,
                    "critical_threshold": critical_threshold,
                    "source": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
                }
            )

        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-alert-profile-v1",
            "source": "frontier_ready_queue",
            "as_of": lag_profile["ready_at_lte"],
            "alert_status": alert_status,
            "alert_counts": alert_counts,
            "alerts": alerts,
            "thresholds": thresholds,
            "lag_summary": {
                "ready_row_sample_count": sampled_ready_rows,
                "ready_row_sample_truncated": lag_profile["ready_row_sample_truncated"],
                "oldest_ready_lag_seconds": oldest_ready_lag_seconds,
                "newest_ready_lag_seconds": lag_profile["newest_ready_lag_seconds"],
                "status_counts": lag_profile["status_counts"],
                "shard_profile_count": lag_profile["shard_profile_count"],
                "ready_bucket_profile_count": lag_profile["ready_bucket_profile_count"],
            },
            "sample_coverage": {
                "limit": lag_profile["limit"],
                "shard_id": lag_profile["shard_id"],
                "observed_at": lag_profile["ready_at_lte"],
                "sample_count": sampled_ready_rows,
                "truncated": lag_profile["ready_row_sample_truncated"],
            },
            "execution_policy": {
                "metadata_only": True,
                "bounded_ready_queue_scan": True,
                "queue_mutation": False,
                "row_lock": False,
                "worker_lease_required": False,
                "raw_urls_returned": False,
                "derived_from_lag_profile": True,
            },
            "limitations": [
                "bounded_frontier_ready_queue_lag_alert_profile",
                "derived_from_frontier_ready_queue_lag_profile",
                "compact_profile_only",
                "bounded_ready_rows_only",
                "not_exact_queue_depth",
                "not_throughput_metric",
                "not_worker_lease",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_runbook_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        alert_profile = self.frontier_ready_queue_lag_alert_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
            now=now,
        )
        alerts = alert_profile.get("alerts")
        recommended_actions: list[dict[str, object]] = []
        action_counts = {"warning": 0, "critical": 0, "unknown": 0}
        if isinstance(alerts, list):
            for alert in alerts:
                if not isinstance(alert, dict):
                    continue
                severity = str(alert.get("severity") or "unknown")
                if severity == "ok":
                    continue
                if severity not in action_counts:
                    severity = "unknown"
                action_counts[severity] += 1
                alert_name = str(alert.get("alert_name") or "unknown")
                action = _FRONTIER_READY_QUEUE_LAG_RUNBOOK_ACTIONS.get(
                    alert_name,
                    {
                        "recommended_action": "inspect_frontier_ready_queue_lag",
                        "operator_steps": [
                            "run_frontier_ready_queue_lag_profile",
                            "review_low_cardinality_lag_summary",
                        ],
                        "related_cli": ["frontier-worker-daemon"],
                        "related_api": ["GET /api/frontier/ready-queue/lag-profile"],
                    },
                )
                recommended_actions.append(
                    {
                        "alert_name": alert_name,
                        "severity": severity,
                        "observed_value": alert.get("observed_value"),
                        "warning_threshold": alert.get("warning_threshold"),
                        "critical_threshold": alert.get("critical_threshold"),
                        "recommended_action": action["recommended_action"],
                        "operator_steps": action["operator_steps"],
                        "related_cli": action["related_cli"],
                        "related_api": action["related_api"],
                        "automation_policy": {
                            "auto_remediation": False,
                            "requires_operator_review": True,
                        },
                    }
                )

        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-runbook-profile-v1",
            "source": "frontier_ready_queue_lag_alert_profile",
            "as_of": alert_profile.get("as_of"),
            "runbook_status": alert_profile.get("alert_status"),
            "action_counts": action_counts,
            "recommended_action_count": len(recommended_actions),
            "recommended_actions": recommended_actions,
            "alert_summary": {
                "alert_status": alert_profile.get("alert_status"),
                "alert_counts": alert_profile.get("alert_counts"),
                "lag_summary": alert_profile.get("lag_summary"),
            },
            "sample_coverage": alert_profile.get("sample_coverage"),
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_lag_alert_profile": True,
                "queue_mutation": False,
                "row_lock": False,
                "worker_process_probe": False,
                "auto_remediation": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_runbook_profile",
                "metadata_only_runbook_profile",
                "derived_from_frontier_ready_queue_lag_alert_profile",
                "operator_guidance_only",
                "bounded_ready_rows_only",
                "not_exact_queue_depth",
                "not_throughput_metric",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_auto_remediation",
                "not_worker_process_probe",
                "not_worker_lease",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_prometheus_metrics(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        runbook_profile = self.frontier_ready_queue_lag_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
            now=now,
        )
        status = str(runbook_profile.get("runbook_status") or "unknown")
        status_value = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
        action_counts = runbook_profile.get("action_counts")
        if not isinstance(action_counts, dict):
            action_counts = {}
        alert_summary = runbook_profile.get("alert_summary")
        if not isinstance(alert_summary, dict):
            alert_summary = {}
        lag_summary = alert_summary.get("lag_summary")
        if not isinstance(lag_summary, dict):
            lag_summary = {}
        sample_coverage = runbook_profile.get("sample_coverage")
        if not isinstance(sample_coverage, dict):
            sample_coverage = {}

        lines = [
            "# profile: nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1",
            "# limitations: minimal_prometheus_text_snapshot,low_cardinality_metrics_only,not_prometheus_rule_engine,raw_urls_not_returned",
            "# HELP webarchiver_frontier_ready_queue_lag_runbook_status Frontier ready queue lag runbook status (0 ok, 1 warning, 2 critical, -1 unknown).",
            "# TYPE webarchiver_frontier_ready_queue_lag_runbook_status gauge",
            _prometheus_metric_line("webarchiver_frontier_ready_queue_lag_runbook_status", status_value),
            "# HELP webarchiver_frontier_ready_queue_lag_runbook_actions_total Frontier ready queue lag recommended action count by severity.",
            "# TYPE webarchiver_frontier_ready_queue_lag_runbook_actions_total gauge",
        ]
        for severity in ("warning", "critical", "unknown"):
            lines.append(
                _prometheus_metric_line(
                    "webarchiver_frontier_ready_queue_lag_runbook_actions_total",
                    _safe_int(action_counts.get(severity)),
                    {"severity": severity},
                )
            )
        lines.extend(
            [
                "# HELP webarchiver_frontier_ready_queue_lag_sampled_rows Ready queue rows in the bounded lag sample.",
                "# TYPE webarchiver_frontier_ready_queue_lag_sampled_rows gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_ready_queue_lag_sampled_rows",
                    _safe_int(lag_summary.get("ready_row_sample_count")),
                ),
                "# HELP webarchiver_frontier_ready_queue_oldest_ready_lag_seconds Oldest ready queue lag in the bounded sample.",
                "# TYPE webarchiver_frontier_ready_queue_oldest_ready_lag_seconds gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_ready_queue_oldest_ready_lag_seconds",
                    _safe_int(lag_summary.get("oldest_ready_lag_seconds")),
                ),
                "# HELP webarchiver_frontier_ready_queue_lag_sample_truncated Whether the bounded lag sample was truncated.",
                "# TYPE webarchiver_frontier_ready_queue_lag_sample_truncated gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_ready_queue_lag_sample_truncated",
                    1 if lag_summary.get("ready_row_sample_truncated") is True else 0,
                ),
                "# HELP webarchiver_frontier_ready_queue_lag_sample_limit Bounded ready queue sample limit used to derive this snapshot.",
                "# TYPE webarchiver_frontier_ready_queue_lag_sample_limit gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_ready_queue_lag_sample_limit",
                    _safe_int(sample_coverage.get("limit")),
                ),
            ]
        )
        text = "\n".join(lines) + "\n"
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1",
            "source": "frontier_ready_queue_lag_runbook_profile",
            "as_of": runbook_profile.get("as_of"),
            "content_type": "text/plain; version=0.0.4",
            "text": text,
            "line_count": len(lines),
            "runbook_status": status,
            "action_counts": action_counts,
            "sample_coverage": runbook_profile.get("sample_coverage"),
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_lag_runbook_profile": True,
                "low_cardinality_metrics_only": True,
                "queue_mutation": False,
                "row_lock": False,
                "worker_process_probe": False,
                "metrics_push": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_prometheus_metrics",
                "minimal_prometheus_text_snapshot",
                "low_cardinality_metrics_only",
                "derived_from_frontier_ready_queue_lag_runbook_profile",
                "bounded_ready_rows_only",
                "not_exact_queue_depth",
                "not_throughput_metric",
                "not_prometheus_rule_engine",
                "not_opentelemetry_exporter",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_prometheus_alert_rules(self) -> dict[str, object]:
        text = "\n".join(
            [
                "# profile: nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1",
                "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
                "groups:",
                "- name: webarchiver.frontier_ready_queue_lag",
                "  rules:",
                "  - alert: WebArchiverFrontierReadyQueueLagCritical",
                "    expr: webarchiver_frontier_ready_queue_lag_runbook_status >= 2",
                "    for: 2m",
                "    labels:",
                "      severity: critical",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier ready queue lag is critical",
                "      description: Ready queue lag has critical sampled row, oldest lag, or sample truncation pressure.",
                "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
                "  - alert: WebArchiverFrontierReadyQueueLagWarning",
                "    expr: webarchiver_frontier_ready_queue_lag_runbook_status == 1",
                "    for: 5m",
                "    labels:",
                "      severity: warning",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier ready queue lag needs review",
                "      description: Ready queue lag has warning-level sampled row or oldest lag pressure.",
                "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
                "  - alert: WebArchiverFrontierReadyQueueLagSampleTruncated",
                "    expr: webarchiver_frontier_ready_queue_lag_sample_truncated > 0",
                "    for: 5m",
                "    labels:",
                "      severity: warning",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier ready queue lag sample is truncated",
                "      description: The bounded lag sample is truncated; use shard filters or a larger limit before treating it as queue depth.",
                "      runbook: GET /api/frontier/ready-queue/lag-runbook-profile",
            ]
        ) + "\n"
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1",
            "source": "frontier_ready_queue_lag_prometheus_metrics",
            "content_type": "application/yaml",
            "text": text,
            "rule_count": 3,
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "database_read": False,
                "prometheus_rule_execution": False,
                "notification_delivery": False,
                "queue_mutation": False,
                "row_lock": False,
                "worker_process_probe": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_prometheus_alert_rules",
                "prometheus_alert_rule_template",
                "derived_from_frontier_ready_queue_lag_prometheus_metrics",
                "not_prometheus_rule_engine",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_webhook_payload_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        min_status: str = "warning",
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if min_status not in {"warning", "critical"}:
            raise ValueError("min_status must be warning or critical")
        runbook_profile = self.frontier_ready_queue_lag_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
            now=now,
        )
        status = str(runbook_profile.get("runbook_status") or "unknown")
        status_rank = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
        min_status_rank = {"warning": 1, "critical": 2}[min_status]
        delivery_recommended = status_rank >= min_status_rank
        payload = {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1",
            "source": "frontier_ready_queue_lag_runbook_profile",
            "alert_status": status,
            "min_status": min_status,
            "delivery_recommended": delivery_recommended,
            "recommended_action_count": runbook_profile.get("recommended_action_count"),
            "action_counts": runbook_profile.get("action_counts"),
            "recommended_actions": runbook_profile.get("recommended_actions"),
            "alert_summary": runbook_profile.get("alert_summary"),
            "sample_coverage": runbook_profile.get("sample_coverage"),
            "related_profiles": {
                "lag_profile": "GET /api/frontier/ready-queue/lag-profile",
                "alert_profile": "GET /api/frontier/ready-queue/lag-alert-profile",
                "runbook_profile": "GET /api/frontier/ready-queue/lag-runbook-profile",
                "metrics_profile": "GET /api/frontier/ready-queue/lag-prometheus-metrics",
            },
            "delivery_boundaries": {
                "low_cardinality_payload_only": True,
                "webhook_url_included": False,
                "raw_urls_included": False,
                "raw_hosts_included": False,
                "worker_identity_included": False,
                "shard_dimension_included": False,
                "ready_bucket_dimension_included": False,
                "claim_tokens_included": False,
                "payload_bytes_included": False,
                "notification_delivery_performed": False,
            },
        }
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-profile-v1",
            "source": "frontier_ready_queue_lag_runbook_profile",
            "as_of": runbook_profile.get("as_of"),
            "delivery_recommended": delivery_recommended,
            "payload": payload,
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_lag_runbook_profile": True,
                "low_cardinality_payload_only": True,
                "webhook_url_accepted": False,
                "notification_delivery": False,
                "queue_mutation": False,
                "row_lock": False,
                "worker_process_probe": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_webhook_payload_profile",
                "low_cardinality_notification_payload",
                "payload_preview_only",
                "derived_from_frontier_ready_queue_lag_runbook_profile",
                "not_webhook_sender",
                "not_notification_delivery",
                "not_notification_retry_queue",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation_system",
                "not_worker_process_probe",
                "not_worker_lease",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_notification_enqueue_preview(
        self,
        db: Session,
        *,
        target_key: str = "default",
        limit: int = 1000,
        shard_id: int | None = None,
        min_status: str = "warning",
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        target_key_text = _required_low_cardinality_text(target_key, field_name="target_key")
        preview_now = now or datetime.now(UTC)
        if preview_now.tzinfo is None:
            preview_now = preview_now.replace(tzinfo=UTC)
        payload_profile = self.frontier_ready_queue_lag_webhook_payload_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
            now=preview_now,
        )
        payload = payload_profile.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        alert_status = str(payload.get("alert_status") or "unknown")
        recommended_action_count = _safe_int(payload.get("recommended_action_count"))
        hour_bucket = preview_now.astimezone(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
        notification_key_payload = {
            "target_key": target_key_text,
            "min_status": min_status,
            "alert_status": alert_status,
            "recommended_action_count": recommended_action_count,
            "hour_bucket": hour_bucket,
        }
        notification_key_digest = hashlib.sha256(
            json.dumps(notification_key_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        enqueue_recommended = bool(payload_profile.get("delivery_recommended"))
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-enqueue-preview-v1",
            "source": "frontier_ready_queue_lag_webhook_payload_profile",
            "as_of": preview_now.isoformat(),
            "target_key": target_key_text,
            "notification_kind": "frontier_ready_queue_lag",
            "enqueue_recommended": enqueue_recommended,
            "enqueue_result_preview": "would_enqueue" if enqueue_recommended else "skipped_below_threshold",
            "notification_key_hash_prefix": notification_key_digest[:16],
            "notification_key_returned": False,
            "notification_key_basis": {
                "target_key": target_key_text,
                "min_status": min_status,
                "alert_status": alert_status,
                "recommended_action_count": recommended_action_count,
                "hour_bucket": hour_bucket,
            },
            "payload_profile": payload_profile.get("profile"),
            "payload": payload,
            "delivery_metadata_preview": {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-metadata-v1",
                "target_key": target_key_text,
                "webhook_url_persisted": False,
                "webhook_url_returned": False,
                "payload_body_returned": True,
                "created_from_payload_profile": payload_profile.get("profile"),
            },
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "durable_queue_write": False,
                "notification_delivery": False,
                "webhook_url_accepted": False,
                "webhook_url_persisted": False,
                "notification_key_returned": False,
                "queue_mutation": False,
                "row_lock": False,
                "worker_process_probe": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_enqueue_preview",
                "enqueue_preview_only",
                "durable_notification_queue_not_written",
                "low_cardinality_notification_payload",
                "notification_key_hash_only_returned",
                "not_webhook_sender",
                "not_notification_delivery",
                "not_notification_retry_queue",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_lease",
                "not_queue_mutation",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_notification_enqueue(
        self,
        db: Session,
        *,
        target_key: str = "default",
        limit: int = 1000,
        shard_id: int | None = None,
        min_status: str = "warning",
        max_attempts: int = 3,
        ready_row_sample_count_warning_threshold: int = 1,
        ready_row_sample_count_critical_threshold: int = 10_000,
        oldest_ready_lag_warning_seconds: int = 300,
        oldest_ready_lag_critical_seconds: int = 1800,
        ready_row_sample_truncated_warning_threshold: int = 1,
        ready_row_sample_truncated_critical_threshold: int = 1,
        now: datetime | None = None,
    ) -> dict[str, object]:
        target_key_text = _required_low_cardinality_text(target_key, field_name="target_key")
        if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        enqueue_now = now or datetime.now(UTC)
        if enqueue_now.tzinfo is None:
            enqueue_now = enqueue_now.replace(tzinfo=UTC)
        payload_profile = self.frontier_ready_queue_lag_webhook_payload_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
            now=enqueue_now,
        )
        payload = payload_profile.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if not payload.get("delivery_recommended"):
            return self._frontier_ready_queue_lag_notification_enqueue_response(
                enqueue_result="skipped_below_threshold",
                row=None,
                target_key=target_key_text,
                payload=payload,
            )

        if _is_sqlalchemy_session(db):
            result = self._frontier_ready_queue_lag_notification_enqueue_response(
                enqueue_result="skipped_removed_queue",
                row=None,
                target_key=target_key_text,
                payload=payload,
            )
            result["removed_table"] = "frontier_ready_queue_lag_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["durable_notification_queue"] = False
            result["execution_policy"]["delivery_ledger"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "frontier_notification_queue_table_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result

        alert_status = str(payload.get("alert_status") or "unknown")
        recommended_action_count = _safe_int(payload.get("recommended_action_count"))
        hour_bucket = enqueue_now.astimezone(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
        notification_key_payload = {
            "target_key": target_key_text,
            "min_status": min_status,
            "alert_status": alert_status,
            "recommended_action_count": recommended_action_count,
            "hour_bucket": hour_bucket,
        }
        notification_digest = hashlib.sha256(
            json.dumps(notification_key_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:32]
        notification_key = f"frontier-ready-queue-lag:{notification_digest}"
        existing = (
            db.query(FrontierReadyQueueLagNotification)
            .filter(FrontierReadyQueueLagNotification.notification_key == notification_key)
            .one_or_none()
        )
        if existing is not None:
            return self._frontier_ready_queue_lag_notification_enqueue_response(
                enqueue_result="skipped_existing_notification",
                row=existing,
                target_key=target_key_text,
                payload=payload,
            )

        row = FrontierReadyQueueLagNotification(
            notification_key=notification_key,
            target_key=target_key_text,
            notification_kind="frontier_ready_queue_lag",
            status="pending",
            min_status=str(payload.get("min_status") or min_status),
            alert_status=alert_status,
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=enqueue_now,
            payload_json=payload,
            delivery_json={
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-metadata-v1",
                "target_key": target_key_text,
                "webhook_url_persisted": False,
                "webhook_url_returned": False,
                "created_from_payload_profile": payload_profile.get("profile"),
            },
        )
        db.add(row)
        db.flush()
        return self._frontier_ready_queue_lag_notification_enqueue_response(
            enqueue_result="enqueued",
            row=row,
            target_key=target_key_text,
            payload=payload,
        )

    def _frontier_ready_queue_lag_notification_enqueue_response(
        self,
        *,
        enqueue_result: str,
        row: FrontierReadyQueueLagNotification | None,
        target_key: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-enqueue-v1",
            "source": "frontier_ready_queue_lag_webhook_payload_profile",
            "enqueue_result": enqueue_result,
            "enqueued_notification_count": 1 if enqueue_result == "enqueued" else 0,
            "notification_id": getattr(row, "id", None) if row is not None else None,
            "notification_key_hash_prefix": notification_key_hash_prefix,
            "notification_key_returned": False,
            "target_key": target_key,
            "notification_required": bool(payload.get("delivery_recommended")),
            "alert_status": payload.get("alert_status"),
            "min_status": payload.get("min_status"),
            "payload_profile": payload.get("profile"),
            "execution_policy": {
                "durable_notification_queue": True,
                "delivery_ledger": True,
                "webhook_url_persisted": False,
                "webhook_url_required_at_delivery_time": True,
                "notification_delivery": False,
                "queue_mutation": enqueue_result == "enqueued",
                "row_lock": False,
                "worker_process_probe": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
                "raw_urls_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_enqueue",
                "low_cardinality_notification_payload",
                "webhook_url_required_at_delivery_time",
                "not_raw_webhook_url_store",
                "notification_key_hash_only_returned",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_auto_remediation",
                "not_worker_process_probe",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_notification_queue_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        target_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 10_000)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            return _removed_frontier_notification_queue_payload(
                profile="nats-jetstream-inspired-frontier-ready-queue-lag-notification-queue-profile-v1",
                source="frontier_ready_queue_lag_webhook_payload_profile",
                removed_table="frontier_ready_queue_lag_notifications",
                limit=bounded_limit,
                target_key=target_key_text,
                now=profile_now,
            )
        query = db.query(FrontierReadyQueueLagNotification)
        if target_key_text is not None:
            query = query.filter(FrontierReadyQueueLagNotification.target_key == target_key_text)
        rows = (
            query.order_by(
                FrontierReadyQueueLagNotification.next_attempt_at.asc(),
                FrontierReadyQueueLagNotification.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sample_rows = rows[:bounded_limit]
        status_counts: dict[str, int] = {}
        alert_status_counts: dict[str, int] = {}
        notification_kind_counts: dict[str, int] = {}
        error_kind_counts: dict[str, int] = {}
        http_status_counts: dict[str, int] = {}
        pending_due_count = 0
        pending_delayed_count = 0
        retry_pending_count = 0
        sent_count = 0
        failed_count = 0
        oldest_due_age_seconds: int | None = None
        notification_profiles: list[dict[str, object]] = []
        for row in sample_rows:
            status = _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown")
            alert_status = _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown")
            notification_kind = _compact_low_cardinality_value(
                getattr(row, "notification_kind", None),
                fallback="unknown",
            )
            _increment_counter(status_counts, status)
            _increment_counter(alert_status_counts, alert_status)
            _increment_counter(notification_kind_counts, notification_kind)
            error_kind = _compact_low_cardinality_value(
                getattr(row, "last_error_kind", None),
                fallback="",
                max_length=120,
            )
            if error_kind:
                _increment_counter(error_kind_counts, error_kind)
            http_status = getattr(row, "last_http_status", None)
            if isinstance(http_status, int) and not isinstance(http_status, bool):
                _increment_counter(http_status_counts, str(http_status))

            attempt_count = _safe_int(getattr(row, "attempt_count", 0))
            max_attempts = _safe_int(getattr(row, "max_attempts", 0))
            next_attempt_at = getattr(row, "next_attempt_at", None)
            seconds_until_next_attempt = None
            due_lag_seconds = None
            if isinstance(next_attempt_at, datetime):
                if next_attempt_at.tzinfo is None:
                    next_attempt_at = next_attempt_at.replace(tzinfo=UTC)
                seconds_until_next_attempt = int((next_attempt_at - profile_now).total_seconds())
                if status == "pending":
                    if next_attempt_at <= profile_now:
                        pending_due_count += 1
                        due_lag_seconds = max(0, int((profile_now - next_attempt_at).total_seconds()))
                        oldest_due_age_seconds = max(oldest_due_age_seconds or 0, due_lag_seconds)
                    else:
                        pending_delayed_count += 1
                    if attempt_count > 0:
                        retry_pending_count += 1
            elif status == "pending":
                pending_delayed_count += 1

            if status == "sent":
                sent_count += 1
            elif status == "failed":
                failed_count += 1

            notification_key = getattr(row, "notification_key", None)
            notification_key_hash_prefix = (
                hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
                if isinstance(notification_key, str) and notification_key
                else None
            )
            payload_json = getattr(row, "payload_json", None)
            delivery_json = getattr(row, "delivery_json", None)
            payload_profile = payload_json.get("profile") if isinstance(payload_json, dict) else None
            delivery_profile = delivery_json.get("profile") if isinstance(delivery_json, dict) else None
            notification_profiles.append(
                {
                    "notification_id": getattr(row, "id", None),
                    "notification_key_hash_prefix": notification_key_hash_prefix,
                    "notification_key_returned": False,
                    "target_key": getattr(row, "target_key", None),
                    "notification_kind": notification_kind,
                    "status": status,
                    "min_status": _compact_low_cardinality_value(getattr(row, "min_status", None), fallback="unknown"),
                    "alert_status": alert_status,
                    "attempt_count": attempt_count,
                    "max_attempts": max_attempts,
                    "seconds_until_next_attempt": seconds_until_next_attempt,
                    "due_lag_seconds": due_lag_seconds,
                    "last_http_status": http_status if isinstance(http_status, int) and not isinstance(http_status, bool) else None,
                    "last_error_kind": error_kind or None,
                    "payload_profile": payload_profile,
                    "delivery_profile": delivery_profile,
                    "webhook_url_returned": False,
                    "claim_token_returned": False,
                    "payload_body_returned": False,
                    "raw_url_returned": False,
                }
            )
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-queue-profile-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "as_of": profile_now.isoformat(),
            "limit": bounded_limit,
            "target_key_filter": target_key_text,
            "notification_count": len(sample_rows),
            "notification_truncated": len(rows) > bounded_limit,
            "status_counts": dict(sorted(status_counts.items())),
            "alert_status_counts": dict(sorted(alert_status_counts.items())),
            "notification_kind_counts": dict(sorted(notification_kind_counts.items())),
            "error_kind_counts": dict(sorted(error_kind_counts.items())),
            "http_status_counts": dict(sorted(http_status_counts.items())),
            "delivery_summary": {
                "pending_due_count": pending_due_count,
                "pending_delayed_count": pending_delayed_count,
                "retry_pending_count": retry_pending_count,
                "sent_count": sent_count,
                "failed_count": failed_count,
                "oldest_due_age_seconds": oldest_due_age_seconds,
            },
            "notifications": notification_profiles,
            "profile_policy": {
                "metadata_only_notification_queue_sample": True,
                "bounded_lag_summary": True,
                "reads_payload_body": False,
                "returns_webhook_url": False,
                "returns_notification_key": False,
                "returns_claim_token": False,
                "sends_notifications": False,
                "mutates_queue": False,
            },
            "limitations": [
                "bounded_frontier_ready_queue_lag_notification_queue_profile",
                "metadata_only_notification_queue_sample",
                "metadata_only_notification_lag_summary",
                "notification_key_hash_only_returned",
                "raw_webhook_urls_not_returned",
                "claim_tokens_not_returned",
                "not_notification_delivery",
                "not_notification_claim_next",
                "not_notification_retry_worker",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_remediation",
                "raw_urls_not_returned",
            ],
        }

    def claim_next_frontier_ready_queue_lag_notification(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_low_cardinality_text(worker_id, field_name="worker_id", max_length=255)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
            raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
        claim_now = now or datetime.now(UTC)
        if claim_now.tzinfo is None:
            claim_now = claim_now.replace(tzinfo=UTC)
        lease_expires_at = claim_now + timedelta(seconds=visibility_timeout_seconds)
        if _is_sqlalchemy_session(db):
            result = self._frontier_ready_queue_lag_notification_claim_response(
                row=None,
                claim_next_result="skipped_removed_queue",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
            result["removed_table"] = "frontier_ready_queue_lag_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["notification_claim_next"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "frontier_notification_queue_table_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result
        query = (
            db.query(FrontierReadyQueueLagNotification)
            .filter(FrontierReadyQueueLagNotification.status == "pending")
            .filter(FrontierReadyQueueLagNotification.next_attempt_at <= claim_now)
        )
        if target_key_text is not None:
            query = query.filter(FrontierReadyQueueLagNotification.target_key == target_key_text)
        rows = list(
            query.order_by(
                FrontierReadyQueueLagNotification.next_attempt_at.asc(),
                FrontierReadyQueueLagNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .all()
        )
        row = rows[0] if rows else None
        if row is None:
            return self._frontier_ready_queue_lag_notification_claim_response(
                row=None,
                claim_next_result="no_pending_notification",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        worker_hash_prefix = hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16]
        row.status = "claimed"
        row.claimed_by = normalized_worker_id
        row.claimed_by_hash_prefix = worker_hash_prefix
        row.claim_token_hash = claim_token_hash
        row.claim_token_hash_prefix = claim_token_hash[:16]
        row.claimed_at = claim_now
        row.lease_expires_at = lease_expires_at
        delivery_json = getattr(row, "delivery_json", None)
        if not isinstance(delivery_json, dict):
            delivery_json = {}
        claim_attempt_count = _safe_int(delivery_json.get("claim_attempt_count")) + 1
        delivery_json["claim_attempt_count"] = claim_attempt_count
        delivery_json["active_claim"] = {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-claim-v1",
            "worker_id_hash_prefix": worker_hash_prefix,
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claimed_at": claim_now.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "claim_attempt_count": claim_attempt_count,
            "claim_token_returned_once": True,
            "raw_webhook_url_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        return self._frontier_ready_queue_lag_notification_claim_response(
            row=row,
            claim_next_result="claimed",
            worker_id=normalized_worker_id,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash[:16],
            claimed_at=claim_now,
            lease_expires_at=lease_expires_at,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    def _frontier_ready_queue_lag_notification_claim_response(
        self,
        *,
        row: FrontierReadyQueueLagNotification | None,
        claim_next_result: str,
        worker_id: str,
        claim_token: str | None,
        claim_token_hash_prefix: str | None,
        claimed_at: datetime,
        lease_expires_at: datetime,
        visibility_timeout_seconds: int,
    ) -> dict[str, object]:
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        payload = getattr(row, "payload_json", None) if row is not None else None
        public_payload = _frontier_worker_lease_liveness_notification_public_payload(payload)
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-claim-next-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "claim_next_result": claim_next_result,
            "notification": {
                "notification_id": getattr(row, "id", None),
                "notification_key_hash_prefix": notification_key_hash_prefix,
                "notification_key_returned": False,
                "target_key": getattr(row, "target_key", None),
                "notification_kind": _compact_low_cardinality_value(
                    getattr(row, "notification_kind", None),
                    fallback="unknown",
                ),
                "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                "attempt_count": _safe_int(getattr(row, "attempt_count", 0)),
                "max_attempts": max(1, _safe_int(getattr(row, "max_attempts", 1))),
                "payload_profile": public_payload.get("profile") if isinstance(public_payload, dict) else None,
                "webhook_url_returned": False,
                "payload_body_returned": False,
            }
            if row is not None
            else None,
            "payload": public_payload,
            "claim_token": claim_token,
            "claim_token_returned_once": claim_token is not None,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
            "claimed_at": claimed_at.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "visibility_timeout_seconds": visibility_timeout_seconds,
            "execution_policy": {
                "notification_claim_next": True,
                "raw_claim_token_persisted": False,
                "raw_claim_token_returned_once": claim_token is not None,
                "claim_token_hash_only_persisted": claim_token is not None,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "notification_delivery_performed": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_claim_next",
                "claim_token_returned_once",
                "claim_token_hash_only_persisted",
                "external_notification_delivery_worker_handoff_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def record_frontier_ready_queue_lag_notification_delivery_result(
        self,
        db: Session,
        *,
        notification_id: int,
        delivery_result: str,
        http_status: int | None = None,
        error_kind: str | None = None,
        retry_delay_seconds: int = 300,
        worker_id: str | None = None,
        claim_token: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(notification_id, bool) or not isinstance(notification_id, int) or notification_id <= 0:
            raise ValueError("notification_id must be a positive integer")
        result_value = _compact_low_cardinality_value(delivery_result, fallback="", max_length=32)
        if result_value not in {"sent", "retry_scheduled", "failed"}:
            raise ValueError("delivery_result must be one of failed, retry_scheduled, sent")
        if http_status is not None and (isinstance(http_status, bool) or not isinstance(http_status, int) or not 100 <= http_status <= 599):
            raise ValueError("http_status must be between 100 and 599")
        error_kind_value = _compact_low_cardinality_value(error_kind, fallback="", max_length=120) or None
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        delivery_now = now or datetime.now(UTC)
        if delivery_now.tzinfo is None:
            delivery_now = delivery_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            raise ValueError("frontier ready queue lag notification queue table has been removed")
        row = (
            db.query(FrontierReadyQueueLagNotification)
            .filter(FrontierReadyQueueLagNotification.id == notification_id)
            .one_or_none()
        )
        if row is None:
            raise ValueError("notification not found")
        if getattr(row, "claim_token_hash", None):
            normalized_worker_id = _required_low_cardinality_text(worker_id, field_name="worker_id", max_length=255)
            normalized_claim_token = _required_low_cardinality_text(claim_token, field_name="claim_token", max_length=512)
            expected_worker_hash = _compact_low_cardinality_value(
                getattr(row, "claimed_by_hash_prefix", None),
                fallback="",
                max_length=16,
            )
            actual_worker_hash = hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16]
            if expected_worker_hash != actual_worker_hash:
                raise ValueError("worker_id does not match claimed notification")
            lease_expires_at = getattr(row, "lease_expires_at", None)
            if not isinstance(lease_expires_at, datetime):
                raise ValueError("notification claim lease expired")
            if lease_expires_at.tzinfo is None:
                lease_expires_at = lease_expires_at.replace(tzinfo=UTC)
            if lease_expires_at <= delivery_now:
                raise ValueError("notification claim lease expired")
            submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
            if not secrets.compare_digest(submitted_claim_token_hash, str(getattr(row, "claim_token_hash", ""))):
                raise ValueError("claim_token does not match claimed notification")

        row.attempt_count = _safe_int(getattr(row, "attempt_count", 0)) + 1
        row.last_attempt_at = delivery_now
        row.last_http_status = http_status
        row.last_error_kind = error_kind_value
        row.claimed_by = None
        row.claimed_by_hash_prefix = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claimed_at = None
        row.lease_expires_at = None
        if result_value == "sent":
            row.status = "sent"
            row.delivered_at = delivery_now
            row.next_attempt_at = delivery_now
        elif result_value == "failed":
            row.status = "failed"
            row.next_attempt_at = delivery_now
        else:
            row.status = "pending"
            row.next_attempt_at = delivery_now + timedelta(seconds=retry_delay_seconds)
        delivery_json = getattr(row, "delivery_json", None)
        if not isinstance(delivery_json, dict):
            delivery_json = {}
        delivery_json["last_delivery_result"] = {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-record-v1",
            "delivery_result": result_value,
            "http_status": http_status,
            "error_kind": error_kind_value,
            "recorded_at": delivery_now.isoformat(),
            "retry_delay_seconds": retry_delay_seconds if result_value == "retry_scheduled" else None,
            "notification_delivery_performed_by_endpoint": False,
            "raw_webhook_url_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-record-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "record_result": "recorded",
            "delivery_result": result_value,
            "notification": {
                "notification_id": getattr(row, "id", None),
                "notification_key_hash_prefix": notification_key_hash_prefix,
                "notification_key_returned": False,
                "target_key": getattr(row, "target_key", None),
                "notification_kind": _compact_low_cardinality_value(getattr(row, "notification_kind", None), fallback="unknown"),
                "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                "attempt_count": _safe_int(getattr(row, "attempt_count", 0)),
                "last_http_status": http_status,
                "last_error_kind": error_kind_value,
                "webhook_url_returned": False,
                "claim_token_returned": False,
                "payload_body_returned": False,
            },
            "execution_policy": {
                "delivery_result_record": True,
                "notification_delivery_performed_by_endpoint": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_recorded": False,
                "claim_token_hash_only_verified": bool(worker_id and claim_token),
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_delivery_record",
                "external_delivery_result_record_only",
                "claim_token_hash_only_verified",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def reclaim_expired_frontier_ready_queue_lag_notification_claims(
        self,
        db: Session,
        *,
        limit: int = 20,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 10_000)
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        reclaim_now = now or datetime.now(UTC)
        if reclaim_now.tzinfo is None:
            reclaim_now = reclaim_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            return {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-expired-claim-reclaim-v1",
                "source": "frontier_ready_queue_lag_webhook_payload_profile",
                "queue_table": None,
                "removed_table": "frontier_ready_queue_lag_notifications",
                "queue_status": "skipped_removed_queue",
                "limit": bounded_limit,
                "processed_count": 0,
                "reclaimed_count": 0,
                "failed_count": 0,
                "retry_delay_seconds": retry_delay_seconds,
                "notifications": [],
                "execution_policy": {
                    "expired_claim_reclaim": False,
                    "removed_queue_table_query": False,
                    "raw_claim_token_returned": False,
                    "raw_claim_token_persisted": False,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "notification_delivery_performed": False,
                    "payload_bytes_read": False,
                    "auto_remediation": False,
                },
                "limitations": [
                    "frontier_ready_queue_lag_notification_expired_claim_reclaim",
                    "frontier_notification_queue_table_removed",
                    "no_persisted_notification_queue_rows",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_on_call_rotation",
                    "not_auto_remediation",
                    "raw_webhook_urls_not_returned",
                    "raw_urls_not_returned",
                ],
            }
        rows = list(
            db.query(FrontierReadyQueueLagNotification)
            .filter(FrontierReadyQueueLagNotification.status == "claimed")
            .filter(FrontierReadyQueueLagNotification.lease_expires_at <= reclaim_now)
            .order_by(
                FrontierReadyQueueLagNotification.lease_expires_at.asc(),
                FrontierReadyQueueLagNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(bounded_limit)
            .all()
        )
        reclaimed_count = 0
        failed_count = 0
        notification_profiles: list[dict[str, object]] = []
        for row in rows:
            delivery_json = getattr(row, "delivery_json", None)
            if not isinstance(delivery_json, dict):
                delivery_json = {}
            claim_attempt_count = _safe_int(delivery_json.get("claim_attempt_count"))
            max_attempts = max(1, _safe_int(getattr(row, "max_attempts", 1)))
            previous_claim = {
                "worker_id_hash_prefix": _compact_low_cardinality_value(
                    getattr(row, "claimed_by_hash_prefix", None),
                    fallback="",
                    max_length=16,
                )
                or None,
                "claim_token_hash_prefix": _compact_low_cardinality_value(
                    getattr(row, "claim_token_hash_prefix", None),
                    fallback="",
                    max_length=16,
                )
                or None,
                "claimed_at": getattr(row, "claimed_at", None).isoformat()
                if isinstance(getattr(row, "claimed_at", None), datetime)
                else None,
                "lease_expires_at": getattr(row, "lease_expires_at", None).isoformat()
                if isinstance(getattr(row, "lease_expires_at", None), datetime)
                else None,
            }
            if claim_attempt_count >= max_attempts:
                row.status = "failed"
                row.next_attempt_at = reclaim_now
                row.last_error_kind = "claim_lease_expired"
                failed_count += 1
                reclaim_result = "failed_max_claim_attempts"
            else:
                row.status = "pending"
                row.next_attempt_at = reclaim_now + timedelta(seconds=retry_delay_seconds)
                reclaimed_count += 1
                reclaim_result = "reclaimed_to_pending"
            row.claimed_by = None
            row.claimed_by_hash_prefix = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.claimed_at = None
            row.lease_expires_at = None
            delivery_json["last_expired_claim_reclaim"] = {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-expired-claim-reclaim-v1",
                "reclaim_result": reclaim_result,
                "reclaimed_at": reclaim_now.isoformat(),
                "retry_delay_seconds": retry_delay_seconds if reclaim_result == "reclaimed_to_pending" else None,
                "claim_attempt_count": claim_attempt_count,
                "max_attempts": max_attempts,
                "previous_claim": previous_claim,
                "raw_claim_token_returned": False,
                "raw_webhook_url_recorded": False,
                "notification_delivery_performed": False,
            }
            row.delivery_json = delivery_json
            notification_key = getattr(row, "notification_key", None)
            notification_key_hash_prefix = (
                hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
                if isinstance(notification_key, str) and notification_key
                else None
            )
            notification_profiles.append(
                {
                    "notification_id": getattr(row, "id", None),
                    "notification_key_hash_prefix": notification_key_hash_prefix,
                    "notification_key_returned": False,
                    "target_key": getattr(row, "target_key", None),
                    "notification_kind": _compact_low_cardinality_value(getattr(row, "notification_kind", None), fallback="unknown"),
                    "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                    "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                    "reclaim_result": reclaim_result,
                    "claim_token_returned": False,
                    "webhook_url_returned": False,
                    "payload_body_returned": False,
                }
            )
        if rows:
            db.flush()
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-expired-claim-reclaim-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "limit": bounded_limit,
            "processed_count": len(rows),
            "reclaimed_count": reclaimed_count,
            "failed_count": failed_count,
            "retry_delay_seconds": retry_delay_seconds,
            "notifications": notification_profiles,
            "execution_policy": {
                "expired_claim_reclaim": True,
                "raw_claim_token_returned": False,
                "raw_claim_token_persisted": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "notification_delivery_performed": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_expired_claim_reclaim",
                "bounded_expired_claim_reclaim",
                "claim_token_hash_only_cleared",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def frontier_ready_queue_lag_notification_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        retry_delay_seconds: int = 300,
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if dry_run is not True:
            raise ValueError("frontier ready queue lag notification worker only supports dry_run=True")
        tick_now = now or datetime.now(UTC)
        if tick_now.tzinfo is None:
            tick_now = tick_now.replace(tzinfo=UTC)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        claim = self.claim_next_frontier_ready_queue_lag_notification(
            db,
            worker_id=worker_id,
            target_key=target_key_text,
            visibility_timeout_seconds=visibility_timeout_seconds,
            now=tick_now,
        )
        claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
        if claim_next_result != "claimed":
            return {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-tick-v1",
                "source": "frontier_ready_queue_lag_notifications",
                "worker_tick_result": claim_next_result,
                "delivery_result": "idle",
                "dry_run": dry_run,
                "target_key": target_key_text,
                "notification_claim": claim,
                "delivery_record": None,
                "execution_policy": {
                    "claim_next": True,
                    "records_delivery_result": False,
                    "notification_delivery_performed": False,
                    "dry_run_default": True,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "raw_claim_token_persisted": False,
                },
                "limitations": [
                    "frontier_ready_queue_lag_notification_worker_tick",
                    "single_notification_per_tick",
                    "dry_run_delivery_placeholder_only",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_on_call_rotation",
                    "not_auto_remediation",
                    "raw_webhook_urls_not_returned",
                ],
            }
        notification = claim.get("notification") if isinstance(claim, dict) else None
        notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
        claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
        if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
            raise ValueError("claim response missing notification_id or claim_token")
        public_claim = dict(claim)
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        public_claim_policy = (
            dict(public_claim.get("execution_policy"))
            if isinstance(public_claim.get("execution_policy"), dict)
            else {}
        )
        public_claim_policy["raw_claim_token_returned_once"] = False
        public_claim_policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = public_claim_policy
        delivery_record = self.record_frontier_ready_queue_lag_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result="retry_scheduled",
            error_kind="dry_run_notification_delivery_not_sent",
            retry_delay_seconds=retry_delay_seconds,
            worker_id=worker_id,
            claim_token=claim_token,
            now=tick_now,
        )
        return {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-tick-v1",
            "source": "frontier_ready_queue_lag_notifications",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "dry_run": dry_run,
            "target_key": target_key_text,
            "retry_delay_seconds": retry_delay_seconds,
            "notification_claim": public_claim,
            "delivery_record": delivery_record,
            "execution_policy": {
                "claim_next": True,
                "records_delivery_result": True,
                "notification_delivery_performed": False,
                "dry_run_default": True,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "raw_claim_token_persisted": False,
                "raw_claim_token_returned": False,
            },
            "limitations": [
                "frontier_ready_queue_lag_notification_worker_tick",
                "single_notification_per_tick",
                "dry_run_delivery_placeholder_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
            ],
        }

    def _ready_queue_lag_shard_profiles(
        self,
        rows: list[FrontierReadyQueue],
        now: datetime,
        *,
        limit: int,
    ) -> list[dict[str, object]]:
        by_shard: dict[int, list[FrontierReadyQueue]] = {}
        for row in rows:
            by_shard.setdefault(int(row.shard_id), []).append(row)
        profiles: list[dict[str, object]] = []
        for shard, shard_rows in by_shard.items():
            ready_times = [_aware_datetime(row.ready_at) for row in shard_rows if row.ready_at is not None]
            oldest_ready_at = min(ready_times) if ready_times else None
            profiles.append(
                {
                    "shard_id": shard,
                    "ready_row_count": len(shard_rows),
                    "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                    "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                    "ready_bucket_count": len({int(row.ready_bucket) for row in shard_rows}),
                    "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in shard_rows).items())),
                }
            )
        profiles.sort(
            key=lambda item: (
                -int(item["oldest_ready_lag_seconds"] or 0),
                -int(item["ready_row_count"]),
                int(item["shard_id"]),
            )
        )
        return profiles[:limit]

    def _ready_queue_lag_bucket_profiles(
        self,
        rows: list[FrontierReadyQueue],
        now: datetime,
        *,
        limit: int,
    ) -> list[dict[str, object]]:
        by_bucket: dict[tuple[int, int], list[FrontierReadyQueue]] = {}
        for row in rows:
            by_bucket.setdefault((int(row.shard_id), int(row.ready_bucket)), []).append(row)
        profiles: list[dict[str, object]] = []
        for (shard, bucket), bucket_rows in by_bucket.items():
            ready_times = [_aware_datetime(row.ready_at) for row in bucket_rows if row.ready_at is not None]
            oldest_ready_at = min(ready_times) if ready_times else None
            profiles.append(
                {
                    "shard_id": shard,
                    "ready_bucket": bucket,
                    "ready_row_count": len(bucket_rows),
                    "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                    "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                    "max_priority_score": max(int(row.priority_score) for row in bucket_rows),
                    "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in bucket_rows).items())),
                }
            )
        profiles.sort(
            key=lambda item: (
                -int(item["oldest_ready_lag_seconds"] or 0),
                -int(item["ready_row_count"]),
                int(item["shard_id"]),
                int(item["ready_bucket"]),
            )
        )
        return profiles[:limit]

    def reconcile_frontier_ready_queue(
        self,
        db: Session,
        *,
        limit: int = 1000,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 10_000:
            raise ValueError("limit must be <= 10000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        reconcile_now = now or datetime.now(UTC)
        if reconcile_now.tzinfo is None:
            reconcile_now = reconcile_now.replace(tzinfo=UTC)
        query = db.query(FrontierReadyQueue).filter(
            FrontierReadyQueue.ready_at <= reconcile_now,
            FrontierReadyQueue.eligible_by_domain.is_(True),
            FrontierReadyQueue.suppression_hint.is_(None),
            FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
        )
        if shard_id is not None:
            query = query.filter(FrontierReadyQueue.shard_id == shard_id)
        rows = (
            query.order_by(
                FrontierReadyQueue.shard_id.asc(),
                FrontierReadyQueue.ready_bucket.asc(),
                FrontierReadyQueue.ready_at.asc(),
                FrontierReadyQueue.priority_desc.asc(),
                FrontierReadyQueue.url_id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        stale_reason_counts: Counter[str] = Counter()
        mutated_status_counts: Counter[str] = Counter()
        fresh_row_count = 0
        for row in sampled_rows:
            reconciliation = self._reconcile_frontier_ready_queue_row(db, ready_row=row, now=reconcile_now)
            if reconciliation is None:
                fresh_row_count += 1
                continue
            stale_reason_counts[str(reconciliation["reason"])] += 1
            mutated_status_counts[str(reconciliation["crawl_status"])] += 1
        mutated_row_count = sum(mutated_status_counts.values())
        if mutated_row_count:
            db.commit()
        return {
            "profile": "kafka-inspired-frontier-ready-queue-reconciliation-v1",
            "source": "frontier_ready_queue",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": reconcile_now.isoformat(),
            "scanned_count": len(sampled_rows),
            "scan_truncated": len(rows) > limit,
            "stale_row_count": sum(stale_reason_counts.values()),
            "fresh_row_count": fresh_row_count,
            "mutated_row_count": mutated_row_count,
            "stale_reason_counts": dict(sorted(stale_reason_counts.items())),
            "mutated_status_counts": dict(sorted(mutated_status_counts.items())),
            "limitations": [
                "bounded_ready_rows_only",
                "claimable_rows_only",
                "not_full_queue_reconciliation",
                "not_queue_delete",
                "not_worker_lease",
                "raw_urls_not_returned",
            ],
        }

    def _reconcile_frontier_ready_queue_row(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        now: datetime,
    ) -> dict[str, object] | None:
        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == ready_row.url_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return self._mark_frontier_ready_queue_reconciled(
                ready_row,
                reason="url-missing-or-deleted",
                now=now,
                crawl_status="stale_projection",
                eligible_by_domain=False,
            )

        domain_policy_suppression = _domain_policy_suppression(row.apex_domain)
        if domain_policy_suppression is not None:
            return self._mark_frontier_ready_queue_reconciled(
                ready_row,
                reason=domain_policy_suppression,
                now=now,
                crawl_status="suppressed",
                eligible_by_domain=False,
                suppression_hint=domain_policy_suppression,
            )

        domain_cooldown_until = getattr(row.apex_domain, "cooldown_until", None)
        if isinstance(domain_cooldown_until, datetime) and domain_cooldown_until > now:
            return self._mark_frontier_ready_queue_reconciled(
                ready_row,
                reason="domain-cooldown",
                now=now,
                crawl_status="blocked",
                eligible_by_domain=True,
                next_ready_at=domain_cooldown_until,
            )

        frontier_state = row.frontier_state
        if frontier_state is not None:
            suppression_reason = getattr(frontier_state, "suppression_reason", None)
            if isinstance(suppression_reason, str) and suppression_reason.strip():
                normalized_reason = suppression_reason.strip()
                return self._mark_frontier_ready_queue_reconciled(
                    ready_row,
                    reason=normalized_reason,
                    now=now,
                    crawl_status="suppressed",
                    eligible_by_domain=True,
                    suppression_hint=normalized_reason,
                )
            frontier_status = str(getattr(frontier_state, "crawl_status", "") or "").strip()
            if frontier_status and frontier_status not in {"queued", "retry", "revisit"}:
                return self._mark_frontier_ready_queue_reconciled(
                    ready_row,
                    reason=f"frontier-status-{frontier_status}",
                    now=now,
                    crawl_status=frontier_status,
                    eligible_by_domain=True,
                )
            frontier_next_eligible_at = getattr(frontier_state, "next_eligible_at", None)
            if isinstance(frontier_next_eligible_at, datetime) and frontier_next_eligible_at > now:
                return self._mark_frontier_ready_queue_reconciled(
                    ready_row,
                    reason="frontier-next-eligible-at",
                    now=now,
                    crawl_status="blocked",
                    eligible_by_domain=True,
                    next_ready_at=frontier_next_eligible_at,
                )
        return None

    def _mark_frontier_ready_queue_reconciled(
        self,
        ready_row: FrontierReadyQueue,
        *,
        reason: str,
        now: datetime,
        crawl_status: str,
        eligible_by_domain: bool,
        suppression_hint: str | None = None,
        next_ready_at: datetime | None = None,
    ) -> dict[str, object]:
        ready_row.crawl_status = crawl_status
        ready_row.eligible_by_domain = eligible_by_domain
        ready_row.suppression_hint = suppression_hint
        if next_ready_at is not None:
            if next_ready_at.tzinfo is None:
                next_ready_at = next_ready_at.replace(tzinfo=UTC)
            ready_row.ready_at = next_ready_at
            ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
        row_key_json = dict(ready_row.row_key_json or {})
        row_key_json["reconciliation"] = {
            "profile": "kafka-inspired-frontier-ready-queue-reconciliation-v1",
            "status": "stale",
            "reason": reason,
            "reconciled_at": now.isoformat(),
        }
        ready_row.row_key_json = row_key_json
        return {
            "reason": reason,
            "crawl_status": crawl_status,
        }

    def claim_next_frontier_ready_queue_item(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        self._validate_ready_queue_worker_claim_request(
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
        claim_now = now or datetime.now(UTC)
        if claim_now.tzinfo is None:
            claim_now = claim_now.replace(tzinfo=UTC)
        worker_shard_filter_evidence = self._ready_queue_worker_shard_filter_evidence(
            db,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            explicit_shard_id=shard_id,
            now=claim_now,
        )
        effective_worker_shard_ids: list[int] | None = None
        if worker_shard_filter_evidence is not None:
            owned_shard_ids = worker_shard_filter_evidence.get("owned_shard_ids", [])
            effective_worker_shard_ids = [int(value) for value in owned_shard_ids]
            if shard_id is not None:
                effective_worker_shard_ids = [value for value in effective_worker_shard_ids if value == shard_id]
            if not effective_worker_shard_ids:
                return {
                    "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
                    "source": "frontier_ready_queue",
                    "status": "no_claimable_ready_queue_item",
                    "limit": limit,
                    "shard_id": shard_id,
                    "ready_at_lte": claim_now.isoformat(),
                    "scanned_count": 0,
                    "ready_queue_id": None,
                    "claim": None,
                    "worker_shard_filter_evidence": worker_shard_filter_evidence,
                    "limitations": [
                        "bounded_scan_only",
                        "locked_candidate_claim",
                        "not_single_sql_dequeue_update",
                        "not_run_next_execution_path",
                    ],
                }
        query = db.query(FrontierReadyQueue).filter(
            FrontierReadyQueue.ready_at <= claim_now,
            FrontierReadyQueue.eligible_by_domain.is_(True),
            FrontierReadyQueue.suppression_hint.is_(None),
            FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
        )
        if shard_id is not None:
            query = query.filter(FrontierReadyQueue.shard_id == shard_id)
        if effective_worker_shard_ids is not None:
            query = query.filter(FrontierReadyQueue.shard_id.in_(effective_worker_shard_ids))
        single_shard_scan = shard_id is not None or (
            effective_worker_shard_ids is not None and len(effective_worker_shard_ids) == 1
        )
        claim_order_policy = _ready_queue_claim_order_policy(single_shard_scan=single_shard_scan)
        rows = (
            query.order_by(*_ready_queue_claim_ordering(single_shard_scan=single_shard_scan))
            .with_for_update(skip_locked=True)
            .limit(limit)
            .all()
        )
        scanned_count = 0
        for row in rows:
            scanned_count += 1
            result = self._claim_locked_frontier_ready_queue_row(
                db,
                ready_row=row,
                crawl_job_id=crawl_job_id,
                worker_id=worker_id,
                worker_lease_generation=worker_lease_generation,
                now=claim_now,
            )
            if result is not None:
                payload = {
                    "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
                    "source": "frontier_ready_queue",
                    "status": "claimed",
                    "limit": limit,
                    "shard_id": shard_id,
                    "ready_at_lte": claim_now.isoformat(),
                    "scanned_count": scanned_count,
                    "ready_queue_id": row.id,
                    "claim": result,
                    "claim_order_policy": claim_order_policy,
                    "limitations": [
                        "bounded_scan_only",
                        "locked_candidate_claim",
                        "not_single_sql_dequeue_update",
                        "not_run_next_execution_path",
                    ],
                }
                if worker_shard_filter_evidence is not None:
                    payload["worker_shard_filter_evidence"] = worker_shard_filter_evidence
                return payload
        payload = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
            "source": "frontier_ready_queue",
            "status": "no_claimable_ready_queue_item",
            "limit": limit,
            "shard_id": shard_id,
            "ready_at_lte": claim_now.isoformat(),
            "scanned_count": scanned_count,
            "ready_queue_id": None,
            "claim": None,
            "claim_order_policy": claim_order_policy,
            "limitations": [
                "bounded_scan_only",
                "locked_candidate_claim",
                "not_single_sql_dequeue_update",
                "not_run_next_execution_path",
            ],
        }
        if worker_shard_filter_evidence is not None:
            payload["worker_shard_filter_evidence"] = worker_shard_filter_evidence
        return payload

    def _serialize_ready_queue_row(self, row: FrontierReadyQueue) -> dict[str, object]:
        return {
            "ready_queue_id": row.id,
            "url_id": row.url_id,
            "topic_frontier_state_id": row.topic_frontier_state_id,
            "apex_domain_id": row.apex_domain_id,
            "full_domain_id": row.full_domain_id,
            "shard_id": row.shard_id,
            "ready_bucket": row.ready_bucket,
            "ready_at": row.ready_at.isoformat() if row.ready_at else None,
            "priority_score": row.priority_score,
            "priority_desc": row.priority_desc,
            "crawl_status": row.crawl_status,
            "eligible_by_domain": row.eligible_by_domain,
            "suppression_hint": row.suppression_hint,
            "should_render": row.should_render,
            "canonical_hash_prefix": row.canonical_hash_prefix,
            "host_hash_prefix": row.host_hash_prefix,
        }

    def claim_frontier_ready_queue_item(
        self,
        db: Session,
        *,
        ready_queue_id: int,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        if isinstance(ready_queue_id, bool) or ready_queue_id < 1:
            raise ValueError("ready_queue_id must be >= 1")
        self._validate_ready_queue_worker_claim_request(
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
        claim_now = now or datetime.now(UTC)
        if claim_now.tzinfo is None:
            claim_now = claim_now.replace(tzinfo=UTC)
        ready_row = (
            db.query(FrontierReadyQueue)
            .filter(
                FrontierReadyQueue.id == ready_queue_id,
                FrontierReadyQueue.ready_at <= claim_now,
                FrontierReadyQueue.eligible_by_domain.is_(True),
                FrontierReadyQueue.suppression_hint.is_(None),
                FrontierReadyQueue.crawl_status.in_(("queued", "retry", "revisit")),
            )
            .with_for_update(skip_locked=True)
            .one_or_none()
        )
        if not isinstance(ready_row, FrontierReadyQueue):
            return None
        return self._claim_locked_frontier_ready_queue_row(
            db,
            ready_row=ready_row,
            crawl_job_id=crawl_job_id,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            now=claim_now,
        )

    def _claim_locked_frontier_ready_queue_row(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        claim_now = now or datetime.now(UTC)
        if claim_now.tzinfo is None:
            claim_now = claim_now.replace(tzinfo=UTC)
        worker_claim_evidence = self._ready_queue_worker_claim_evidence(
            db,
            ready_row=ready_row,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            now=claim_now,
        )
        if worker_id is not None and worker_claim_evidence is None:
            return None
        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == ready_row.url_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            self._reject_frontier_ready_queue_claim(
                db,
                ready_row=ready_row,
                reason="url-missing-or-deleted",
                now=claim_now,
                crawl_status="stale_projection",
                eligible_by_domain=False,
            )
            return None

        domain_policy_suppression = _domain_policy_suppression(row.apex_domain)
        if domain_policy_suppression is not None:
            self._reject_frontier_ready_queue_claim(
                db,
                ready_row=ready_row,
                reason=domain_policy_suppression,
                now=claim_now,
                crawl_status="suppressed",
                eligible_by_domain=False,
                suppression_hint=domain_policy_suppression,
            )
            return None

        domain_cooldown_until = getattr(row.apex_domain, "cooldown_until", None)
        if isinstance(domain_cooldown_until, datetime) and domain_cooldown_until > claim_now:
            self._reject_frontier_ready_queue_claim(
                db,
                ready_row=ready_row,
                reason="domain-cooldown",
                now=claim_now,
                crawl_status="blocked",
                eligible_by_domain=True,
                next_ready_at=domain_cooldown_until,
            )
            return None

        frontier_state = row.frontier_state
        if frontier_state is not None:
            suppression_reason = getattr(frontier_state, "suppression_reason", None)
            if isinstance(suppression_reason, str) and suppression_reason.strip():
                normalized_reason = suppression_reason.strip()
                self._reject_frontier_ready_queue_claim(
                    db,
                    ready_row=ready_row,
                    reason=normalized_reason,
                    now=claim_now,
                    crawl_status="suppressed",
                    eligible_by_domain=True,
                    suppression_hint=normalized_reason,
                )
                return None
            frontier_status = str(getattr(frontier_state, "crawl_status", "") or "").strip()
            if frontier_status and frontier_status not in {"queued", "retry", "revisit"}:
                self._reject_frontier_ready_queue_claim(
                    db,
                    ready_row=ready_row,
                    reason=f"frontier-status-{frontier_status}",
                    now=claim_now,
                    crawl_status=frontier_status,
                    eligible_by_domain=True,
                )
                return None
            frontier_next_eligible_at = getattr(frontier_state, "next_eligible_at", None)
            if isinstance(frontier_next_eligible_at, datetime) and frontier_next_eligible_at > claim_now:
                self._reject_frontier_ready_queue_claim(
                    db,
                    ready_row=ready_row,
                    reason="frontier-next-eligible-at",
                    now=claim_now,
                    crawl_status="blocked",
                    eligible_by_domain=True,
                    next_ready_at=frontier_next_eligible_at,
                )
                return None
        crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=crawl_job_id, now=claim_now)
        hints = PathHeuristicHints(
            path_class="ready_queue",
            priority_hint=int(ready_row.priority_score),
            revisit_hint="normal",
            suppression_hint=None,
            should_render_hint=bool(ready_row.should_render),
            reason_tags=("frontier-ready-queue",),
        )
        item = RuntimeFrontierItem(
            frontier_id=int(row.url.id),
            url=row.url,
            full_domain=row.full_domain,
            apex_domain=row.apex_domain,
            hints=hints,
            status=str(ready_row.crawl_status),
            eligible_by_domain=True,
            next_eligible_at=None,
            attempt_count=int(getattr(row.url, "consecutive_failures", 0) or 0),
            topic_hit_score=int(getattr(frontier_state, "topic_score", 0) or 0) if frontier_state is not None else 0,
            topic_uncertainty_score=int(getattr(frontier_state, "uncertainty_score", 100) or 100)
            if frontier_state is not None
            else 100,
            topic_breakdown=dict(getattr(frontier_state, "score_breakdown_json", None) or {})
            if frontier_state is not None
            else None,
            frontier_state=frontier_state,
        )
        host_budget_state = self._ensure_host_budget_state(db, row.apex_domain)
        if not self._host_budget_policy_allows(host_budget_state, now=claim_now):
            return None
        if not self._host_budget_has_capacity(host_budget_state):
            return None
        if getattr(crawl_job, "scorer_version", None) is None:
            crawl_job.scorer_version = item.scorer_version
        if frontier_state is not None:
            self._mark_frontier_selected(frontier_state, now=claim_now)
        self._claim_host_budget_capacity(host_budget_state)
        lease = self._claim_frontier_lease(item, now=claim_now)
        self._add_frontier_lease_compat(db, lease)
        self._flush_if_possible(db)
        attempt = self._record_frontier_attempt(
            db,
            crawl_job=crawl_job,
            item=item,
            frontier_state=frontier_state,
            lease=lease,
            host_budget_state=host_budget_state,
            now=claim_now,
        )
        self._flush_if_possible(db)
        row.url.last_attempted_at = claim_now
        ready_row.crawl_status = "claimed"
        row_key_json = dict(ready_row.row_key_json or {})
        row_key_json["claim"] = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "status": "claimed",
            "claimed_at": claim_now.isoformat(),
            "frontier_lease_id": lease.id,
            "claim_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "frontier_lease_token_hash": _frontier_lease_token_hash(lease.lease_token),
            "frontier_lease_token_hash_prefix": _frontier_lease_token_hash(lease.lease_token)[:16],
            "frontier_attempt_id": attempt.id,
            "crawl_job_id": crawl_job.id,
        }
        if not _is_sqlalchemy_session(db):
            row_key_json["claim"]["frontier_lease_token"] = lease.lease_token
        if worker_claim_evidence is not None:
            row_key_json["claim"]["worker_claim_evidence"] = worker_claim_evidence
        ready_row.row_key_json = row_key_json
        db.commit()
        payload: dict[str, object] = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "source": "frontier_ready_queue",
            "status": "claimed",
            "ready_queue_id": ready_row.id,
            "url_id": row.url.id,
            "crawl_job_id": crawl_job.id,
            "frontier_lease_id": lease.id,
            "frontier_lease_token": lease.lease_token,
            "frontier_lease_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "frontier_lease_token_returned_once": True,
            "frontier_attempt_id": attempt.id,
            "claimed_at": claim_now.isoformat(),
            "claim_locking_evidence": self._ready_queue_claim_locking_evidence(),
            "limitations": [
                "single_row_claim_only",
                "not_run_next_execution_path",
                "not_exactly_once_commit",
            ],
        }
        if worker_claim_evidence is not None:
            payload["worker_claim_evidence"] = worker_claim_evidence
        return payload

    def _reject_frontier_ready_queue_claim(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        reason: str,
        now: datetime,
        crawl_status: str,
        eligible_by_domain: bool,
        suppression_hint: str | None = None,
        next_ready_at: datetime | None = None,
    ) -> None:
        ready_row.crawl_status = crawl_status
        ready_row.eligible_by_domain = eligible_by_domain
        ready_row.suppression_hint = suppression_hint
        if next_ready_at is not None:
            if next_ready_at.tzinfo is None:
                next_ready_at = next_ready_at.replace(tzinfo=UTC)
            ready_row.ready_at = next_ready_at
            ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
        row_key_json = dict(ready_row.row_key_json or {})
        row_key_json["claim_rejected"] = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-rejected-v1",
            "status": "rejected",
            "reason": reason,
            "rejected_at": now.isoformat(),
        }
        ready_row.row_key_json = row_key_json
        db.commit()

    def _validate_ready_queue_worker_claim_request(
        self,
        *,
        worker_id: str | None,
        worker_lease_generation: int | None,
    ) -> None:
        if self.require_ready_queue_worker_lease and (worker_id is None or worker_lease_generation is None):
            raise ValueError(
                "worker_id and worker_lease_generation are required when ready queue worker lease policy is required"
            )
        if worker_id is None and worker_lease_generation is None:
            return
        if not isinstance(worker_id, str) or not worker_id:
            raise ValueError("worker_id is required when worker_lease_generation is provided")
        if (
            worker_lease_generation is None
            or isinstance(worker_lease_generation, bool)
            or not isinstance(worker_lease_generation, int)
            or worker_lease_generation < 1
        ):
            raise ValueError("worker_lease_generation must be >= 1 when worker_id is provided")

    def _ready_queue_worker_shard_filter_evidence(
        self,
        db: Session,
        *,
        worker_id: str | None,
        worker_lease_generation: int | None,
        explicit_shard_id: int | None,
        now: datetime,
    ) -> dict[str, object] | None:
        if worker_id is None:
            return None
        leases = (
            db.query(FrontierWorkerLease)
            .filter(
                FrontierWorkerLease.worker_id == worker_id,
                FrontierWorkerLease.lease_generation == worker_lease_generation,
                FrontierWorkerLease.status == "active",
                FrontierWorkerLease.expires_at > now,
            )
            .all()
        )
        owned_shard_ids = sorted({int(lease.shard_id) for lease in leases if lease.shard_id is not None})
        return {
            "profile": "kubernetes-inspired-ready-queue-worker-shard-filter-v1",
            "source": "frontier_worker_leases",
            "worker_id": worker_id,
            "worker_lease_generation": worker_lease_generation,
            "explicit_shard_id": explicit_shard_id,
            "owned_shard_ids": owned_shard_ids,
        }

    def _ready_queue_worker_claim_evidence(
        self,
        db: Session,
        *,
        ready_row: FrontierReadyQueue,
        worker_id: str | None,
        worker_lease_generation: int | None,
        now: datetime,
    ) -> dict[str, object] | None:
        if worker_id is None:
            return None
        lease = (
            db.query(FrontierWorkerLease)
            .filter(
                FrontierWorkerLease.shard_id == ready_row.shard_id,
                FrontierWorkerLease.worker_id == worker_id,
                FrontierWorkerLease.lease_generation == worker_lease_generation,
                FrontierWorkerLease.status == "active",
                FrontierWorkerLease.expires_at > now,
            )
            .one_or_none()
        )
        if lease is None:
            return None
        return {
            "profile": "kubernetes-inspired-ready-queue-worker-claim-v1",
            "source": "frontier_worker_leases",
            "worker_lease_id": lease.id,
            "worker_id": lease.worker_id,
            "worker_lease_generation": lease.lease_generation,
            "shard_id": lease.shard_id,
            "expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
        }

    def _ready_queue_claim_locking_evidence(self) -> dict[str, object]:
        return {
            "profile": "postgres-skip-locked-ready-queue-claim-locking-v1",
            "source": "claim_frontier_ready_queue_item",
            "row_lock": "FOR UPDATE SKIP LOCKED",
            "scope": "ready_queue_claim",
            "limitations": [
                "execution_after_claim_is_synchronous",
                "not_single_sql_dequeue_update",
                "not_exactly_once_commit",
            ],
        }

    def run_next_from_frontier_ready_queue(
        self,
        db: Session,
        *,
        ready_queue_id: int | None = None,
        shard_id: int | None = None,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object] | None:
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        if ready_queue_id is not None and shard_id is not None:
            raise ValueError("shard_id cannot be combined with ready_queue_id")
        self._validate_ready_queue_worker_claim_request(
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
        run_now = now or datetime.now(UTC)
        if run_now.tzinfo is None:
            run_now = run_now.replace(tzinfo=UTC)
        if ready_queue_id is not None:
            claim = self.claim_frontier_ready_queue_item(
                db,
                ready_queue_id=ready_queue_id,
                crawl_job_id=crawl_job_id,
                worker_id=worker_id,
                worker_lease_generation=worker_lease_generation,
                now=run_now,
            )
            claim_wrapper: dict[str, object] | None = None
        else:
            claim_wrapper = self.claim_next_frontier_ready_queue_item(
                db,
                crawl_job_id=crawl_job_id,
                shard_id=shard_id,
                worker_id=worker_id,
                worker_lease_generation=worker_lease_generation,
                now=run_now,
            )
            claim = claim_wrapper.get("claim") if claim_wrapper is not None else None
        if not isinstance(claim, dict) or claim.get("status") != "claimed":
            return None
        worker_claim_evidence = claim.get("worker_claim_evidence")
        if not isinstance(worker_claim_evidence, dict):
            worker_claim_evidence = None
        claim_locking_evidence = claim.get("claim_locking_evidence")
        if not isinstance(claim_locking_evidence, dict):
            claim_locking_evidence = None

        def with_worker_claim_evidence(payload: dict[str, object]) -> dict[str, object]:
            if worker_claim_evidence is not None:
                payload["worker_claim_evidence"] = worker_claim_evidence
            if claim_locking_evidence is not None:
                payload["claim_locking_evidence"] = claim_locking_evidence
            return payload

        ready_row = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.id == int(claim["ready_queue_id"]))
            .one_or_none()
        )
        lease: FrontierLease | None = None
        if not _is_sqlalchemy_session(db):
            lease = (
                db.query(FrontierLease)
                .filter(FrontierLease.id == int(claim["frontier_lease_id"]))
                .one_or_none()
            )
        attempt = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.id == int(claim["frontier_attempt_id"]))
            .one_or_none()
        )
        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == int(claim["url_id"]), Url.is_deleted.is_(False))
            .one_or_none()
        )
        if not isinstance(ready_row, FrontierReadyQueue):
            return None
        if not isinstance(attempt, FrontierAttempt):
            return None
        if row is None:
            return None
        if not isinstance(lease, FrontierLease):
            claim_payload = dict(dict(ready_row.row_key_json or {}).get("claim") or {})
            lease = FrontierLease(
                id=_int_or_default(claim.get("frontier_lease_id"), 0) or None,
                url_id=row.url.id,
                url=row.url.original_url,
                lease_token=claim_payload.get("frontier_lease_token")
                if isinstance(claim_payload.get("frontier_lease_token"), str)
                else None,
                status=str(claim_payload.get("status") or "claimed"),
                expires_at=_parse_optional_datetime(claim_payload.get("claim_expires_at")),
                created_at=_parse_optional_datetime(claim_payload.get("claimed_at")),
            )

        host_budget_state = self._ensure_host_budget_state(db, row.apex_domain)
        frontier_state = row.frontier_state
        item = RuntimeFrontierItem(
            frontier_id=int(row.url.id),
            url=row.url,
            full_domain=row.full_domain,
            apex_domain=row.apex_domain,
            hints=PathHeuristicHints(
                path_class="ready_queue",
                priority_hint=int(ready_row.priority_score),
                revisit_hint="normal",
                suppression_hint=None,
                should_render_hint=bool(ready_row.should_render),
                reason_tags=("frontier-ready-queue",),
            ),
            status="claimed",
            eligible_by_domain=True,
            next_eligible_at=None,
            attempt_count=int(getattr(row.url, "consecutive_failures", 0) or 0),
            topic_hit_score=int(getattr(frontier_state, "topic_score", 0) or 0) if frontier_state is not None else 0,
            topic_uncertainty_score=int(getattr(frontier_state, "uncertainty_score", 100) or 100)
            if frontier_state is not None
            else 100,
            topic_breakdown=dict(getattr(frontier_state, "score_breakdown_json", None) or {})
            if frontier_state is not None
            else None,
            frontier_state=frontier_state,
        )
        execution_started_at = self._monotonic()
        try:
            result = self.script_execution.execute_url(db, url=row.url.original_url, url_id=row.url.id)
            if not isinstance(result, (TrialBlockedResult, TrialCapturedResult, ScriptExecutionResult)):
                raise RuntimeError("ready queue run-next received an unsupported execution result type")
        except TrialExecutionError as exc:
            error_kind = _runtime_error_kind(exc.error_kind)
            payload = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "source": "frontier_ready_queue",
                "status": "trial_failed",
                "package_id": exc.package_id,
                "trial_run_id": exc.trial_run_id,
                "error_kind": error_kind,
                "reason": exc.reason,
                "ready_queue_id": ready_row.id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "limitations": [
                    "single_row_ready_queue_execution_only",
                    "not_single_sql_dequeue_update",
                ],
            }
            recorded_payload = self._with_run_policy_evidence(
                self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
                item,
            )
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="trial_failed",
                reason=exc.reason,
            )
            self._record_decision_audit(
                db,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="trial_failed",
                reason=exc.reason,
                result=recorded_payload,
            )
            self._finish_frontier_attempt(
                attempt,
                status="trial_failed",
                result=recorded_payload,
                error_kind=error_kind,
                error_message=exc.reason,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="failed", result=recorded_payload)
            ready_row.crawl_status = "blocked"
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "trial_failed",
                "error_kind": error_kind,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "finished_at": run_now.isoformat(),
            }
            if worker_claim_evidence is not None:
                row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
            ready_row.row_key_json = row_key_json
            db.commit()
            if claim_wrapper is not None:
                recorded_payload["claim_next"] = claim_wrapper
            return recorded_payload
        except Exception as exc:
            payload = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "source": "frontier_ready_queue",
                "status": "failed",
                "error_kind": type(exc).__name__,
                "error": str(exc),
                "ready_queue_id": ready_row.id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "limitations": [
                    "single_row_ready_queue_execution_only",
                    "not_single_sql_dequeue_update",
                ],
            }
            recorded_payload = self._with_run_policy_evidence(
                self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
                item,
            )
            row.url.consecutive_failures += 1
            row.url.last_error_kind = type(exc).__name__
            if frontier_state is not None:
                self._mark_frontier_failure(frontier_state, now=run_now)
            self._record_domain_failure(row.apex_domain, attempt_count=item.attempt_count + 1, now=run_now)
            before_budget = self._host_budget_state_snapshot(host_budget_state)
            self._mark_host_budget_failure(host_budget_state, row.apex_domain, now=run_now)
            self._release_host_budget_capacity(host_budget_state)
            after_budget = self._host_budget_state_snapshot(host_budget_state)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="failed",
                reason=type(exc).__name__,
            )
            self._record_decision_audit(
                db,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="failed",
                reason=type(exc).__name__,
                result=recorded_payload,
            )
            self._update_attempt_host_budget_snapshot(attempt, host_budget_state)
            self._finish_frontier_attempt(
                attempt,
                status="failed",
                result=recorded_payload,
                error_kind=type(exc).__name__,
                error_message=str(exc),
                db=db,
                lease=lease,
            )
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=int(claim["crawl_job_id"]), now=run_now)
            self._record_frontier_learning_event(
                db,
                event_type="frontier_attempt_failure",
                item=item,
                frontier_state=frontier_state,
                attempt=attempt,
                crawl_job=crawl_job,
                host_budget_state=host_budget_state,
                before_json={"host_budget": before_budget},
                after_json={"host_budget": after_budget},
                evidence_json={"result": recorded_payload},
                effective_at=run_now,
            )
            self._finish_frontier_lease(lease, status="failed", result=recorded_payload)
            ready_row.crawl_status = "retry"
            next_ready_at = getattr(frontier_state, "next_eligible_at", None) if frontier_state is not None else None
            if isinstance(next_ready_at, datetime):
                ready_row.ready_at = next_ready_at
                ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "failed",
                "error_kind": type(exc).__name__,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "finished_at": run_now.isoformat(),
            }
            if worker_claim_evidence is not None:
                row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
            ready_row.row_key_json = row_key_json
            db.commit()
            raise
        if isinstance(result, TrialBlockedResult):
            payload = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "source": "frontier_ready_queue",
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
                "ready_queue_id": ready_row.id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "limitations": [
                    "single_row_ready_queue_execution_only",
                    "not_single_sql_dequeue_update",
                ],
            }
            recorded_payload = self._with_run_policy_evidence(
                self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
                item,
            )
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="blocked_trial_quota",
                reason=result.reason,
            )
            self._finish_frontier_attempt(
                attempt,
                status="blocked_trial_quota",
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="blocked", result=recorded_payload)
            ready_row.crawl_status = "blocked"
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "blocked_trial_quota",
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "finished_at": run_now.isoformat(),
            }
            if worker_claim_evidence is not None:
                row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
            ready_row.row_key_json = row_key_json
            db.commit()
            return recorded_payload
        if isinstance(result, TrialCapturedResult):
            payload = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "source": "frontier_ready_queue",
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "ready_queue_id": ready_row.id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "limitations": [
                    "single_row_ready_queue_execution_only",
                    "not_single_sql_dequeue_update",
                ],
            }
            recorded_payload = self._with_run_policy_evidence(
                self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
                item,
            )
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status=result.status,
                reason="selected",
            )
            self._finish_frontier_attempt(
                attempt,
                status=result.status,
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
            ready_row.crawl_status = "revisit"
            next_ready_at = run_now + self._revisit_delay(getattr(item.hints, "revisit_hint", "normal"))
            ready_row.ready_at = next_ready_at
            ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "finished_at": run_now.isoformat(),
            }
            if worker_claim_evidence is not None:
                row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
            ready_row.row_key_json = row_key_json
            db.commit()
            if claim_wrapper is not None:
                recorded_payload["claim_next"] = claim_wrapper
            return recorded_payload
        if not isinstance(result, ScriptExecutionResult):
            raise RuntimeError("ready queue run-next received an unsupported execution result type")
        if result.is_trial:
            payload = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "source": "frontier_ready_queue",
                "status": "trial_captured",
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "trial_run_id": result.trial_run_id,
                "ready_queue_id": ready_row.id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "limitations": [
                    "single_row_ready_queue_execution_only",
                    "not_single_sql_dequeue_update",
                ],
            }
            recorded_payload = self._with_run_policy_evidence(
                self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
                item,
            )
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="ready_queue_run_next",
                projected=[item],
                selected=item,
                status="trial_captured",
                reason="selected",
            )
            self._finish_frontier_attempt(
                attempt,
                status="trial_captured",
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
            ready_row.crawl_status = "revisit"
            next_ready_at = run_now + self._revisit_delay(getattr(item.hints, "revisit_hint", "normal"))
            ready_row.ready_at = next_ready_at
            ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "trial_captured",
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "trial_run_id": result.trial_run_id,
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": attempt.id,
                "finished_at": run_now.isoformat(),
            }
            if worker_claim_evidence is not None:
                row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
            ready_row.row_key_json = row_key_json
            db.commit()
            if claim_wrapper is not None:
                recorded_payload["claim_next"] = claim_wrapper
            return recorded_payload

        execution_latency_ms = self._execution_latency_ms(execution_started_at)
        row.url.last_success_at = run_now
        row.url.last_capture_id = result.capture_id
        row.url.last_http_status = None
        row.url.last_error_kind = None
        row.url.consecutive_failures = 0
        if frontier_state is not None:
            self._mark_frontier_success(
                frontier_state,
                now=run_now,
                revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
                content_signature=self._extract_content_signature(result.result),
            )
        self._record_domain_success(row.apex_domain, now=run_now)
        before_budget = self._host_budget_state_snapshot(host_budget_state)
        self._mark_host_budget_success(
            host_budget_state,
            row.apex_domain,
            now=run_now,
            execution_latency_ms=execution_latency_ms,
        )
        self._release_host_budget_capacity(host_budget_state)
        after_budget = self._host_budget_state_snapshot(host_budget_state)
        payload = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
            "source": "frontier_ready_queue",
            "status": "captured",
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "script_id": result.script_id,
            "script_path": result.script_path,
            "ready_queue_id": ready_row.id,
            "frontier_lease_id": lease.id,
            "frontier_attempt_id": attempt.id,
            "execution_latency_ms": execution_latency_ms,
            "limitations": [
                "single_row_ready_queue_execution_only",
                "not_single_sql_dequeue_update",
            ],
        }
        payload.update(self._capture_result_evidence(result.result))
        recorded_payload = self._with_run_policy_evidence(
            self._with_default_run_next_source(with_worker_claim_evidence(payload), "frontier_ready_queue"),
            item,
        )
        self._attach_frontier_decision_audit(
            recorded_payload,
            decision_kind="ready_queue_run_next",
            projected=[item],
            selected=item,
            status="captured",
            reason="selected",
        )
        self._update_attempt_host_budget_snapshot(attempt, host_budget_state)
        self._finish_frontier_attempt(
            attempt,
            status="captured",
            result=recorded_payload,
            db=db,
            lease=lease,
        )
        crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=int(claim["crawl_job_id"]), now=run_now)
        self._record_frontier_learning_event(
            db,
            event_type="frontier_attempt_success",
            item=item,
            frontier_state=frontier_state,
            attempt=attempt,
            crawl_job=crawl_job,
            host_budget_state=host_budget_state,
            before_json={"host_budget": before_budget},
            after_json={"host_budget": after_budget},
            evidence_json={"result": recorded_payload},
            effective_at=run_now,
        )
        self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
        ready_row.crawl_status = getattr(frontier_state, "crawl_status", "revisit") if frontier_state is not None else "revisit"
        next_ready_at = getattr(frontier_state, "next_eligible_at", None) if frontier_state is not None else None
        if isinstance(next_ready_at, datetime):
            ready_row.ready_at = next_ready_at
            ready_row.ready_bucket = int(next_ready_at.timestamp()) // 300 * 300
        row_key_json = dict(ready_row.row_key_json or {})
        row_key_json["run_next"] = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
            "status": "captured",
            "capture_id": result.capture_id,
            "frontier_lease_id": lease.id,
            "frontier_attempt_id": attempt.id,
            "finished_at": run_now.isoformat(),
        }
        if worker_claim_evidence is not None:
            row_key_json["run_next"]["worker_claim_evidence"] = worker_claim_evidence
        ready_row.row_key_json = row_key_json
        db.commit()
        if claim_wrapper is not None:
            recorded_payload["claim_next"] = claim_wrapper
        return recorded_payload

    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        now = datetime.now(UTC)
        self._refresh_runtime_frontier_strategy(db)

        # Load only the specific URL row by ID
        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == frontier_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return None

        # Load source frontier state if needed (single row lookup)
        source_frontier_state: TopicFrontierState | None = None
        if row.frontier_state is not None and getattr(row.frontier_state, "discovery_source_url_id", None) is not None:
            try:
                source_frontier_state = (
                    db.query(TopicFrontierState)
                    .filter(TopicFrontierState.url_id == row.frontier_state.discovery_source_url_id)
                    .one_or_none()
                )
                if not isinstance(source_frontier_state, TopicFrontierState):
                    source_frontier_state = None
            except Exception:
                source_frontier_state = None

        # Load only URLs from the same apex domain for attempt info
        try:
            domain_rows_raw = (
                db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
                .join(FullDomain, FullDomain.id == Url.full_domain_id)
                .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
                .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
                .filter(Url.is_deleted.is_(False), ApexDomain.id == row.apex_domain.id)
                .order_by(Url.id.asc())
                .limit(500)
                .all()
            )
            domain_rows = [
                r for r in (self._normalize_frontier_row(raw) for raw in domain_rows_raw) if r is not None
            ]
        except Exception:
            domain_rows = [row]
        attempt_info = self._recent_domain_attempt_info(domain_rows, now=now)

        info = attempt_info.get(row.apex_domain.id, _DomainAttemptInfo())
        scorer_version = self._active_topic_scorer_version(db)
        branch_yield_maps = self._branch_yield_maps(db, scorer_version=scorer_version)
        return self._build_projection(
            row.url,
            row.full_domain,
            row.apex_domain,
            frontier_state=row.frontier_state,
            source_frontier_state=source_frontier_state,
            now=now,
            recent_domain_attempt_count=info.count_in_quota_window,
            oldest_attempt_in_window=info.oldest_in_quota_window,
            latest_attempt_in_window=info.latest_in_quota_window,
            domain_attempted_at=info.attempted_at,
            branch_yield_maps=branch_yield_maps,
            scorer_version=scorer_version,
        )

    def next_decision(self, db: Session) -> dict[str, object]:
        executable_projected = self.project_frontier(db, limit=100, include_suppressed=False)
        diagnostic_projected = self.project_frontier(db, limit=100, include_suppressed=True)
        selected = next((item for item in executable_projected if self._is_executable_projection(item)), None)
        if selected is not None:
            status = "selected"
            reason = "selected"
        elif diagnostic_projected:
            status = "blocked"
            reason = "no_eligible_candidates"
        else:
            status = "empty"
            reason = "no_candidates"
        return {
            "status": status,
            "reason": reason,
            "selected": self._serialize_decision_item(selected) if selected is not None else None,
            "strategy": self._runtime_frontier_strategy_audit_json(),
            "counts": {
                "total": len(diagnostic_projected),
                "eligible": sum(1 for item in diagnostic_projected if self._is_executable_projection(item)),
                "blocked": sum(1 for item in diagnostic_projected if item.status == "blocked"),
                "suppressed": sum(1 for item in diagnostic_projected if item.status == "suppressed"),
            },
            "status_flow_summary": self._status_flow_summary(diagnostic_projected),
            "frontier_queue_summary": self._frontier_queue_summary(diagnostic_projected),
            "next_eligible_at": self._earliest_next_eligible_at(diagnostic_projected),
        }

    def frontier_scope_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        scope_decision_counts: Counter[str] = Counter()
        scope_rule_counts: Counter[str] = Counter()
        suppression_hint_counts: Counter[str] = Counter()
        reason_tag_counts: Counter[str] = Counter()
        for item in projected:
            scope_decision_counts[self._frontier_scope_decision(item)] += 1
            for rule_name in self._frontier_scope_rule_names(item):
                scope_rule_counts[rule_name] += 1
            if item.hints.suppression_hint is not None:
                suppression_hint_counts[str(item.hints.suppression_hint)] += 1
            for reason_tag in item.hints.reason_tags:
                reason_tag_counts[str(reason_tag)] += 1
        return {
            "profile": "heritrix-inspired-frontier-scope-profile-v1",
            "source": "runtime_frontier_projection",
            "input_limit": limit,
            "input_count": len(projected),
            "input_truncated": truncated,
            "scope_model": "bounded_runtime_projection_scope_review",
            "scope_decision_counts": dict(sorted(scope_decision_counts.items())),
            "scope_rule_profiles": self._counter_profiles(scope_rule_counts, label="rule", limit=10),
            "scope_rule_profile_limit": 10,
            "scope_rule_profile_count": min(len(scope_rule_counts), 10),
            "scope_rule_profile_total_count": len(scope_rule_counts),
            "scope_rule_profile_truncated": len(scope_rule_counts) > 10,
            "suppression_hint_profiles": self._counter_profiles(suppression_hint_counts, label="suppression_hint", limit=10),
            "reason_tag_profiles": self._counter_profiles(reason_tag_counts, label="reason_tag", limit=10),
            "scope_policy": {
                "reference": "heritrix_decide_rules_and_sheets",
                "decide_rule_vocabulary": ["ACCEPT", "REJECT", "PASS"],
                "site_specific_overlay": "future_surt_domain_path_sheet_policy",
                "raw_urls_returned": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_heritrix_bdb_frontier",
                "not_scope_enforcement",
                "not_site_specific_sheet_runtime",
                "raw_urls_not_returned",
            ],
        }

    def frontier_generate_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        top_n: int = 25,
        min_topic_score: int | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if isinstance(top_n, bool) or top_n < 1:
            raise ValueError("top_n must be >= 1")
        if top_n > 1000:
            raise ValueError("top_n must be <= 1000")
        if min_topic_score is not None:
            if isinstance(min_topic_score, bool) or min_topic_score < 0 or min_topic_score > 100:
                raise ValueError("min_topic_score must be between 0 and 100")

        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        now = datetime.now(UTC)
        status_counts: Counter[str] = Counter(str(item.status or "unknown") for item in projected)
        skip_reason_counts: Counter[str] = Counter()
        eligible_candidates: list[RuntimeFrontierItem] = []
        for item in projected:
            skip_reason = self._frontier_generate_skip_reason(
                item,
                now=now,
                min_topic_score=min_topic_score,
            )
            if skip_reason is None:
                eligible_candidates.append(item)
            else:
                skip_reason_counts[skip_reason] += 1

        fetchlist_candidates = eligible_candidates[:top_n]
        topic_scores = [int(getattr(item, "topic_hit_score", 0) or 0) for item in eligible_candidates]
        priorities = [int(item.hints.priority_hint) for item in eligible_candidates]
        return {
            "profile": FRONTIER_GENERATE_READINESS_PROFILE,
            "source": "runtime_frontier_projection",
            "input_limit": limit,
            "input_count": len(projected),
            "input_truncated": projection_truncated,
            "top_n": top_n,
            "min_topic_score": min_topic_score,
            "eligible_candidate_count": len(eligible_candidates),
            "fetchlist_candidate_count": len(fetchlist_candidates),
            "fetchlist_truncated": len(eligible_candidates) > top_n,
            "status_counts": dict(sorted(status_counts.items())),
            "skip_reason_counts": dict(sorted(skip_reason_counts.items())),
            "candidate_score_summary": {
                "max_topic_score": max(topic_scores) if topic_scores else None,
                "min_topic_score": min(topic_scores) if topic_scores else None,
                "max_priority_score": max(priorities) if priorities else None,
                "min_priority_score": min(priorities) if priorities else None,
            },
            "fetchlist_candidates": [
                self._serialize_frontier_generate_candidate(item, rank=rank)
                for rank, item in enumerate(fetchlist_candidates, start=1)
            ],
            "generate_policy": {
                "reference": "apache_nutch_generate_due_fetchlist_topn",
                "eligible_statuses": ["queued", "retry", "revisit"],
                "due_rule": "next_eligible_at_is_null_or_not_future",
                "ranking_source": "active_frontier_strategy_projection_order",
                "raw_urls_returned": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_nutch_crawldb_segment_generator",
                "not_full_frontier_queue",
                "not_live_claim",
                "not_fetch_segment_writer",
                "raw_urls_not_returned",
            ],
        }

    def frontier_crawl_trap_pressure_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        trap_candidate_count = 0
        trap_signal_counts: Counter[str] = Counter()
        trap_reason_tag_counts: Counter[str] = Counter()
        trap_suppression_hint_counts: Counter[str] = Counter()
        trap_path_class_counts: Counter[str] = Counter()
        path_class_counts: Counter[str] = Counter()
        for item in projected:
            path_class = str(getattr(item.hints, "path_class", None) or "unknown")
            path_class_counts[path_class] += 1
            trap_signals = self._frontier_crawl_trap_signals(item)
            if not trap_signals:
                continue
            trap_candidate_count += 1
            trap_path_class_counts[path_class] += 1
            trap_signal_counts.update(trap_signals)
            suppression_hint = item.hints.suppression_hint
            if suppression_hint is not None:
                trap_suppression_hint_counts[str(suppression_hint)] += 1
            for reason_tag in item.hints.reason_tags:
                tag = str(reason_tag)
                if tag in _FRONTIER_CRAWL_TRAP_REASON_TAGS:
                    trap_reason_tag_counts[tag] += 1

        return {
            "profile": FRONTIER_CRAWL_TRAP_PRESSURE_PROFILE,
            "source": "runtime_frontier_projection",
            "candidate_limit": limit,
            "sampled_candidate_count": len(projected),
            "sample_truncated": projection_truncated,
            "trap_candidate_count": trap_candidate_count,
            "non_trap_candidate_count": len(projected) - trap_candidate_count,
            "trap_candidate_rate": round(trap_candidate_count / len(projected), 4) if projected else 0.0,
            "path_class_profiles": self._counter_profiles(path_class_counts, label="path_class", limit=10),
            "trap_path_class_profiles": self._counter_profiles(
                trap_path_class_counts,
                label="path_class",
                limit=10,
            ),
            "trap_signal_profiles": self._counter_profiles(trap_signal_counts, label="trap_signal", limit=10),
            "trap_reason_tag_profiles": self._counter_profiles(
                trap_reason_tag_counts,
                label="reason_tag",
                limit=10,
            ),
            "trap_suppression_hint_profiles": self._counter_profiles(
                trap_suppression_hint_counts,
                label="suppression_hint",
                limit=10,
            ),
            "trap_policy": {
                "reference": "bubing_crawl_trap_resistance_and_heritrix_scope_review",
                "classification_boundary": "crawl_trap_evidence_not_topic_negative_label",
                "path_classes": sorted(_FRONTIER_CRAWL_TRAP_PATH_CLASSES),
                "suppression_hints": sorted(_FRONTIER_CRAWL_TRAP_SUPPRESSION_HINTS),
                "reason_tags": sorted(_FRONTIER_CRAWL_TRAP_REASON_TAGS),
                "raw_urls_returned": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_full_frontier_queue",
                "not_trap_classifier_training",
                "not_topic_relevance_label",
                "not_auto_suppression_update",
                "raw_urls_not_returned",
            ],
        }

    def _frontier_crawl_trap_signals(self, item: RuntimeFrontierItem) -> tuple[str, ...]:
        signals: list[str] = []
        path_class = str(getattr(item.hints, "path_class", "") or "")
        if path_class in _FRONTIER_CRAWL_TRAP_PATH_CLASSES:
            signals.append(f"path_class:{path_class}")
        suppression_hint = item.hints.suppression_hint
        if suppression_hint is not None and str(suppression_hint) in _FRONTIER_CRAWL_TRAP_SUPPRESSION_HINTS:
            signals.append(f"suppression:{suppression_hint}")
        for reason_tag in item.hints.reason_tags:
            tag = str(reason_tag)
            if tag in _FRONTIER_CRAWL_TRAP_REASON_TAGS:
                signals.append(f"reason:{tag}")
        return tuple(dict.fromkeys(signals))

    def _frontier_generate_skip_reason(
        self,
        item: RuntimeFrontierItem,
        *,
        now: datetime,
        min_topic_score: int | None,
    ) -> str | None:
        status = str(item.status or "unknown")
        if status not in {"queued", "retry", "revisit"}:
            return f"status_{status}"
        next_eligible_at = item.next_eligible_at
        if isinstance(next_eligible_at, datetime) and _aware_datetime(next_eligible_at) > now:
            return "future_next_eligible_at"
        if not bool(item.eligible_by_domain):
            return "domain_not_eligible"
        suppression_hint = item.hints.suppression_hint
        if suppression_hint is not None:
            normalized = str(suppression_hint).strip().replace("-", "_") or "unknown"
            return f"suppression_{normalized}"
        if min_topic_score is not None and int(getattr(item, "topic_hit_score", 0) or 0) < min_topic_score:
            return "below_min_topic_score"
        return None

    def _serialize_frontier_generate_candidate(
        self,
        item: RuntimeFrontierItem,
        *,
        rank: int,
    ) -> dict[str, object]:
        return {
            "rank": rank,
            "frontier_id": item.frontier_id,
            "url_id": item.url.id,
            "canonical_hash_prefix": canonical_frontier_hash(canonical_frontier_key(item.url.original_url))[:16],
            "host_hash_prefix": mercator_host_locality_key(item.url.original_url)["host_hash_prefix"],
            "status": item.status,
            "priority_score": item.hints.priority_hint,
            "topic_score": int(getattr(item, "topic_hit_score", 0) or 0),
            "uncertainty_score": int(getattr(item, "topic_uncertainty_score", 100) or 100),
            "branch_yield_adjustment": int(getattr(item, "branch_yield_adjustment", 0) or 0),
            "should_render": bool(item.hints.should_render_hint),
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
        }

    def host_pacing_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        host_budget_sample = db.query(HostBudgetState).order_by(HostBudgetState.id.desc()).limit(limit + 1).all()
        host_budgets = host_budget_sample[:limit]
        host_budget_truncated = len(host_budget_sample) > limit
        wait_reason_counts: dict[str, int] = {}
        for item in projected:
            if self._is_executable_projection(item) or item.status != "blocked":
                continue
            for reason in self._host_pacing_wait_reasons(item):
                wait_reason_counts[reason] = wait_reason_counts.get(reason, 0) + 1

        host_budget_status_counts: dict[str, int] = {}
        saturated_host_budget_count = 0
        cooldown_host_budget_count = 0
        observed_latency_count = 0
        target_latency_configured_count = 0
        over_target_latency_count = 0
        adaptive_delay_configured_count = 0
        now = datetime.now(UTC)
        for state in host_budgets:
            status = str(getattr(state, "status", "unknown") or "unknown")
            host_budget_status_counts[status] = host_budget_status_counts.get(status, 0) + 1
            if self._effective_host_budget_concurrency(state) <= int(getattr(state, "in_flight_count", 0) or 0):
                saturated_host_budget_count += 1
            cooldown_until = getattr(state, "cooldown_until", None)
            if cooldown_until is not None and cooldown_until > now:
                cooldown_host_budget_count += 1
            latency = getattr(state, "rolling_latency_ms", None)
            target_latency = getattr(state, "target_latency_ms", None)
            if isinstance(latency, int):
                observed_latency_count += 1
            if isinstance(target_latency, int):
                target_latency_configured_count += 1
            if isinstance(latency, int) and isinstance(target_latency, int) and latency > target_latency:
                over_target_latency_count += 1
            if isinstance(getattr(state, "adaptive_delay_ms", None), int):
                adaptive_delay_configured_count += 1

        projected_hosts = {
            str(getattr(item.apex_domain, "apex_hostname", "") or "unknown")
            for item in projected
        }
        return {
            "profile": HOST_PACING_PROFILE,
            "source": "runtime_frontier_projection_and_host_budget_states",
            "projected_url_count": len(projected),
            "projected_host_count": len(projected_hosts),
            "scheduler_selectable_count": sum(1 for item in projected if self._is_executable_projection(item)),
            "waiting_count": sum(1 for item in projected if item.status == "blocked"),
            "suppressed_count": sum(1 for item in projected if item.status == "suppressed"),
            "wait_reason_counts": dict(sorted(wait_reason_counts.items())),
            "host_budget_count": len(host_budgets),
            "host_budget_status_counts": dict(sorted(host_budget_status_counts.items())),
            "saturated_host_budget_count": saturated_host_budget_count,
            "cooldown_host_budget_count": cooldown_host_budget_count,
            "latency_profile": {
                "observed_host_budget_count": observed_latency_count,
                "target_latency_configured_count": target_latency_configured_count,
                "over_target_latency_count": over_target_latency_count,
                "adaptive_delay_configured_count": adaptive_delay_configured_count,
            },
            "sample_coverage": {
                "projection_limit": limit,
                "projected_url_count": len(projected),
                "projection_truncated": projection_truncated,
                "host_budget_limit": limit,
                "host_budget_count": len(host_budgets),
                "host_budget_truncated": host_budget_truncated,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_full_frontier_queue",
                "not_runtime_autothrottle_controller",
                "raw_urls_not_returned",
                "not_worker_lease",
            ],
        }

    def frontier_adaptive_refetch_status_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 10000:
            raise ValueError("limit must be <= 10000")
        now = now or datetime.now(UTC)
        sample_rows = (
            db.query(TopicFrontierState)
            .order_by(TopicFrontierState.id.desc())
            .limit(limit + 1)
            .all()
        )
        rows = sample_rows[:limit]
        sample_truncated = len(sample_rows) > limit
        status_counts: Counter[str] = Counter()
        revisit_hint_counts: Counter[str] = Counter()
        due_reason_counts: Counter[str] = Counter()
        waiting_reason_counts: Counter[str] = Counter()
        overdue_bucket_counts: Counter[str] = Counter()
        future_wait_bucket_counts: Counter[str] = Counter()
        retry_waiting_count = 0
        revisit_waiting_count = 0
        due_now_count = 0
        waiting_count = 0
        stale_due_count = 0
        adaptive_signature_count = 0
        adaptive_interval_evidence_count = 0
        selected_count_total = 0
        success_count_total = 0
        failure_count_total = 0
        for row in rows:
            status = str(getattr(row, "crawl_status", "unknown") or "unknown")
            status_counts[status] += 1
            selected_count_total += _safe_int(getattr(row, "selected_count", 0))
            success_count_total += _safe_int(getattr(row, "success_count", 0))
            failure_count_total += _safe_int(getattr(row, "failure_count", 0))
            if isinstance(getattr(row, "last_content_signature", None), str) and row.last_content_signature:
                adaptive_signature_count += 1
            if getattr(row, "revisit_after", None) is not None or getattr(row, "retry_after", None) is not None:
                adaptive_interval_evidence_count += 1
            revisit_hint = self._refetch_revisit_hint_for_state(row)
            if revisit_hint is not None:
                revisit_hint_counts[revisit_hint] += 1
            next_due = self._refetch_due_at(row)
            if status in {"queued", "retry", "revisit"} and (
                next_due is None or _aware_datetime(next_due) <= _aware_datetime(now)
            ):
                due_now_count += 1
                due_reason = self._refetch_due_reason(row, next_due=next_due)
                due_reason_counts[due_reason] += 1
                if next_due is not None:
                    overdue_seconds = int((_aware_datetime(now) - _aware_datetime(next_due)).total_seconds())
                    if overdue_seconds > 0:
                        stale_due_count += 1
                        overdue_bucket_counts[_duration_bucket(overdue_seconds)] += 1
                continue
            if status in {"queued", "retry", "revisit"} and next_due is not None:
                waiting_count += 1
                if status == "retry":
                    retry_waiting_count += 1
                elif status == "revisit":
                    revisit_waiting_count += 1
                wait_seconds = int((_aware_datetime(next_due) - _aware_datetime(now)).total_seconds())
                future_wait_bucket_counts[_duration_bucket(wait_seconds)] += 1
                waiting_reason_counts[self._refetch_waiting_reason(row, next_due=next_due)] += 1

        return {
            "profile": "nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1",
            "source": "topic_frontier_states_refetch_metadata",
            "sample_limit": limit,
            "sampled_state_count": len(rows),
            "sample_truncated": sample_truncated,
            "status_counts": dict(sorted(status_counts.items())),
            "due_now_count": due_now_count,
            "waiting_count": waiting_count,
            "retry_waiting_count": retry_waiting_count,
            "revisit_waiting_count": revisit_waiting_count,
            "stale_due_count": stale_due_count,
            "due_reason_counts": dict(sorted(due_reason_counts.items())),
            "waiting_reason_counts": dict(sorted(waiting_reason_counts.items())),
            "overdue_bucket_counts": dict(sorted(overdue_bucket_counts.items())),
            "future_wait_bucket_counts": dict(sorted(future_wait_bucket_counts.items())),
            "revisit_hint_counts": dict(sorted(revisit_hint_counts.items())),
            "adaptive_refetch_evidence": {
                "last_content_signature_count": adaptive_signature_count,
                "interval_evidence_count": adaptive_interval_evidence_count,
                "selected_count_total": selected_count_total,
                "success_count_total": success_count_total,
                "failure_count_total": failure_count_total,
            },
            "adaptive_refetch_policy": {
                "reference_model": "nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date",
                "current_due_field": "topic_frontier_states.next_eligible_at",
                "fallback_due_fields": ["topic_frontier_states.retry_after", "topic_frontier_states.revisit_after"],
                "content_change_signal": "topic_frontier_states.last_content_signature",
                "interval_policy_source": "FrontierStrategyDescriptor.refetch_policy",
                "status_stream_field": "crawl_status",
                "raw_urls_returned": False,
            },
            "limitations": [
                "read_only_profile",
                "bounded_recent_frontier_states_only",
                "not_full_due_window_scan",
                "not_adaptive_fetchschedule_runtime",
                "not_status_stream_runtime",
                "not_ready_queue_mutation",
                "not_http_validator",
                "not_content_change_detector",
                "not_frontier_claim",
                "not_worker_lease",
                "raw_urls_not_returned",
                "payload_bytes_not_read",
            ],
        }

    def _refetch_due_at(self, row: object) -> datetime | None:
        next_eligible_at = getattr(row, "next_eligible_at", None)
        if isinstance(next_eligible_at, datetime):
            return next_eligible_at
        status = str(getattr(row, "crawl_status", "") or "")
        retry_after = getattr(row, "retry_after", None)
        if status == "retry" and isinstance(retry_after, datetime):
            return retry_after
        revisit_after = getattr(row, "revisit_after", None)
        if status == "revisit" and isinstance(revisit_after, datetime):
            return revisit_after
        return None

    def _refetch_due_reason(self, row: object, *, next_due: datetime | None) -> str:
        if next_due is None:
            return "no_due_timestamp"
        status = str(getattr(row, "crawl_status", "") or "")
        if status == "retry" and getattr(row, "retry_after", None) == next_due:
            return "retry_after_due"
        if status == "revisit" and getattr(row, "revisit_after", None) == next_due:
            return "revisit_after_due"
        return "next_eligible_due"

    def _refetch_waiting_reason(self, row: object, *, next_due: datetime) -> str:
        status = str(getattr(row, "crawl_status", "") or "")
        if status == "retry" and getattr(row, "retry_after", None) == next_due:
            return "retry_after_future"
        if status == "revisit" and getattr(row, "revisit_after", None) == next_due:
            return "revisit_after_future"
        return "next_eligible_future"

    def _refetch_revisit_hint_for_state(self, row: object) -> str | None:
        if str(getattr(row, "crawl_status", "") or "") != "revisit":
            return None
        revisit_after = getattr(row, "revisit_after", None)
        last_selected_at = getattr(row, "last_selected_at", None)
        if not isinstance(revisit_after, datetime) or not isinstance(last_selected_at, datetime):
            return "unknown"
        elapsed_seconds = max(0, int((_aware_datetime(revisit_after) - _aware_datetime(last_selected_at)).total_seconds()))
        refetch_policy = self._runtime_frontier_strategy.refetch_policy
        for hint in ("rapid", "normal", "slow", "rare"):
            policy_seconds = refetch_policy.get(f"{hint}_revisit_seconds")
            if isinstance(policy_seconds, int) and policy_seconds > 0 and abs(elapsed_seconds - policy_seconds) <= 1:
                return hint
        return "custom"

    def frontier_lease_health_profile(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> dict[str, object]:
        now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            sampled_rows = (
                db.query(FrontierReadyQueue)
                .filter(FrontierReadyQueue.crawl_status == "claimed")
                .order_by(FrontierReadyQueue.id.desc())
                .limit(limit + 1)
                .all()
            )
            source = "frontier_ready_queue_claims_bounded_sample"
        else:
            sampled_rows = db.query(FrontierLease).order_by(FrontierLease.id.desc()).limit(limit + 1).all()
            source = "frontier_leases_bounded_sample"
        rows = sampled_rows[:limit]
        lease_sample_truncated = len(sampled_rows) > limit
        status_counts: dict[str, int] = {}
        claimed_age_buckets = {
            "lt_60s": 0,
            "60s_to_10m": 0,
            "10m_to_60m": 0,
            "gte_60m": 0,
            "unknown": 0,
        }
        stale_claimed_count = 0
        renewable_claimed_count = 0
        terminal_count = 0
        renewal_evidence_count = 0
        reclaim_evidence_count = 0
        oldest_claimed_age_seconds: int | None = None
        for row in rows:
            result_json = getattr(row, "result_json", None)
            claim_json: dict[str, object] = {}
            if _is_sqlalchemy_session(db):
                row_key_json = getattr(row, "row_key_json", None)
                claim_json = dict(row_key_json.get("claim") or {}) if isinstance(row_key_json, dict) else {}
                status = str(claim_json.get("status") or getattr(row, "crawl_status", "unknown") or "unknown")
                result_json = dict(row_key_json.get("run_next") or row_key_json.get("reclaim") or {}) if isinstance(row_key_json, dict) else {}
            else:
                status = str(getattr(row, "status", "unknown") or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
            if isinstance(result_json, dict):
                if "frontier_lease_renewal" in result_json:
                    renewal_evidence_count += 1
                if "frontier_reclaim_evidence" in result_json:
                    reclaim_evidence_count += 1
            if status == "claimed":
                expires_at = _parse_optional_datetime(claim_json.get("claim_expires_at")) if claim_json else getattr(row, "expires_at", None)
                if isinstance(expires_at, datetime) and _aware_datetime(expires_at) <= _aware_datetime(now):
                    stale_claimed_count += 1
                else:
                    renewable_claimed_count += 1
                created_at = _parse_optional_datetime(claim_json.get("claimed_at")) if claim_json else getattr(row, "created_at", None)
                if created_at is None:
                    claimed_age_buckets["unknown"] += 1
                    continue
                age_seconds = max(0, int((_aware_datetime(now) - _aware_datetime(created_at)).total_seconds()))
                oldest_claimed_age_seconds = (
                    age_seconds
                    if oldest_claimed_age_seconds is None
                    else max(oldest_claimed_age_seconds, age_seconds)
                )
                if age_seconds < 60:
                    claimed_age_buckets["lt_60s"] += 1
                elif age_seconds < 600:
                    claimed_age_buckets["60s_to_10m"] += 1
                elif age_seconds < 3600:
                    claimed_age_buckets["10m_to_60m"] += 1
                else:
                    claimed_age_buckets["gte_60m"] += 1
            elif status in {"completed", "failed", "blocked", "expired"}:
                terminal_count += 1
        return {
            "profile": "bullmq-sqs-inspired-frontier-lease-health-profile-v1",
            "source": source,
            "sampled_lease_count": len(rows),
            "limit": limit,
            "visibility_timeout_seconds": int(_FRONTIER_LEASE_TTL.total_seconds()),
            "status_counts": dict(sorted(status_counts.items())),
            "claimed_count": status_counts.get("claimed", 0),
            "stale_claimed_count": stale_claimed_count,
            "renewable_claimed_count": renewable_claimed_count,
            "terminal_count": terminal_count,
            "renewal_evidence_count": renewal_evidence_count,
            "reclaim_evidence_count": reclaim_evidence_count,
            "claimed_age_buckets": claimed_age_buckets,
            "oldest_claimed_age_seconds": oldest_claimed_age_seconds,
            "sample_coverage": {
                "lease_limit": limit,
                "sampled_lease_count": len(rows),
                "lease_sample_truncated": lease_sample_truncated,
            },
            "limitations": [
                "bounded_recent_lease_sample",
                "not_full_queue_scan",
                "not_worker_liveness_probe",
                "not_dead_letter_queue",
            ],
        }

    def frontier_cardinality_observation_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        status_counts: dict[str, int] = {}
        topic_score_bucket_counts: dict[str, int] = {}
        full_domains: set[str] = set()
        apex_domains: set[str] = set()
        host_queues: set[str] = set()
        for item in projected:
            status = str(item.status or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
            bucket = _topic_score_bucket(getattr(item, "topic_hit_score", 0))
            topic_score_bucket_counts[bucket] = topic_score_bucket_counts.get(bucket, 0) + 1
            full_domains.add(_full_domain_identity(item.full_domain, item.apex_domain))
            apex_domains.add(str(getattr(item.apex_domain, "apex_hostname", "") or "unknown"))
            host_queues.add(str(getattr(item.apex_domain, "apex_hostname", "") or "unknown"))

        return {
            "profile": FRONTIER_CARDINALITY_OBSERVATION_PROFILE,
            "source": "runtime_frontier_projection",
            "projected_url_count": len(projected),
            "observed_full_domain_count": len(full_domains),
            "observed_apex_domain_count": len(apex_domains),
            "observed_host_queue_count": len(host_queues),
            "status_counts": dict(sorted(status_counts.items())),
            "topic_score_bucket_counts": dict(sorted(topic_score_bucket_counts.items())),
            "sketch_candidate_dimensions": ["url_id", "full_domain", "apex_domain", "host_queue", "topic_score_bucket"],
            "cardinality_plan_hint": {
                "sketch_family": "hll",
                "mergeable": True,
                "default_relative_standard_error": 0.01,
                "counter_scope": "per_shard_dimension",
            },
            "sample_coverage": {
                "limit": limit,
                "sampled_projection_fraction": 1.0,
                "truncated": truncated,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_full_frontier_queue",
                "not_runtime_hll_counter",
                "not_url_seen_store",
                "raw_urls_not_returned",
            ],
        }

    def frontier_url_seen_observation_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        false_positive_rate: float = 0.01,
    ) -> dict[str, object]:
        if isinstance(false_positive_rate, bool) or not 0 < false_positive_rate < 1:
            raise ValueError("false_positive_rate must be greater than 0 and less than 1")

        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        status_counts: Counter[str] = Counter()
        clusters: dict[str, dict[str, object]] = {}
        for item in projected:
            status = str(item.status or "unknown")
            status_counts[status] += 1
            canonical_key = item.canonical_key or canonical_frontier_key(item.url.original_url)
            canonical_hash_prefix = canonical_frontier_hash(canonical_key)[:16]
            cluster = clusters.setdefault(
                canonical_key,
                {
                    "canonical_hash_prefix": canonical_hash_prefix,
                    "frontier_ids": [],
                    "status_counts": Counter(),
                },
            )
            frontier_ids = cluster["frontier_ids"]
            if isinstance(frontier_ids, list):
                frontier_ids.append(item.frontier_id)
            cluster_status_counts = cluster["status_counts"]
            if isinstance(cluster_status_counts, Counter):
                cluster_status_counts[status] += 1

        duplicate_clusters = [
            cluster
            for cluster in clusters.values()
            if isinstance(cluster.get("frontier_ids"), list) and len(cluster["frontier_ids"]) > 1
        ]
        duplicate_clusters.sort(
            key=lambda cluster: (
                -(len(cluster["frontier_ids"]) if isinstance(cluster.get("frontier_ids"), list) else 0),
                str(cluster.get("canonical_hash_prefix") or ""),
            )
        )
        top_duplicate_cluster_limit = 10
        top_duplicate_clusters: list[dict[str, object]] = []
        for cluster in duplicate_clusters[:top_duplicate_cluster_limit]:
            frontier_ids = cluster["frontier_ids"] if isinstance(cluster.get("frontier_ids"), list) else []
            cluster_status_counts = (
                cluster["status_counts"] if isinstance(cluster.get("status_counts"), Counter) else Counter()
            )
            item_count = len(frontier_ids)
            top_duplicate_clusters.append(
                {
                    "canonical_hash_prefix": cluster["canonical_hash_prefix"],
                    "item_count": item_count,
                    "duplicate_item_count": max(0, item_count - 1),
                    "kept_frontier_id": min(frontier_ids) if frontier_ids else None,
                    "status_counts": dict(sorted(cluster_status_counts.items())),
                }
            )

        observed_canonical_key_count = len(clusters)
        canonical_duplicate_url_count = sum(max(0, len(cluster["frontier_ids"]) - 1) for cluster in duplicate_clusters)
        return {
            "profile": FRONTIER_URL_SEEN_OBSERVATION_PROFILE,
            "source": "runtime_frontier_projection",
            "membership_model": "probabilistic_approximate_membership",
            "projected_url_count": len(projected),
            "observed_canonical_key_count": observed_canonical_key_count,
            "canonical_duplicate_url_count": canonical_duplicate_url_count,
            "observed_duplicate_rate": round(canonical_duplicate_url_count / len(projected), 3) if projected else 0.0,
            "status_counts": dict(sorted(status_counts.items())),
            "false_positive_budget": {
                "false_positive_rate": false_positive_rate,
                "expected_false_positive_count_for_sample": math.ceil(observed_canonical_key_count * false_positive_rate),
                "budget_scope": "observed_canonical_key_count",
            },
            "top_duplicate_clusters": top_duplicate_clusters,
            "top_duplicate_cluster_limit": top_duplicate_cluster_limit,
            "top_duplicate_cluster_count": len(top_duplicate_clusters),
            "top_duplicate_cluster_truncated": len(duplicate_clusters) > top_duplicate_cluster_limit,
            "seen_filter_plan_hint": {
                "key_source": "scheduler.url_identity.canonical_frontier_key",
                "hash_algorithm": "sha256",
                "default_false_positive_rate": 0.01,
                "storage_candidates": ["RedisBloom Bloom filter", "RocksDB Bloom filter"],
            },
            "sample_coverage": {
                "limit": limit,
                "sampled_projection_fraction": 1.0,
                "truncated": truncated,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_projection_only",
                "not_full_frontier_queue",
                "not_runtime_membership_check",
                "not_url_seen_store",
                "false_positive_possible",
                "raw_urls_not_returned",
            ],
        }

    def frontier_worker_rebalance_plan(
        self,
        db: Session,
        *,
        limit: int = 500,
        current_worker_ids: list[str],
        next_worker_ids: list[str],
        current_ring_version: str = "current",
        next_ring_version: str = "next",
        replica_count: int = 1,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        plan = build_frontier_worker_rebalance_plan(
            [item.url.original_url for item in projected],
            current_worker_ids=current_worker_ids,
            next_worker_ids=next_worker_ids,
            current_ring_version=current_ring_version,
            next_ring_version=next_ring_version,
            replica_count=replica_count,
        )
        plan["source"] = "runtime_frontier_projection"
        plan["planner_source"] = "scheduler.url_identity.frontier_worker_rebalance_plan"
        plan["sample_coverage"] = {
            "limit": limit,
            "sampled_projection_fraction": 1.0,
            "truncated": truncated,
        }
        return plan

    def _host_pacing_wait_reasons(self, item: RuntimeFrontierItem) -> tuple[str, ...]:
        reasons: list[str] = []
        reason_tags = tuple(getattr(item.hints, "reason_tags", ()) or ())
        if "robots-crawl-delay" in reason_tags:
            reasons.append("robots_crawl_delay")
        if "robots-request-rate" in reason_tags:
            reasons.append("robots_request_rate")
        state = item.frontier_state
        now = datetime.now(UTC)
        if state is not None and getattr(state, "next_eligible_at", None) is not None and state.next_eligible_at > now:
            reasons.append("frontier_next_eligible")
        cooldown_until = getattr(item.apex_domain, "cooldown_until", None)
        if cooldown_until is not None and cooldown_until > now:
            reasons.append("domain_cooldown")
        if "domain-quota-window" in reason_tags:
            reasons.append("domain_quota_window")
        if not reasons and item.next_eligible_at is not None:
            reasons.append("next_eligible")
        return tuple(dict.fromkeys(reasons))

    def _status_flow_summary(self, projected: list[RuntimeFrontierItem]) -> dict[str, object]:
        status_counts: dict[str, int] = {}
        stage_counts = {
            "scheduler_selectable": 0,
            "waiting": 0,
            "suppressed": 0,
            "terminal": 0,
            "unknown": 0,
        }
        for item in projected:
            status = str(item.status or "unknown")
            status_counts[status] = status_counts.get(status, 0) + 1
            if self._is_executable_projection(item):
                stage_counts["scheduler_selectable"] += 1
            elif status == "blocked":
                stage_counts["waiting"] += 1
            elif status == "suppressed":
                stage_counts["suppressed"] += 1
            elif status in {"captured", "failed", "retired"}:
                stage_counts["terminal"] += 1
            else:
                stage_counts["unknown"] += 1
        return {
            "profile": "stormcrawler-inspired-url-status-v1",
            "source": "runtime_frontier_projection",
            "status_counts": dict(sorted(status_counts.items())),
            "stage_counts": stage_counts,
        }

    def _frontier_queue_summary(
        self,
        projected: list[RuntimeFrontierItem],
        *,
        limit: int = 10,
    ) -> dict[str, object]:
        queues: dict[str, list[RuntimeFrontierItem]] = {}
        for item in projected:
            queue_key = str(getattr(item.apex_domain, "apex_hostname", "") or "unknown")
            queues.setdefault(queue_key, []).append(item)

        queue_rows: list[dict[str, object]] = []
        for queue_key, items in queues.items():
            next_eligible_at = self._earliest_next_eligible_at(items)
            priorities = [int(item.hints.priority_hint) for item in items]
            queue_rows.append(
                {
                    "queue_key": queue_key,
                    "total": len(items),
                    "eligible": sum(1 for item in items if self._is_executable_projection(item)),
                    "blocked": sum(1 for item in items if item.status == "blocked"),
                    "suppressed": sum(1 for item in items if item.status == "suppressed"),
                    "terminal": sum(1 for item in items if item.status in {"captured", "failed", "retired"}),
                    "unknown": sum(
                        1
                        for item in items
                        if item.status not in {"queued", "retry", "revisit", "blocked", "suppressed", "captured", "failed", "retired"}
                    ),
                    "next_eligible_at": next_eligible_at,
                    "max_priority": max(priorities) if priorities else None,
                }
            )
        queue_rows.sort(key=lambda row: (-int(row["total"]), str(row["queue_key"])))
        bounded_queue_rows = queue_rows[:limit]
        queue_truncated = len(queue_rows) > limit
        return {
            "profile": "heritrix-inspired-frontier-queue-summary-v1",
            "source": "runtime_frontier_projection",
            "queue_count": len(queue_rows),
            "limit": limit,
            "truncated": queue_truncated,
            "queue_limit": limit,
            "returned_queue_count": len(bounded_queue_rows),
            "queue_truncated": queue_truncated,
            "queues": bounded_queue_rows,
        }

    def run_next(
        self,
        db: Session,
        *,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
    ) -> dict[str, object] | None:
        self._validate_ready_queue_worker_claim_request(
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
        ready_queue_kwargs: dict[str, object] = {}
        if crawl_job_id is not None:
            ready_queue_kwargs["crawl_job_id"] = crawl_job_id
        if worker_id is not None:
            ready_queue_kwargs["worker_id"] = worker_id
        if worker_lease_generation is not None:
            ready_queue_kwargs["worker_lease_generation"] = worker_lease_generation
        ready_queue_result = self.run_next_from_frontier_ready_queue(db, **ready_queue_kwargs)
        if ready_queue_result is not None:
            return ready_queue_result
        self.sync_frontier_ready_queue(db, limit=100)
        ready_queue_result = self.run_next_from_frontier_ready_queue(db, **ready_queue_kwargs)
        if ready_queue_result is not None:
            return ready_queue_result
        if worker_id is not None:
            return None
        if not self.allow_runtime_projection_fallback:
            return None
        fallback_result = self._run_next_from_projection_fallback(db, crawl_job_id=crawl_job_id)
        if fallback_result is None:
            return None
        return self._with_default_run_next_source(fallback_result, "runtime_projection_fallback")

    def _run_next_from_projection_fallback(self, db: Session, *, crawl_job_id: int | None = None) -> dict[str, object] | None:
        self._runtime_frontier_strategy = self._active_frontier_strategy(db)
        self._runtime_frontier_strategy_source = self._active_frontier_strategy_source
        projected = self.project_frontier(db, limit=100, include_suppressed=False)
        executable = [item for item in projected if self._is_executable_projection(item)]
        now = datetime.now(UTC)
        crawl_job: CrawlJob | None = None
        if crawl_job_id is not None:
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=crawl_job_id, now=now)
        chosen: RuntimeFrontierItem | None = None
        host_budget_state: HostBudgetState | None = None
        host_budget_policy_blocked = False
        for item in executable:
            candidate_budget = self._ensure_host_budget_state(db, item.apex_domain)
            self._sync_host_budget_yield(candidate_budget, item, now=now)
            if not self._host_budget_policy_allows(candidate_budget, now=now):
                host_budget_policy_blocked = True
                continue
            if self._host_budget_has_capacity(candidate_budget):
                chosen = item
                host_budget_state = candidate_budget
                break
        if chosen is None:
            reason = (
                "host_budget_policy"
                if host_budget_policy_blocked
                else "host_budget_concurrency"
                if executable
                else "no_eligible_candidates"
                if projected
                else "no_candidates"
            )
            empty_payload = {"status": "no_eligible", "reason": reason}
            self._attach_frontier_decision_audit(
                empty_payload,
                decision_kind="run_next",
                projected=projected,
                selected=None,
                status="no_eligible",
                reason=reason,
            )
            self._add_frontier_decision_audit_compat(db, result=empty_payload)
            db.commit()
            return None

        attempt_count = chosen.attempt_count + 1
        if crawl_job is None:
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=None, now=now)
        if getattr(crawl_job, "scorer_version", None) is None:
            crawl_job.scorer_version = chosen.scorer_version
        frontier_state = self._ensure_runtime_frontier_state(db, chosen, now=now)
        if frontier_state is not None:
            self._mark_frontier_selected(frontier_state, now=now)
        self._claim_host_budget_capacity(host_budget_state)
        lease = self._claim_frontier_lease(chosen, now=now)
        self._add_frontier_lease_compat(db, lease)
        self._flush_if_possible(db)
        attempt = self._record_frontier_attempt(
            db,
            crawl_job=crawl_job,
            item=chosen,
            frontier_state=frontier_state,
            lease=lease,
            host_budget_state=host_budget_state,
            now=now,
        )
        self._flush_if_possible(db)

        chosen.url.last_attempted_at = now
        db.commit()

        execution_started_at = self._monotonic()
        try:
            result = self.script_execution.execute_url(db, url=chosen.url.original_url, url_id=chosen.url.id)
        except TrialExecutionError as exc:
            error_kind = _runtime_error_kind(exc.error_kind)
            payload = {
                "status": "trial_failed",
                "package_id": exc.package_id,
                "trial_run_id": exc.trial_run_id,
                "error_kind": error_kind,
                "reason": exc.reason,
            }
            recorded_payload = self._with_run_policy_evidence(payload, chosen)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="trial_failed",
                reason=exc.reason,
            )
            self._finish_frontier_attempt(
                attempt,
                status="trial_failed",
                result=recorded_payload,
                error_kind=error_kind,
                error_message=exc.reason,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="failed", result=recorded_payload)
            db.commit()
            return payload
        except Exception as exc:
            payload = {"status": "failed", "error_kind": type(exc).__name__, "error": str(exc)}
            recorded_payload = self._with_run_policy_evidence(payload, chosen)
            chosen.url.consecutive_failures += 1
            chosen.url.last_error_kind = type(exc).__name__
            if frontier_state is not None:
                self._mark_frontier_failure(frontier_state, now=now)
            self._record_domain_failure(chosen.apex_domain, attempt_count=attempt_count, now=now)
            before_budget = self._host_budget_state_snapshot(host_budget_state)
            self._mark_host_budget_failure(host_budget_state, chosen.apex_domain, now=now)
            self._release_host_budget_capacity(host_budget_state)
            after_budget = self._host_budget_state_snapshot(host_budget_state)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="failed",
                reason=type(exc).__name__,
            )
            self._finish_frontier_attempt(
                attempt,
                status="failed",
                result=recorded_payload,
                error_kind=type(exc).__name__,
                error_message=str(exc),
                db=db,
                lease=lease,
            )
            self._record_frontier_learning_event(
                db,
                event_type="frontier_attempt_failure",
                item=chosen,
                frontier_state=frontier_state,
                attempt=attempt,
                crawl_job=crawl_job,
                host_budget_state=host_budget_state,
                before_json={"host_budget": before_budget},
                after_json={"host_budget": after_budget},
                evidence_json={"result": recorded_payload},
                effective_at=now,
            )
            self._finish_frontier_lease(lease, status="failed", result=recorded_payload)
            db.commit()
            raise

        if isinstance(result, TrialBlockedResult):
            payload = {
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
            }
            recorded_payload = self._with_run_policy_evidence(payload, chosen)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="blocked_trial_quota",
                reason=result.reason,
            )
            self._finish_frontier_attempt(
                attempt,
                status="blocked_trial_quota",
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="blocked", result=recorded_payload)
            db.commit()
            return payload

        if isinstance(result, TrialCapturedResult):
            payload = {
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
            }
            recorded_payload = self._with_run_policy_evidence(payload, chosen)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status=result.status,
                reason="selected",
            )
            self._finish_frontier_attempt(
                attempt,
                status=result.status,
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
            db.commit()
            return payload

        if result.is_trial:
            payload = {
                "status": "trial_captured",
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "trial_run_id": result.trial_run_id,
            }
            recorded_payload = self._with_run_policy_evidence(payload, chosen)
            self._attach_frontier_decision_audit(
                recorded_payload,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="trial_captured",
                reason="selected",
            )
            self._finish_frontier_attempt(
                attempt,
                status="trial_captured",
                result=recorded_payload,
                db=db,
                lease=lease,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
            db.commit()
            return payload

        execution_latency_ms = self._execution_latency_ms(execution_started_at)
        chosen.url.last_success_at = now
        chosen.url.last_capture_id = result.capture_id
        chosen.url.last_http_status = None
        chosen.url.last_error_kind = None
        chosen.url.consecutive_failures = 0
        if frontier_state is not None:
            self._mark_frontier_success(
                frontier_state,
                now=now,
                revisit_hint=getattr(chosen.hints, "revisit_hint", "normal"),
                content_signature=self._extract_content_signature(result.result),
            )
        self._record_domain_success(chosen.apex_domain, now=now)
        before_budget = self._host_budget_state_snapshot(host_budget_state)
        self._mark_host_budget_success(
            host_budget_state,
            chosen.apex_domain,
            now=now,
            execution_latency_ms=execution_latency_ms,
        )
        self._release_host_budget_capacity(host_budget_state)
        after_budget = self._host_budget_state_snapshot(host_budget_state)
        payload = {
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "script_id": result.script_id,
            "script_path": result.script_path,
            "execution_latency_ms": execution_latency_ms,
        }
        payload.update(self._capture_result_evidence(result.result))
        recorded_payload = self._with_run_policy_evidence(payload, chosen)
        self._attach_frontier_decision_audit(
            recorded_payload,
            decision_kind="run_next",
            projected=projected,
            selected=chosen,
            status="captured",
            reason="selected",
        )
        self._update_attempt_host_budget_snapshot(attempt, host_budget_state)
        self._finish_frontier_attempt(
            attempt,
            status="captured",
            result=recorded_payload,
            db=db,
            lease=lease,
        )
        self._record_frontier_learning_event(
            db,
            event_type="frontier_attempt_success",
            item=chosen,
            frontier_state=frontier_state,
            attempt=attempt,
            crawl_job=crawl_job,
            host_budget_state=host_budget_state,
            before_json={"host_budget": before_budget},
            after_json={"host_budget": after_budget},
            evidence_json={"result": recorded_payload},
            effective_at=now,
        )
        self._finish_frontier_lease(lease, status="completed", result=recorded_payload)
        db.commit()

        return payload

    def _candidate_rows(
        self,
        db: Session,
        *,
        batch_size: int = 5000,
        include_suppressed: bool = False,
    ) -> list[object]:
        """Load frontier candidates with server-side filtering for scalability.

        Execution projections prefilter durable non-runnable states before
        applying the bounded batch. Diagnostic projections keep those rows so
        operator views can still explain suppressed, terminal, and waiting URLs.
        """
        now = datetime.now(UTC)

        # Base query with joins
        base_query = (
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.is_deleted.is_(False))
        )

        if not include_suppressed:
            base_query = base_query.filter(
                db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
                db_or(ApexDomain.cooldown_until.is_(None), ApexDomain.cooldown_until <= now),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.suppression_reason.is_(None),
                ),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit")),
                ),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.next_eligible_at.is_(None),
                    TopicFrontierState.next_eligible_at <= now,
                ),
            )

        # Order by priority (topic_score desc, then id asc for stability)
        base_query = base_query.order_by(
            TopicFrontierState.topic_score.desc().nullslast(),
            Url.id.asc(),
        )

        # Apply batch size limit
        base_query = base_query.limit(batch_size)

        return base_query.all()

    def _candidate_rows_paginated(
        self,
        db: Session,
        *,
        batch_size: int = 5000,
        after_url_id: int | None = None,
        include_suppressed: bool = False,
    ) -> list[object]:
        """Load frontier candidates using keyset pagination for large datasets.

        Uses Url.id as the pagination cursor. Each call returns the next batch
        of candidates with IDs greater than after_url_id. Execution projections
        apply the same durable-state prefilters as _candidate_rows().
        """
        now = datetime.now(UTC)

        base_query = (
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.is_deleted.is_(False))
        )

        if not include_suppressed:
            base_query = base_query.filter(
                db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
                db_or(ApexDomain.cooldown_until.is_(None), ApexDomain.cooldown_until <= now),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.suppression_reason.is_(None),
                ),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit")),
                ),
                db_or(
                    TopicFrontierState.id.is_(None),
                    TopicFrontierState.next_eligible_at.is_(None),
                    TopicFrontierState.next_eligible_at <= now,
                ),
            )

        # Keyset pagination: continue from last seen URL ID
        if after_url_id is not None:
            base_query = base_query.filter(Url.id > after_url_id)

        # Order by id for stable keyset pagination
        base_query = base_query.order_by(Url.id.asc())

        # Apply batch size limit
        base_query = base_query.limit(batch_size)

        return base_query.all()

    def _recent_domain_attempt_info(
        self,
        rows: list[_FrontierRow],
        *,
        now: datetime,
    ) -> dict[int, _DomainAttemptInfo]:
        count_by_domain: dict[int, int] = {}
        oldest_by_domain: dict[int, datetime] = {}
        latest_by_domain: dict[int, datetime] = {}
        attempts_by_domain: dict[int, list[datetime]] = {}
        for row in rows:
            url_row = row.url
            apex_domain = row.apex_domain
            if url_row.last_attempted_at is None:
                continue
            attempts_by_domain.setdefault(apex_domain.id, []).append(url_row.last_attempted_at)
            if now - url_row.last_attempted_at > _DOMAIN_QUOTA_WINDOW:
                continue
            count_by_domain[apex_domain.id] = count_by_domain.get(apex_domain.id, 0) + 1
            oldest = oldest_by_domain.get(apex_domain.id)
            if oldest is None or url_row.last_attempted_at < oldest:
                oldest_by_domain[apex_domain.id] = url_row.last_attempted_at
            latest = latest_by_domain.get(apex_domain.id)
            if latest is None or url_row.last_attempted_at > latest:
                latest_by_domain[apex_domain.id] = url_row.last_attempted_at
        return {
            apex_domain_id: _DomainAttemptInfo(
                count_in_quota_window=count_by_domain.get(apex_domain_id, 0),
                oldest_in_quota_window=oldest_by_domain.get(apex_domain_id),
                latest_in_quota_window=latest_by_domain.get(apex_domain_id),
                attempted_at=tuple(sorted(attempts, reverse=True)),
            )
            for apex_domain_id, attempts in attempts_by_domain.items()
        }

    def _domain_is_over_quota(self, *, recent_domain_attempt_count: int) -> bool:
        return recent_domain_attempt_count >= _DOMAIN_QUOTA_LIMIT

    def _domain_next_eligible_at(
        self,
        *,
        cooldown_until: datetime | None,
        over_quota: bool,
        oldest_attempt_in_window: datetime | None,
        now: datetime,
    ) -> datetime | None:
        if not over_quota and (cooldown_until is None or cooldown_until <= now):
            return None
        candidates: list[datetime] = []
        if cooldown_until is not None and cooldown_until > now:
            candidates.append(cooldown_until)
        if over_quota and oldest_attempt_in_window is not None:
            candidates.append(oldest_attempt_in_window + _DOMAIN_QUOTA_WINDOW)
        return max(candidates) if candidates else None

    def _build_projection(
        self,
        url_row: Url,
        full_domain: FullDomain,
        apex_domain: ApexDomain,
        *,
        frontier_state: TopicFrontierState | None = None,
        source_frontier_state: TopicFrontierState | None = None,
        now: datetime,
        recent_domain_attempt_count: int,
        oldest_attempt_in_window: datetime | None,
        latest_attempt_in_window: datetime | None = None,
        domain_attempted_at: tuple[datetime, ...] = (),
        branch_yield_maps: _BranchYieldMaps | None = None,
        scorer_version: str = TOPIC_LINK_SCORER_VERSION,
    ) -> RuntimeFrontierItem:
        latest_state = LatestUrlState(
            last_attempted_at=url_row.last_attempted_at,
            last_success_at=url_row.last_success_at,
            last_capture_id=url_row.last_capture_id,
            last_http_status=url_row.last_http_status,
            last_error_kind=url_row.last_error_kind,
            consecutive_failures=url_row.consecutive_failures,
        )
        hints = self._evaluate_path_heuristics(url_row.original_url, latest_state=latest_state)
        hints = self._apply_rendering_policy(hints)
        over_quota = self._domain_is_over_quota(recent_domain_attempt_count=recent_domain_attempt_count)
        if over_quota:
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, "domain-quota-window")))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint="domain-quota-window",
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        domain_policy_suppression = _domain_policy_suppression(apex_domain)
        if domain_policy_suppression is not None:
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, domain_policy_suppression)))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=domain_policy_suppression,
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        hard_suppression = domain_policy_suppression or ("domain-quota-window" if over_quota else None)
        focus_suppression = self._focus_policy_suppression(
            frontier_state=frontier_state,
            source_frontier_state=source_frontier_state,
        )
        persisted_suppression = (
            focus_suppression or frontier_state.suppression_reason if frontier_state is not None else focus_suppression
        )
        if frontier_state is not None:
            extra_reasons = tuple(reason for reason in (hard_suppression, persisted_suppression) if reason is not None)
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, *extra_reasons)))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=frontier_state.priority_score,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=hard_suppression or persisted_suppression,
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        robots_policy_evidence = self._robots_policy_evidence_for_item(url_row.original_url, apex_domain)
        if (
            self._runtime_frontier_strategy.robots_policy.get("respect_allow_disallow") is True
            and robots_policy_evidence.get("status") == "disallowed"
        ):
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, "robots-disallowed")))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=hard_suppression or hints.suppression_hint or "robots-disallowed",
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        eligible_by_domain = (
            domain_policy_suppression is None
            and not over_quota
            and (apex_domain.cooldown_until is None or apex_domain.cooldown_until <= now)
        )
        next_eligible = None
        if domain_policy_suppression is None:
            next_eligible = self._domain_next_eligible_at(
                cooldown_until=apex_domain.cooldown_until,
                over_quota=over_quota,
                oldest_attempt_in_window=oldest_attempt_in_window,
                now=now,
            )
        frontier_next_eligible = self._frontier_next_eligible_at(frontier_state, now=now)
        if frontier_next_eligible is not None:
            next_eligible = max(
                candidate for candidate in (next_eligible, frontier_next_eligible) if candidate is not None
            )
        robots_next_eligible = self._robots_next_eligible_at(
            robots_policy_evidence,
            latest_attempt_in_window=latest_attempt_in_window,
            domain_attempted_at=domain_attempted_at,
            now=now,
        )
        if robots_next_eligible is not None:
            robots_next_eligible_at, robots_reason_tags = robots_next_eligible
            next_eligible = max(
                candidate for candidate in (next_eligible, robots_next_eligible_at) if candidate is not None
            )
            if hints.suppression_hint is None:
                hints = PathHeuristicHints(
                    path_class=getattr(hints, "path_class", "other"),
                    priority_hint=hints.priority_hint,
                    revisit_hint=getattr(hints, "revisit_hint", "normal"),
                    suppression_hint=None,
                    should_render_hint=hints.should_render_hint,
                    reason_tags=tuple(dict.fromkeys((*hints.reason_tags, *robots_reason_tags))),
                )
        status = self._projected_status(latest_state, hints, eligible_by_domain)
        if frontier_state is not None and hard_suppression is None and hints.suppression_hint is None:
            status = frontier_state.crawl_status
        if (
            (frontier_next_eligible is not None or robots_next_eligible is not None)
            and hard_suppression is None
            and hints.suppression_hint is None
        ):
            status = "blocked"
        branch_yield_maps = branch_yield_maps or _BranchYieldMaps(by_host={}, by_path_signature={})
        host_key = getattr(apex_domain, "apex_hostname", None)
        path_signature = self._path_signature(url_row.original_url)
        branch_yield_adjustment = self._branch_yield_adjustment(
            branch_yield_maps,
            host_key=host_key,
            path_signature=path_signature,
        )
        branch_yield_score = self._branch_yield_score(
            branch_yield_maps,
            host_key=host_key,
            path_signature=path_signature,
        )
        topic_breakdown = (
            dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else None
        )
        if branch_yield_adjustment != 0:
            if topic_breakdown is None:
                topic_breakdown = {}
            topic_breakdown["branch_yield_adjustment"] = branch_yield_adjustment
        return RuntimeFrontierItem(
            frontier_id=url_row.id,
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            hints=hints,
            status=status,
            eligible_by_domain=eligible_by_domain,
            next_eligible_at=next_eligible,
            attempt_count=url_row.consecutive_failures,
            topic_hit_score=frontier_state.topic_score if frontier_state is not None else 0,
            topic_uncertainty_score=frontier_state.uncertainty_score if frontier_state is not None else 100,
            topic_breakdown=topic_breakdown,
            branch_yield_adjustment=branch_yield_adjustment,
            branch_yield_score=branch_yield_score,
            scorer_version=scorer_version,
            frontier_state=frontier_state,
            robots_policy_evidence=robots_policy_evidence,
        )

    def _robots_policy_evidence_for_item(self, target_url: str, apex_domain: ApexDomain) -> dict[str, object]:
        split = urlsplit(target_url)
        base_evidence = {
            "status": "not_evaluated",
            "target_url": target_url,
            "robots_url": f"{split.scheme}://{split.netloc}/robots.txt",
            "policy": dict(self._runtime_frontier_strategy.robots_policy),
            "missing": ["robots_body_not_available"],
        }
        notes = getattr(apex_domain, "notes_json", None)
        if not isinstance(notes, dict):
            return base_evidence
        robots_body = notes.get("robots_txt_body")
        if not isinstance(robots_body, str) or not robots_body.strip():
            return base_evidence
        result = evaluate_robots_policy(target_url, robots_body)
        return {
            "status": "allowed" if result.allowed else "disallowed",
            "target_url": target_url,
            "robots_url": result.robots_url,
            "policy": dict(self._runtime_frontier_strategy.robots_policy),
            "source": "apex_domain.notes_json.robots_txt_body",
            "result": result.to_evidence_json(),
        }

    def _robots_next_eligible_at(
        self,
        robots_policy_evidence: dict[str, object],
        *,
        latest_attempt_in_window: datetime | None,
        domain_attempted_at: tuple[datetime, ...],
        now: datetime,
    ) -> tuple[datetime, tuple[str, ...]] | None:
        result = robots_policy_evidence.get("result")
        if not isinstance(result, dict):
            return None
        candidates: list[tuple[datetime, str]] = []
        if (
            self._runtime_frontier_strategy.robots_policy.get("respect_crawl_delay") is True
            and latest_attempt_in_window is not None
        ):
            delay = result.get("crawl_delay_seconds")
            if isinstance(delay, int) and delay > 0:
                next_eligible = latest_attempt_in_window + timedelta(seconds=delay)
                if next_eligible > now:
                    candidates.append((next_eligible, "robots-crawl-delay"))
        if self._runtime_frontier_strategy.robots_policy.get("respect_request_rate") is True:
            request_rate = result.get("request_rate")
            if isinstance(request_rate, dict):
                requests = request_rate.get("requests")
                seconds = request_rate.get("seconds")
                if isinstance(requests, int) and isinstance(seconds, int) and requests > 0 and seconds > 0:
                    window = timedelta(seconds=seconds)
                    attempts_in_window = tuple(
                        attempted
                        for attempted in domain_attempted_at
                        if attempted <= now and now - attempted <= window
                    )
                    if len(attempts_in_window) >= requests:
                        limiting_attempt = attempts_in_window[requests - 1]
                        next_eligible = limiting_attempt + window
                        if next_eligible > now:
                            candidates.append((next_eligible, "robots-request-rate"))
        if not candidates:
            return None
        next_eligible_at = max(next_eligible for next_eligible, _reason in candidates)
        return next_eligible_at, tuple(reason for _next_eligible, reason in candidates)

    def _focus_policy_suppression(
        self,
        *,
        frontier_state: TopicFrontierState | None,
        source_frontier_state: TopicFrontierState | None,
    ) -> str | None:
        if frontier_state is None or source_frontier_state is None:
            return None
        focus_policy = self._runtime_frontier_strategy.focus_policy
        if focus_policy.get("mode") != "hard-focus":
            return None
        if focus_policy.get("irrelevant_page_outlink_policy") != "discard":
            return None
        if source_frontier_state.topic_score <= 0:
            return "hard-focus-source-irrelevant"
        return None

    def _apply_rendering_policy(self, hints: PathHeuristicHints) -> PathHeuristicHints:
        mode = self._runtime_frontier_strategy.rendering_policy.get("browser_capture_mode")
        if mode == "always":
            return PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=hints.suppression_hint,
                should_render_hint=True,
                reason_tags=tuple(dict.fromkeys((*hints.reason_tags, "rendering-policy-always"))),
            )
        if mode == "never":
            return PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=hints.suppression_hint,
                should_render_hint=False,
                reason_tags=tuple(dict.fromkeys((*hints.reason_tags, "rendering-policy-never"))),
            )
        return hints

    def _projected_status(
        self,
        latest_state: LatestUrlState,
        hints: PathHeuristicHints,
        eligible_by_domain: bool,
    ) -> str:
        if hints.suppression_hint == "domain-quota-window":
            return "blocked"
        if hints.suppression_hint is not None:
            return "suppressed"
        if not eligible_by_domain:
            return "blocked"
        if self._is_retry_candidate(latest_state):
            return "retry"
        if self._is_revisit_candidate(latest_state):
            return "revisit"
        return "queued"

    def _projection_sort_key(self, item: RuntimeFrontierItem) -> tuple[int, ...]:
        ranking_factors = self._runtime_frontier_strategy.ranking_factors
        factor_keys: list[int] = []
        for factor in ranking_factors:
            if factor in {"domain_eligibility", "suppression"}:
                continue
            factor_keys.append(-self._projection_ranking_factor_value(item, factor, ranking_factors))
        return (
            0 if item.eligible_by_domain else 1,
            0 if item.hints.suppression_hint is None else 1,
            *factor_keys,
            item.frontier_id,
        )

    def _projection_ranking_factor_value(
        self,
        item: RuntimeFrontierItem,
        factor: str,
        ranking_factors: tuple[str, ...],
    ) -> int:
        if factor == "topic_score":
            score = item.topic_hit_score
            if "branch_yield_adjustment" in ranking_factors:
                score += item.branch_yield_adjustment
            return score
        if factor == "branch_yield_adjustment":
            if "topic_score" in ranking_factors:
                return 0
            return item.branch_yield_adjustment
        if factor == "uncertainty":
            return item.topic_uncertainty_score
        if factor == "path_priority":
            return item.hints.priority_hint
        if factor == "render_hint":
            return int(item.hints.should_render_hint)
        return 0

    def _branch_yield_maps(
        self,
        db: Session,
        scorer_version: str = TOPIC_LINK_SCORER_VERSION,
    ) -> _BranchYieldMaps:
        try:
            rows = (
                db.query(BranchYieldMetric)
                .filter(
                    BranchYieldMetric.scorer_version == scorer_version,
                )
                .order_by(BranchYieldMetric.scope_type.asc(), BranchYieldMetric.scope_key.asc())
                .limit(2000)
                .all()
            )
            by_host = {
                str(row.scope_key): int(row.yield_score)
                for row in rows
                if getattr(row, "scope_type", None) == "host" and getattr(row, "scope_key", None)
            }
            by_path_signature = {
                str(row.scope_key): int(row.yield_score)
                for row in rows
                if getattr(row, "scope_type", None) == "path_signature" and getattr(row, "scope_key", None)
            }
            return _BranchYieldMaps(by_host=by_host, by_path_signature=by_path_signature)
        except (AttributeError, TypeError):
            return _BranchYieldMaps(by_host={}, by_path_signature={})

    def _active_topic_scorer_version(self, db: Session) -> str:
        query_side_effect = getattr(getattr(db, "query", None), "side_effect", None)
        if query_side_effect is not None and not callable(query_side_effect):
            return TOPIC_LINK_SCORER_VERSION
        try:
            row = (
                db.query(TopicScorerVersion)
                .filter(
                    TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                    TopicScorerVersion.status == "active",
                )
                .order_by(TopicScorerVersion.activated_at.desc(), TopicScorerVersion.id.desc())
                .first()
            )
        except Exception:
            return TOPIC_LINK_SCORER_VERSION
        if isinstance(row, TopicScorerVersion) and row.version:
            return row.version
        return TOPIC_LINK_SCORER_VERSION

    def _path_signature(self, url: str) -> str:
        path = urlsplit(url).path or "/"
        return re.sub(r"/\d+(?=/|$)", "/:id", path)

    def _branch_yield_adjustment(
        self,
        branch_yield_maps: _BranchYieldMaps,
        *,
        host_key: str | None,
        path_signature: str | None,
    ) -> int:
        raw = 0
        if host_key is not None:
            raw += branch_yield_maps.by_host.get(host_key, 0)
        if path_signature is not None:
            raw += branch_yield_maps.by_path_signature.get(path_signature, 0)
        return max(-10, min(10, round(raw / 8)))

    def _branch_yield_score(
        self,
        branch_yield_maps: _BranchYieldMaps,
        *,
        host_key: str | None,
        path_signature: str | None,
    ) -> int | None:
        _ = path_signature
        if host_key is None:
            return None
        return branch_yield_maps.by_host.get(host_key)

    def _is_executable_projection(self, item: RuntimeFrontierItem) -> bool:
        return (
            item.eligible_by_domain
            and item.next_eligible_at is None
            and item.status in {"queued", "retry", "revisit"}
            and item.hints.suppression_hint is None
        )

    def _serialize_decision_item(self, item: RuntimeFrontierItem) -> dict[str, object]:
        payload = {
            "frontier_id": item.frontier_id,
            "url_id": item.url.id,
            "url": item.url.original_url,
            "status": item.status,
            "suggested_priority": item.hints.priority_hint,
            "reason": ",".join(item.hints.reason_tags) if item.hints.reason_tags else None,
            "should_render": item.hints.should_render_hint,
            "suppression_hint": item.hints.suppression_hint,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
            "attempt_count": item.attempt_count,
            "topic_hit_score": getattr(item, "topic_hit_score", 0),
            "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
            "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
            "decision_rule_evidence": self._decision_rule_evidence(item),
        }
        branch_yield_adjustment = getattr(item, "branch_yield_adjustment", 0)
        if branch_yield_adjustment:
            payload["branch_yield_adjustment"] = branch_yield_adjustment
        scorer_version = getattr(item, "scorer_version", TOPIC_LINK_SCORER_VERSION)
        if scorer_version != TOPIC_LINK_SCORER_VERSION:
            payload["scorer_version"] = scorer_version
        graph_feature_summary = self._graph_feature_audit_summary(item)
        if graph_feature_summary is not None:
            payload["graph_feature_audit_summary"] = graph_feature_summary
        canonical_key = getattr(item, "canonical_key", None)
        if canonical_key:
            payload["canonical_key"] = canonical_key
        duplicate_of_frontier_id = getattr(item, "duplicate_of_frontier_id", None)
        if duplicate_of_frontier_id is not None:
            payload["duplicate_of_frontier_id"] = duplicate_of_frontier_id
        return payload

    def _graph_feature_audit_summary(self, item: RuntimeFrontierItem) -> dict[str, object] | None:
        frontier_state = getattr(item, "frontier_state", None)
        metadata = getattr(frontier_state, "metadata_json", None)
        if not isinstance(metadata, dict):
            return None
        feature_log = metadata.get("topic_feature_log")
        if not isinstance(feature_log, dict):
            return None
        adjustment = feature_log.get("graph_priority_adjustment")
        if not isinstance(adjustment, dict):
            return None
        matched_signals = feature_log.get("matched_signals")
        return {
            "profile": "graphx-inspired-frontier-graph-feature-audit-summary-v1",
            "source": str(adjustment.get("source") or "precomputed_topic_graph_features"),
            "graph_feature_version": str(feature_log.get("graph_feature_version") or "unknown"),
            "target_url_id": _int_or_default(adjustment.get("target_url_id"), 0),
            "in_degree": _int_or_default(adjustment.get("in_degree"), 0),
            "observation_count": _int_or_default(adjustment.get("observation_count"), 0),
            "max_topic_score": _int_or_default(adjustment.get("max_topic_score"), 0),
            "bonus": _int_or_default(adjustment.get("bonus"), 0),
            "cap": _int_or_default(adjustment.get("cap"), 0),
            "matched_graph_signal": isinstance(matched_signals, list) and "graph_inlink_bonus" in matched_signals,
            "raw_url_persisted": False,
            "limitations": ["precomputed_feature_only", "no_live_graph_traversal", "raw_url_not_returned"],
        }

    def _decision_rule_evidence(self, item: RuntimeFrontierItem) -> dict[str, object]:
        status = str(item.status or "unknown")
        next_eligible_at = item.next_eligible_at.isoformat() if item.next_eligible_at else None
        return {
            "profile": "heritrix-inspired-frontier-decision-rule-evidence-v1",
            "source": "runtime_frontier_projection",
            "final_decision": self._decision_rule_final_decision(item),
            "rules": [
                {
                    "rule": "status",
                    "decision": self._decision_rule_status_decision(status),
                    "evidence": {"status": status},
                },
                {
                    "rule": "domain_eligibility",
                    "decision": "passed" if item.eligible_by_domain else "blocked",
                    "evidence": {"eligible_by_domain": item.eligible_by_domain},
                },
                {
                    "rule": "suppression",
                    "decision": "passed" if item.hints.suppression_hint is None else "suppressed",
                    "evidence": {
                        "suppression_hint": item.hints.suppression_hint,
                        "reason_tags": list(item.hints.reason_tags),
                    },
                },
                {
                    "rule": "time",
                    "decision": "passed" if next_eligible_at is None else "waiting",
                    "evidence": {"next_eligible_at": next_eligible_at},
                },
            ],
        }

    def _decision_rule_final_decision(self, item: RuntimeFrontierItem) -> str:
        if self._is_executable_projection(item):
            return "scheduler_selectable"
        if item.hints.suppression_hint is not None or item.status == "suppressed":
            return "suppressed"
        if item.status in {"captured", "failed", "retired"}:
            return "terminal"
        if not item.eligible_by_domain or item.next_eligible_at is not None or item.status == "blocked":
            return "blocked"
        return "unknown"

    def _decision_rule_status_decision(self, status: str) -> str:
        if status in {"queued", "retry", "revisit"}:
            return "selectable_status"
        if status == "blocked":
            return "blocked_status"
        if status == "suppressed":
            return "suppressed_status"
        if status in {"captured", "failed", "retired"}:
            return "terminal_status"
        return "unknown_status"

    def _frontier_scope_decision(self, item: RuntimeFrontierItem) -> str:
        if self._is_executable_projection(item):
            return "in_scope_ready"
        if item.hints.suppression_hint is not None or item.status == "suppressed":
            return "out_of_scope"
        if item.status in {"captured", "failed", "retired"}:
            return "terminal"
        if not item.eligible_by_domain or item.next_eligible_at is not None or item.status == "blocked":
            return "in_scope_waiting"
        return "unknown"

    def _frontier_scope_rule_names(self, item: RuntimeFrontierItem) -> list[str]:
        rules: list[str] = [f"status:{self._decision_rule_status_decision(str(item.status or 'unknown'))}"]
        rules.append("domain:passed" if item.eligible_by_domain else "domain:blocked")
        if item.hints.suppression_hint is None:
            rules.append("suppression:passed")
        else:
            rules.append(f"suppression:{item.hints.suppression_hint}")
        rules.append("time:waiting" if item.next_eligible_at is not None else "time:passed")
        return rules

    def _counter_profiles(self, counter: Counter[str], *, label: str, limit: int) -> list[dict[str, object]]:
        return [
            {label: key, "candidate_count": counter[key]}
            for key in sorted(counter, key=lambda key: (-counter[key], key))[:limit]
        ]

    def _earliest_next_eligible_at(self, items: list[RuntimeFrontierItem]) -> str | None:
        next_times = [item.next_eligible_at for item in items if item.next_eligible_at is not None]
        if not next_times:
            return None
        return min(next_times).isoformat()

    def _candidate_snapshot(self, items: list[RuntimeFrontierItem], *, limit: int = 25) -> dict[str, object]:
        snapshot_items = [self._serialize_decision_item(item) for item in items[:limit]]
        return {
            "profile": "compact-frontier-candidate-snapshot-v1",
            "items": snapshot_items,
            "limit": limit,
            "truncated": len(items) > limit,
        }

    def _candidate_snapshot_limit(self) -> int:
        audit_policy = self._runtime_frontier_strategy.audit_policy
        limit = _int_or_default(audit_policy.get("candidate_snapshot_limit"), 25)
        max_limit = _int_or_default(audit_policy.get("candidate_snapshot_max_limit"), 100)
        return max(1, min(limit, max_limit))

    def _frontier_logged_feedback_metadata(
        self,
        projected: list[RuntimeFrontierItem],
        *,
        selected: RuntimeFrontierItem | None,
        candidate_snapshot_limit: int,
    ) -> dict[str, object] | None:
        if selected is None:
            return None

        selected_url_id = _int_or_default(getattr(selected.url, "id", None), 0)
        if selected_url_id <= 0:
            return None

        action_items = [item for item in projected if self._is_executable_projection(item)]
        selected_in_actions = any(
            _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id for item in action_items
        )
        if not selected_in_actions:
            projected_selected = next(
                (
                    item
                    for item in projected
                    if _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id
                ),
                selected,
            )
            action_items = [projected_selected, *action_items]

        selected_action_rank = next(
            (
                index
                for index, item in enumerate(action_items, start=1)
                if _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id
            ),
            1,
        )
        strategy = self._decision_strategy_descriptor(selected)
        action_probability = 1.0
        return {
            "profile": "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
            "source": "frontier_runtime_deterministic_policy",
            "behavior_policy_id": strategy.version,
            "behavior_policy_name": strategy.name,
            "behavior_policy_kind": "deterministic_best_first",
            "action_probability": action_probability,
            "selection_probability": action_probability,
            "propensity_model": "deterministic_selected_action_probability",
            "selected_url_id": selected_url_id,
            "selected_frontier_id": _int_or_default(getattr(selected, "frontier_id", None), selected_url_id),
            "action_key": "url_id",
            "selected_action_rank": selected_action_rank,
            "candidate_action_count": len(action_items),
            "candidate_set_hash_prefix": self._frontier_candidate_action_set_hash_prefix(action_items),
            "candidate_action_set_truncated": len(action_items) > candidate_snapshot_limit,
            "rank_source": "projected_runtime_order",
            "raw_url_persisted": False,
            "raw_branch_scope_key_persisted": False,
            "limitations": [
                "deterministic_policy_propensity",
                "not_exploration_probability",
                "not_counterfactual_policy_evaluation",
                "not_candidate_action_export",
                "host_budget_constraints_applied_before_selection",
                "raw_urls_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def _frontier_candidate_action_set_hash_prefix(self, action_items: list[RuntimeFrontierItem]) -> str:
        compact_actions = [
            {
                "rank": index,
                "url_id": _int_or_default(getattr(item.url, "id", None), 0),
                "frontier_id": _int_or_default(getattr(item, "frontier_id", None), 0),
                "status": str(getattr(item, "status", "") or "unknown"),
            }
            for index, item in enumerate(action_items, start=1)
        ]
        return _canonical_json_digest(
            {
                "profile": "frontier-candidate-action-set-digest-v1",
                "actions": compact_actions,
            }
        )[:16]

    def _frontier_decision_audit_payload(
        self,
        *,
        decision_kind: str,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
        result: dict[str, object],
    ) -> dict[str, object]:
        result_payload = dict(result)
        if selected is not None:
            result_payload.setdefault("scorer_version", selected.scorer_version)
        candidate_snapshot_limit = self._candidate_snapshot_limit()
        decision_json = {
            "selected": self._serialize_decision_item(selected) if selected is not None else None,
            "candidate_snapshot": self._candidate_snapshot(
                projected,
                limit=candidate_snapshot_limit,
            ),
            "next_eligible_at": self._earliest_next_eligible_at(projected),
            "frontier_queue_summary": self._frontier_queue_summary(projected),
            "strategy": self._runtime_frontier_strategy_audit_json(),
        }
        logged_feedback = self._frontier_logged_feedback_metadata(
            projected,
            selected=selected,
            candidate_snapshot_limit=candidate_snapshot_limit,
        )
        if logged_feedback is not None:
            decision_json["logged_bandit_feedback"] = logged_feedback
            decision_json["action_probability"] = logged_feedback["action_probability"]
            decision_json["selection_probability"] = logged_feedback["selection_probability"]
            decision_json["behavior_policy_id"] = logged_feedback["behavior_policy_id"]
            decision_json["behavior_policy_kind"] = logged_feedback["behavior_policy_kind"]
        return {
            "profile": "frontier-attempt-embedded-decision-audit-v1",
            "source": "frontier_attempts.result_json",
            "decision_kind": decision_kind,
            "status": status,
            "reason": reason,
            "selected_url_id": selected.url.id if selected is not None else None,
            "selected_url": selected.url.original_url if selected is not None else None,
            "selected_status": selected.status if selected is not None else None,
            "decision_json": decision_json,
            "counts_json": self._frontier_counts(projected),
            "result_json": result_payload,
        }

    def _attach_frontier_decision_audit(
        self,
        result: dict[str, object],
        *,
        decision_kind: str,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
    ) -> None:
        result["frontier_decision_audit"] = self._frontier_decision_audit_payload(
            decision_kind=decision_kind,
            projected=projected,
            selected=selected,
            status=status,
            reason=reason,
            result=result,
        )

    def _record_decision_audit(
        self,
        db: Session,
        *,
        decision_kind: str,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
        result: dict[str, object],
    ) -> None:
        payload = self._frontier_decision_audit_payload(
            decision_kind=decision_kind,
            projected=projected,
            selected=selected,
            status=status,
            reason=reason,
            result=result,
        )
        result["frontier_decision_audit"] = payload
        add = getattr(db, "add", None)
        if callable(add):
            add(
                FrontierDecisionAudit(
                    decision_kind=decision_kind,
                    status=status,
                    reason=reason,
                    selected_url_id=_int_or_default(payload.get("selected_url_id"), 0) or None,
                    selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
                    selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
                    decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
                    counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
                    result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
                )
            )

    def _frontier_attempt_decision_audits(
        self,
        attempts: list[FrontierAttempt],
        *,
        decision_kind: str | None = None,
        limit: int | None = None,
    ) -> list[FrontierDecisionAudit]:
        rows: list[FrontierDecisionAudit] = []
        for attempt in attempts:
            result = attempt.result_json if isinstance(getattr(attempt, "result_json", None), dict) else {}
            payload = result.get("frontier_decision_audit")
            if not isinstance(payload, dict):
                continue
            payload_decision_kind = str(payload.get("decision_kind") or "")
            if decision_kind is not None and payload_decision_kind != decision_kind:
                continue
            rows.append(
                FrontierDecisionAudit(
                    id=getattr(attempt, "id", None),
                    decision_kind=payload_decision_kind or None,
                    status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
                    reason=str(payload.get("reason") or getattr(attempt, "decision_reason", "") or "") or None,
                    selected_url_id=self._safe_int_id(payload.get("selected_url_id"))
                    or self._safe_int_id(getattr(attempt, "url_id", None)),
                    selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
                    selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
                    decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
                    counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
                    result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
                    created_at=getattr(attempt, "started_at", None) or getattr(attempt, "created_at", None),
                )
            )
            if limit is not None and len(rows) >= limit:
                break
        return rows

    def _ensure_active_crawl_job(
        self,
        db: Session,
        *,
        crawl_job_id: int | None,
        now: datetime,
    ) -> CrawlJob:
        job: object | None = None
        try:
            query = db.query(CrawlJob)
            if crawl_job_id is not None:
                job = query.filter(CrawlJob.id == crawl_job_id).one_or_none()
            else:
                job = (
                    query.filter(CrawlJob.name == "default-frontier", CrawlJob.status == "active")
                    .order_by(CrawlJob.id.asc())
                    .one_or_none()
                )
        except Exception:
            job = None
        if isinstance(job, CrawlJob):
            if crawl_job_id is not None and job.status != "active":
                raise ValueError(f"crawl job {crawl_job_id} is not active")
            return job
        job = CrawlJob(
            name="default-frontier" if crawl_job_id is None else f"frontier-job-{crawl_job_id}",
            status="active",
            frontier_strategy=self._runtime_frontier_strategy.name,
            policy_snapshot_json=self._runtime_frontier_strategy.to_policy_snapshot(),
            started_at=now,
        )
        db.add(job)
        self._flush_if_possible(db)
        return job

    def _get_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = db.query(CrawlJob).filter(CrawlJob.id == crawl_job_id).one_or_none()
        return job if isinstance(job, CrawlJob) else None

    def _decision_strategy_descriptor(self, selected: RuntimeFrontierItem | None) -> FrontierStrategyDescriptor:
        _ = selected
        return self._runtime_frontier_strategy

    def _runtime_frontier_strategy_audit_json(self) -> dict[str, object]:
        payload = self._runtime_frontier_strategy.to_audit_json()
        if self._runtime_frontier_strategy_resolution is not None:
            payload["runtime_resolution"] = dict(self._runtime_frontier_strategy_resolution)
        return payload

    def _active_frontier_strategy(self, db: Session) -> FrontierStrategyDescriptor:
        self._runtime_frontier_strategy_resolution = None
        self._active_frontier_strategy_source = "default"
        query_side_effect = getattr(getattr(db, "query", None), "side_effect", None)
        if query_side_effect is not None and not callable(query_side_effect):
            return DEFAULT_FRONTIER_STRATEGY
        try:
            row = (
                db.query(FrontierStrategyVersion)
                .filter(
                    FrontierStrategyVersion.name == DEFAULT_FRONTIER_STRATEGY.name,
                    FrontierStrategyVersion.status == "active",
                )
                .order_by(FrontierStrategyVersion.activated_at.desc(), FrontierStrategyVersion.id.desc())
                .first()
            )
        except Exception:
            return DEFAULT_FRONTIER_STRATEGY
        if not isinstance(row, FrontierStrategyVersion):
            return DEFAULT_FRONTIER_STRATEGY
        try:
            validate_frontier_strategy_descriptor_json(row.descriptor_json)
        except ValueError as exc:
            self._active_frontier_strategy_source = "fallback_default"
            self._runtime_frontier_strategy_resolution = {
                "status": "fallback_to_default",
                "reason": "invalid_active_descriptor",
                "configured_strategy_version_id": row.id,
                "configured_strategy_version": row.version,
                "fallback_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
                "validation_error": str(exc),
            }
            return DEFAULT_FRONTIER_STRATEGY
        self._active_frontier_strategy_source = "database"
        return frontier_strategy_descriptor_from_json(
            name=row.name,
            version=row.version,
            descriptor_json=row.descriptor_json,
        )

    def _refresh_runtime_frontier_strategy(self, db: Session) -> None:
        descriptor = self._active_frontier_strategy(db)
        if self._active_frontier_strategy_source == "database":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "database"
        elif self._active_frontier_strategy_source == "fallback_default":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "fallback_default"
        elif self._runtime_frontier_strategy_source == "database":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "default"
        elif self._runtime_frontier_strategy.version == DEFAULT_FRONTIER_STRATEGY.version:
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "default"

    def _record_frontier_attempt(
        self,
        db: Session,
        *,
        crawl_job: CrawlJob,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        lease: FrontierLease,
        host_budget_state: HostBudgetState,
        now: datetime,
    ) -> FrontierAttempt:
        attempt = FrontierAttempt(
            crawl_job_id=crawl_job.id,
            url_id=item.url.id,
            topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
            frontier_lease_id=lease.id,
            status="selected",
            selected_priority=item.hints.priority_hint,
            selected_topic_score=item.topic_hit_score,
            selected_uncertainty_score=item.topic_uncertainty_score,
            selected_frontier_status=item.status,
            decision_reason=",".join(item.hints.reason_tags) if item.hints.reason_tags else None,
            host_budget_snapshot_json=self._host_budget_snapshot(item, host_budget_state=host_budget_state),
            started_at=now,
        )
        db.add(attempt)
        return attempt

    def _finish_frontier_attempt(
        self,
        attempt: FrontierAttempt,
        *,
        status: str,
        result: dict[str, object],
        error_kind: str | None = None,
        error_message: str | None = None,
        db: Session | None = None,
        lease: FrontierLease | None = None,
    ) -> None:
        self._attach_frontier_claim_update(result, attempt_status=status)
        self._attach_frontier_result_commit(result, attempt=attempt, attempt_status=status)
        self._record_frontier_result_commit_ledger(
            db,
            result=result,
            attempt=attempt,
            lease=lease,
            attempt_status=status,
        )
        if status == "captured" and db is not None:
            capture_kind = result.get("capture_kind")
            capture_id = result.get("capture_id")
            if isinstance(capture_kind, str) and capture_id is not None:
                try:
                    parsed_capture_id = int(capture_id)
                except (TypeError, ValueError):
                    parsed_capture_id = 0
                if parsed_capture_id > 0:
                    self._best_effort_capture_index_upserts(
                        db,
                        result=result,
                        capture_kind=capture_kind,
                        capture_id=parsed_capture_id,
                    )
        if db is not None:
            self._add_frontier_decision_audit_compat(db, result=result)
        attempt.status = status
        attempt.result_json = result
        attempt.error_kind = error_kind
        attempt.error_message = error_message
        attempt.finished_at = datetime.now(UTC)

    def _add_frontier_decision_audit_compat(self, db: Session, *, result: dict[str, object]) -> None:
        payload = result.get("frontier_decision_audit")
        if not isinstance(payload, dict):
            return
        add = getattr(db, "add", None)
        if not callable(add):
            return
        try:
            add(
                FrontierDecisionAudit(
                    decision_kind=payload.get("decision_kind") if isinstance(payload.get("decision_kind"), str) else None,
                    status=payload.get("status") if isinstance(payload.get("status"), str) else None,
                    reason=payload.get("reason") if isinstance(payload.get("reason"), str) else None,
                    selected_url_id=_int_or_default(payload.get("selected_url_id"), 0) or None,
                    selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
                    selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
                    decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
                    counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
                    result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
                )
            )
        except Exception:
            return

    def _best_effort_capture_index_upserts(
        self,
        db: Session,
        *,
        result: dict[str, object],
        capture_kind: str,
        capture_id: int,
    ) -> None:
        evidence: dict[str, object] = {
            "profile": "frontier-capture-indexing-best-effort-v1",
            "capture_kind": capture_kind,
            "capture_id": capture_id,
            "replay_urlkey_index_status": "not_attempted",
            "payload_digest_index_status": "not_attempted",
            "limitations": [
                "best_effort_indexing",
                "does_not_block_frontier_terminal_commit",
            ],
        }
        try:
            upsert_replay_urlkey_capture_index(db, capture_kind=capture_kind, capture_id=capture_id)
        except Exception as exc:  # pragma: no cover - exercised through mock frontier sessions
            evidence["replay_urlkey_index_status"] = "failed"
            evidence["replay_urlkey_index_error_kind"] = type(exc).__name__
        else:
            evidence["replay_urlkey_index_status"] = "attempted"
        try:
            upsert_capture_payload_digest_index(db, capture_kind=capture_kind, capture_id=capture_id)
        except Exception as exc:  # pragma: no cover - exercised through mock frontier sessions
            evidence["payload_digest_index_status"] = "failed"
            evidence["payload_digest_index_error_kind"] = type(exc).__name__
        else:
            evidence["payload_digest_index_status"] = "attempted"
        result["frontier_capture_indexing"] = evidence

    def _attach_frontier_claim_update(self, result: dict[str, object], *, attempt_status: str) -> dict[str, object]:
        result["frontier_claim_update"] = FrontierClaimUpdate.for_attempt_status(attempt_status).as_json()
        return result

    def _attach_frontier_result_commit(
        self,
        result: dict[str, object],
        *,
        attempt: FrontierAttempt,
        attempt_status: str,
    ) -> dict[str, object]:
        lease_id = attempt.frontier_lease_id
        attempt_id = attempt.id
        url_id = attempt.url_id
        result["frontier_result_commit"] = {
            "profile": "temporal-inspired-frontier-result-commit-v1",
            "commit_key": (
                f"frontier-lease:{lease_id if lease_id is not None else 'unknown'}:"
                f"attempt:{attempt_id if attempt_id is not None else 'unknown'}:"
                f"url:{url_id if url_id is not None else 'unknown'}"
            ),
            "idempotency_scope": "frontier_lease_attempt_url",
            "url_id": url_id,
            "frontier_lease_id": lease_id,
            "frontier_attempt_id": attempt_id,
            "attempt_status": attempt_status,
            "requires_matching_lease_token": True,
            "at_least_once_risk": True,
            "limitations": [
                "evidence_only",
                "not_frontier_result_commit_ledger_write",
                "not_exactly_once_commit",
            ],
        }
        return result

    def _record_frontier_result_commit_ledger(
        self,
        db: Session | None,
        *,
        result: dict[str, object],
        attempt: FrontierAttempt,
        lease: FrontierLease | None,
        attempt_status: str,
    ) -> FrontierResultCommit | None:
        evidence = result.get("frontier_result_commit")
        if not isinstance(evidence, dict):
            return None
        if not self._should_write_frontier_result_commit_ledger(db):
            return None
        lease_id = attempt.frontier_lease_id
        attempt_id = attempt.id
        url_id = attempt.url_id
        if lease_id is None or attempt_id is None or url_id is None:
            return None
        commit_key = str(evidence.get("commit_key") or "")
        if not commit_key or "unknown" in commit_key:
            return None
        assert db is not None
        if self._should_use_postgresql_result_commit_upsert(db):
            return self._record_frontier_result_commit_ledger_postgresql(
                db,
                result=result,
                evidence=evidence,
                commit_key=commit_key,
                lease_id=lease_id,
                attempt_id=attempt_id,
                url_id=url_id,
                attempt_status=attempt_status,
                lease=lease,
            )
        existing = (
            db.query(FrontierResultCommit)
            .filter(FrontierResultCommit.commit_key == commit_key)
            .one_or_none()
        )
        if isinstance(existing, FrontierResultCommit):
            evidence["ledger_table"] = "frontier_result_commits"
            evidence["ledger_status"] = "already_recorded"
            evidence["frontier_result_commit_id"] = existing.id
            self._mark_frontier_result_commit_ledger_limitations(evidence)
            return existing
        commit = FrontierResultCommit(
            commit_key=commit_key,
            frontier_lease_id=lease_id,
            frontier_attempt_id=attempt_id,
            url_id=url_id,
            attempt_status=attempt_status,
            commit_status="committed",
            lease_token_hash_prefix=self._frontier_lease_token_hash_prefix(lease),
            committed_at=datetime.now(UTC),
            commit_json=self._frontier_result_commit_ledger_json(result, evidence),
        )
        db.add(commit)
        evidence["ledger_table"] = "frontier_result_commits"
        evidence["ledger_status"] = "inserted"
        self._mark_frontier_result_commit_ledger_limitations(evidence)
        commit.commit_json = self._frontier_result_commit_ledger_json(result, evidence)
        return commit

    def _record_frontier_result_commit_ledger_postgresql(
        self,
        db: Session,
        *,
        result: dict[str, object],
        evidence: dict[str, object],
        commit_key: str,
        lease_id: int,
        attempt_id: int,
        url_id: int,
        attempt_status: str,
        lease: FrontierLease | None,
    ) -> FrontierResultCommit | None:
        insert_evidence = dict(evidence)
        insert_evidence["ledger_table"] = "frontier_result_commits"
        insert_evidence["ledger_status"] = "inserted"
        self._mark_frontier_result_commit_ledger_limitations(insert_evidence, atomic_upsert=True)
        statement = (
            pg_insert(FrontierResultCommit)
            .values(
                commit_key=commit_key,
                frontier_lease_id=lease_id,
                frontier_attempt_id=attempt_id,
                url_id=url_id,
                attempt_status=attempt_status,
                commit_status="committed",
                lease_token_hash_prefix=self._frontier_lease_token_hash_prefix(lease),
                committed_at=datetime.now(UTC),
                commit_json=self._frontier_result_commit_ledger_json(result, insert_evidence),
            )
            .on_conflict_do_nothing(constraint="uq_frontier_result_commits_commit_key")
            .returning(FrontierResultCommit.id)
        )
        inserted_id = db.execute(statement).scalar_one_or_none()
        evidence["ledger_table"] = "frontier_result_commits"
        self._mark_frontier_result_commit_ledger_limitations(evidence, atomic_upsert=True)
        if inserted_id is not None:
            evidence["ledger_status"] = "inserted"
            evidence["frontier_result_commit_id"] = int(inserted_id)
            return None

        existing = (
            db.query(FrontierResultCommit)
            .filter(FrontierResultCommit.commit_key == commit_key)
            .one_or_none()
        )
        if isinstance(existing, FrontierResultCommit):
            evidence["ledger_status"] = "already_recorded"
            evidence["frontier_result_commit_id"] = existing.id
            return existing
        evidence["ledger_status"] = "conflict_without_visible_row"
        return None

    def _should_write_frontier_result_commit_ledger(self, db: Session | None) -> bool:
        if db is None:
            return False
        if isinstance(db, Session):
            return True
        return bool(getattr(db, "supports_frontier_result_commit_ledger", False) is True)

    def _should_use_postgresql_result_commit_upsert(self, db: Session) -> bool:
        get_bind = getattr(db, "get_bind", None)
        if not callable(get_bind):
            return False
        bind = get_bind()
        dialect = getattr(bind, "dialect", None)
        return getattr(dialect, "name", None) == "postgresql"

    def _mark_frontier_result_commit_ledger_limitations(
        self,
        evidence: dict[str, object],
        *,
        atomic_upsert: bool = False,
    ) -> None:
        raw_limitations = evidence.get("limitations")
        limitations = [str(item) for item in raw_limitations] if isinstance(raw_limitations, list) else []
        limitations = [
            item
            for item in limitations
            if item not in {"evidence_only", "not_frontier_result_commit_ledger_write"}
        ]
        if atomic_upsert:
            limitations = [item for item in limitations if item != "not_atomic_database_upsert"]
        elif "not_atomic_database_upsert" not in limitations:
            limitations.append("not_atomic_database_upsert")
        if "not_exactly_once_commit" not in limitations:
            limitations.append("not_exactly_once_commit")
        evidence["limitations"] = limitations

    def _frontier_lease_token_hash_prefix(self, lease: FrontierLease | None) -> str | None:
        if lease is None:
            return None
        lease_token = getattr(lease, "lease_token", None)
        if lease_token is None:
            return None
        return hashlib.sha256(str(lease_token).encode("utf-8")).hexdigest()[:16]

    def _frontier_result_commit_ledger_json(
        self,
        result: dict[str, object],
        evidence: dict[str, object],
    ) -> dict[str, object]:
        return {
            "profile": "frontier-result-commit-ledger-entry-v1",
            "frontier_result_commit": dict(evidence),
            "result_status": result.get("status"),
            "capture_id": result.get("capture_id"),
            "capture_kind": result.get("capture_kind"),
            "script_id": result.get("script_id"),
            "script_path": result.get("script_path"),
            "ready_queue_id": result.get("ready_queue_id"),
            "default_run_next_source": result.get("default_run_next_source"),
        }

    def _attach_frontier_reclaim_evidence(self, result: dict[str, object], *, limit: int) -> dict[str, object]:
        result["frontier_reclaim_evidence"] = {
            "profile": "sqs-bullmq-inspired-stalled-claim-reclaim-v1",
            "source": "manual_expire_stale_leases",
            "visibility_timeout_seconds": int(_FRONTIER_LEASE_TTL.total_seconds()),
            "reclaim_limit": limit,
            "reclaim_action": "expire_claim_and_selected_attempt",
            "requeues_url_immediately": False,
            "at_least_once_risk": True,
            "limitations": [
                "not_background_reclaim_scheduler",
                "not_dead_letter_queue",
                "not_lock_renewal_protocol",
            ],
        }
        return result

    def _with_run_policy_evidence(
        self,
        payload: dict[str, object],
        item: RuntimeFrontierItem,
    ) -> dict[str, object]:
        split = urlsplit(item.url.original_url)
        enriched = dict(payload)
        enriched["robots_policy_evidence"] = item.robots_policy_evidence or {
            "status": "not_evaluated",
            "target_url": item.url.original_url,
            "robots_url": f"{split.scheme}://{split.netloc}/robots.txt",
            "policy": dict(self._runtime_frontier_strategy.robots_policy),
            "missing": ["robots_body_not_available"],
        }
        enriched["rendering_policy_evidence"] = {
            "status": "selected_for_browser" if item.hints.should_render_hint else "not_selected_for_browser",
            "target_url": item.url.original_url,
            "should_render": item.hints.should_render_hint,
            "reason_tags": list(item.hints.reason_tags),
            "policy": dict(self._runtime_frontier_strategy.rendering_policy),
        }
        return enriched

    def _with_default_run_next_source(self, payload: dict[str, object], source: str) -> dict[str, object]:
        enriched = dict(payload)
        enriched["default_run_next_source"] = source
        limitations = enriched.get("limitations")
        if isinstance(limitations, list):
            enriched["limitations"] = [
                item
                for item in limitations
                if item != "not_default_run_next_path"
            ]
        return enriched

    def _ensure_host_budget_state(self, db: Session, apex_domain: ApexDomain) -> HostBudgetState:
        state: object | None = None
        try:
            state = (
                db.query(HostBudgetState)
                .filter(HostBudgetState.apex_domain_id == apex_domain.id)
                .one_or_none()
            )
        except Exception:
            state = None
        if isinstance(state, HostBudgetState):
            return state
        state = HostBudgetState(
            apex_domain_id=apex_domain.id,
            host_key=apex_domain.apex_hostname,
            status=str(getattr(apex_domain, "status", "active") or "active"),
            cooldown_until=apex_domain.cooldown_until,
            recent_success_count=getattr(apex_domain, "success_count", 0) or 0,
            recent_failure_count=getattr(apex_domain, "failure_count", 0) or 0,
            crawl_count=getattr(apex_domain, "crawl_count", 0) or 0,
            in_flight_count=0,
            allowed_concurrency=1,
        )
        db.add(state)
        self._flush_if_possible(db)
        return state

    def _mark_host_budget_success(
        self,
        state: HostBudgetState,
        apex_domain: ApexDomain,
        *,
        now: datetime,
        execution_latency_ms: int | None = None,
    ) -> None:
        state.status = str(getattr(apex_domain, "status", "active") or "active")
        state.cooldown_until = apex_domain.cooldown_until
        state.crawl_count = (state.crawl_count or 0) + 1
        state.recent_success_count = (state.recent_success_count or 0) + 1
        if execution_latency_ms is not None:
            state.rolling_latency_ms = self._updated_rolling_latency(
                state.rolling_latency_ms,
                execution_latency_ms,
            )
            if execution_latency_ms >= self._pacing_policy_value("slow_success_cooldown_latency_ms"):
                state.cooldown_until = max(
                    candidate
                    for candidate in (
                        state.cooldown_until,
                        now + timedelta(seconds=self._pacing_policy_value("slow_success_cooldown_seconds")),
                    )
                    if candidate is not None
                )
                state.last_policy_update_source = "frontier_success_latency_cooldown"
            else:
                state.last_policy_update_source = "frontier_success"
            self._apply_adaptive_throttling(state, execution_latency_ms)
        state.last_success_at = now
        if execution_latency_ms is None:
            state.last_policy_update_source = "frontier_success"

    def _mark_host_budget_failure(
        self,
        state: HostBudgetState,
        apex_domain: ApexDomain,
        *,
        now: datetime,
    ) -> None:
        state.status = str(getattr(apex_domain, "status", "active") or "active")
        state.cooldown_until = apex_domain.cooldown_until
        state.crawl_count = (state.crawl_count or 0) + 1
        state.recent_failure_count = (state.recent_failure_count or 0) + 1
        state.last_failure_at = now
        state.last_policy_update_source = "frontier_failure"

    def _host_budget_has_capacity(self, state: HostBudgetState) -> bool:
        allowed = self._effective_host_budget_concurrency(state)
        return (state.in_flight_count or 0) < allowed

    def _effective_host_budget_concurrency(self, state: HostBudgetState) -> int:
        allowed = max(1, state.allowed_concurrency or 1)
        rolling_yield = getattr(state, "rolling_yield_score", None)
        if rolling_yield is not None and rolling_yield <= self._pacing_policy_value("low_yield_single_concurrency_threshold"):
            return 1
        rolling_latency = getattr(state, "rolling_latency_ms", None)
        if rolling_latency is not None and rolling_latency >= self._pacing_policy_value("high_latency_single_concurrency_ms"):
            return 1
        return allowed

    def _pacing_policy_value(self, key: str) -> int:
        value = self._runtime_frontier_strategy.pacing_policy.get(key)
        if value is None:
            return 0
        return int(value)

    def _execution_latency_ms(self, started_at: float) -> int:
        return max(0, round((self._monotonic() - started_at) * 1000))

    def _updated_rolling_latency(self, current_latency_ms: int | None, execution_latency_ms: int) -> int:
        if current_latency_ms is None:
            return execution_latency_ms
        return round((current_latency_ms * 0.7) + (execution_latency_ms * 0.3))

    def _apply_adaptive_throttling(
        self,
        state: HostBudgetState,
        execution_latency_ms: int,
    ) -> None:
        if not self._pacing_policy_value("autothrottle_enabled"):
            return
        target_latency = self._pacing_policy_value("autothrottle_target_latency_ms")
        max_concurrency = self._pacing_policy_value("autothrottle_max_concurrency")
        min_delay_ms = self._pacing_policy_value("autothrottle_min_delay_ms")
        max_delay_ms = self._pacing_policy_value("autothrottle_max_delay_ms")
        rolling = state.rolling_latency_ms or execution_latency_ms
        current_concurrency = max(1, state.allowed_concurrency or 1)
        if rolling <= target_latency:
            new_concurrency = min(current_concurrency + 1, max_concurrency)
        else:
            new_concurrency = max(1, current_concurrency - 1)
        state.allowed_concurrency = new_concurrency
        latency_ratio = rolling / max(1, target_latency)
        raw_delay = int(min_delay_ms * latency_ratio)
        state.adaptive_delay_ms = max(min_delay_ms, min(raw_delay, max_delay_ms))
        state.target_latency_ms = target_latency
        if state.last_policy_update_source == "frontier_success":
            state.last_policy_update_source = "frontier_success_adaptive_throttle"

    def _extract_content_signature(self, result: dict | None) -> str | None:
        if not isinstance(result, dict):
            return None
        content_hash = result.get("content_hash")
        if isinstance(content_hash, str) and content_hash:
            return content_hash
        structured_fields = result.get("structured_fields")
        if isinstance(structured_fields, dict):
            canonical = json.dumps(structured_fields, sort_keys=True, ensure_ascii=False)
            return hashlib.sha256(canonical.encode()).hexdigest()
        return None

    def _capture_result_evidence(self, result: dict | None) -> dict[str, object]:
        if not isinstance(result, dict):
            return {}
        evidence: dict[str, object] = {}
        discovered_count = self._capture_result_discovered_count(result)
        summary: dict[str, object] = {}
        status = result.get("status")
        if isinstance(status, str) and status:
            summary["capture_result_status"] = status
        if discovered_count is not None:
            evidence["discovered_count"] = discovered_count
            summary["discovered_count"] = discovered_count
        discovered_preview = result.get("discovered_preview")
        if isinstance(discovered_preview, list):
            summary["discovered_preview_count"] = len(discovered_preview)
        structured_fields = result.get("structured_fields")
        if isinstance(structured_fields, dict):
            summary["structured_field_count"] = len(structured_fields)
        saved_record_count = result.get("saved_record_count")
        if isinstance(saved_record_count, int):
            summary["saved_record_count"] = saved_record_count
        saved_tables = result.get("saved_tables")
        if isinstance(saved_tables, list):
            summary["saved_tables"] = [str(table) for table in saved_tables if table]
        record_identity_evidence = self._saved_record_identity_evidence(result)
        if record_identity_evidence is not None:
            summary["record_identity_evidence"] = record_identity_evidence
        if summary:
            evidence["saved_information_summary"] = summary
        fanout_summary = self._discovery_fanout_summary(
            discovered_count=discovered_count,
            result=result,
        )
        if fanout_summary is not None:
            evidence["discovery_fanout_summary"] = fanout_summary
        return evidence

    def _saved_record_identity_evidence(self, result: dict[str, object]) -> dict[str, object] | None:
        records, source = self._saved_record_identity_records(result)
        if not records:
            return None
        record_identity = result.get("record_identity")
        identity_payload = record_identity if isinstance(record_identity, dict) else {}
        key_fields = _string_list(identity_payload.get("key_fields"))
        incremental_cursor_field = _non_empty_string(identity_payload.get("incremental_cursor_field"))
        record_type = _non_empty_string(identity_payload.get("record_type")) or _non_empty_string(result.get("record_type"))
        identity_digests = sorted(
            {
                _canonical_json_digest(
                    self._saved_record_identity_payload(
                        record,
                        key_fields=key_fields,
                        record_type=record_type,
                    )
                )
                for record in records
            }
        )
        if not identity_digests:
            return None
        evidence: dict[str, object] = {
            "profile": _SAVED_RECORD_IDENTITY_EVIDENCE_PROFILE,
            "source": source,
            "record_count": len(records),
            "key_fields": key_fields,
            "field_names": sorted({str(key) for record in records for key in record if str(key)}),
            "identity_digest_count": len(identity_digests),
            "identity_digest_preview_limit": _SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
            "identity_digests": identity_digests[:_SAVED_RECORD_IDENTITY_DIGEST_LIMIT],
            "identity_digests_truncated": len(identity_digests) > _SAVED_RECORD_IDENTITY_DIGEST_LIMIT,
            "limitations": [
                "compact_identity_evidence_only",
                "raw_record_not_persisted",
                "not_entity_store",
                "not_deduplication_decision",
            ],
        }
        if record_type is not None:
            evidence["record_type"] = record_type
        if incremental_cursor_field is not None:
            evidence["incremental_cursor_field"] = incremental_cursor_field
            cursor_digests = sorted(
                {
                    _canonical_json_digest(record[incremental_cursor_field])
                    for record in records
                    if incremental_cursor_field in record
                }
            )
            if len(cursor_digests) == 1:
                evidence["cursor_value_digest"] = cursor_digests[0]
            elif len(cursor_digests) > 1:
                evidence["cursor_value_digest_count"] = len(cursor_digests)
                evidence["cursor_value_digests"] = cursor_digests[:_SAVED_RECORD_IDENTITY_DIGEST_LIMIT]
                evidence["cursor_value_digests_truncated"] = len(cursor_digests) > _SAVED_RECORD_IDENTITY_DIGEST_LIMIT
        return evidence

    def _saved_record_identity_records(
        self,
        result: dict[str, object],
    ) -> tuple[list[dict[str, object]], str]:
        saved_records = result.get("saved_records")
        if isinstance(saved_records, list):
            records = [record for record in saved_records if isinstance(record, dict)]
            if records:
                return records, "script_result.saved_records"
        records = result.get("records")
        if isinstance(records, list):
            normalized = [record for record in records if isinstance(record, dict)]
            if normalized:
                return normalized, "script_result.records"
        structured_fields = result.get("structured_fields")
        if isinstance(structured_fields, dict) and structured_fields:
            return [structured_fields], "script_result.structured_fields"
        fields = result.get("fields")
        if isinstance(fields, dict) and fields:
            return [fields], "script_result.fields"
        return [], "script_result"

    def _saved_record_identity_payload(
        self,
        record: dict[str, object],
        *,
        key_fields: list[str],
        record_type: str | None,
    ) -> dict[str, object]:
        present_key_values = {field: record[field] for field in key_fields if field in record}
        if key_fields and len(present_key_values) == len(key_fields):
            payload: dict[str, object] = {"key_fields": present_key_values}
        else:
            payload = {"record": record}
        if record_type is not None:
            payload["record_type"] = record_type
        return payload

    def _capture_result_discovered_count(self, result: dict[str, object]) -> int | None:
        discovered_count = result.get("discovered_count")
        if isinstance(discovered_count, int):
            return discovered_count
        for key in ("discovered_preview", "discovered_urls", "route_discovered_urls"):
            value = result.get(key)
            if isinstance(value, list):
                return len(value)
        return None

    def _discovery_fanout_summary(
        self,
        *,
        discovered_count: int | None,
        result: dict[str, object],
    ) -> dict[str, object] | None:
        if discovered_count is None:
            return None
        preview = result.get("discovered_preview")
        preview_count = len(preview) if isinstance(preview, list) else 0
        return {
            "profile": "irlbot-inspired-discovery-fanout-v1",
            "source": "capture_result_discovery_evidence",
            "discovered_count": discovered_count,
            "preview_count": preview_count,
            "preview_truncated": preview_count < discovered_count,
            "fanout_bucket": self._discovery_fanout_bucket(discovered_count),
            "raw_url_list_persisted": False,
            "limitations": [
                "count_only",
                "not_spam_classifier",
                "not_durable_request_queue",
            ],
        }

    def _discovery_fanout_bucket(self, discovered_count: int) -> str:
        if discovered_count >= 1000:
            return "very_high"
        if discovered_count >= 100:
            return "high"
        if discovered_count >= 10:
            return "medium"
        if discovered_count > 0:
            return "low"
        return "none"

    def _update_attempt_host_budget_snapshot(
        self,
        attempt: FrontierAttempt,
        host_budget_state: HostBudgetState,
    ) -> None:
        snapshot = dict(attempt.host_budget_snapshot_json or {})
        snapshot["rolling_latency_ms"] = host_budget_state.rolling_latency_ms
        snapshot["effective_allowed_concurrency"] = self._effective_host_budget_concurrency(host_budget_state)
        attempt.host_budget_snapshot_json = snapshot

    def _host_budget_policy_allows(self, state: HostBudgetState, *, now: datetime) -> bool:
        status = str(getattr(state, "status", "active") or "active").strip().lower()
        if status != "active":
            return False
        cooldown_until = getattr(state, "cooldown_until", None)
        return cooldown_until is None or cooldown_until <= now

    def _claim_host_budget_capacity(self, state: HostBudgetState) -> None:
        state.in_flight_count = (state.in_flight_count or 0) + 1

    def _sync_host_budget_yield(
        self,
        state: HostBudgetState,
        item: RuntimeFrontierItem,
        *,
        now: datetime,
    ) -> None:
        if item.branch_yield_score is None:
            return
        state.rolling_yield_score = item.branch_yield_score
        if item.branch_yield_score <= self._pacing_policy_value("low_yield_cooldown_threshold"):
            state.cooldown_until = max(
                candidate
                for candidate in (
                    state.cooldown_until,
                    now + timedelta(seconds=self._pacing_policy_value("low_yield_cooldown_seconds")),
                )
                if candidate is not None
            )
            state.last_policy_update_source = "frontier_branch_yield_cooldown"

    def _release_host_budget_capacity(self, state: HostBudgetState) -> None:
        state.in_flight_count = max(0, (state.in_flight_count or 0) - 1)

    def _host_budget_snapshot(
        self,
        item: RuntimeFrontierItem,
        *,
        host_budget_state: HostBudgetState,
    ) -> dict[str, object]:
        cooldown_until = item.apex_domain.cooldown_until
        return {
            "host_budget_state_id": host_budget_state.id,
            "apex_domain_id": item.apex_domain.id,
            "apex_hostname": item.apex_domain.apex_hostname,
            "status": str(getattr(item.apex_domain, "status", "active") or "active"),
            "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
            "eligible_by_domain": item.eligible_by_domain,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at is not None else None,
            "in_flight_count": host_budget_state.in_flight_count,
            "allowed_concurrency": host_budget_state.allowed_concurrency,
            "effective_allowed_concurrency": self._effective_host_budget_concurrency(host_budget_state),
            "rolling_yield_score": host_budget_state.rolling_yield_score,
        }

    def _host_budget_state_snapshot(self, state: HostBudgetState) -> dict[str, object]:
        cooldown_until = state.cooldown_until
        return {
            "host_budget_state_id": state.id,
            "apex_domain_id": state.apex_domain_id,
            "host_key": state.host_key,
            "status": state.status,
            "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
            "crawl_count": state.crawl_count,
            "recent_success_count": state.recent_success_count,
            "recent_failure_count": state.recent_failure_count,
            "in_flight_count": state.in_flight_count,
            "allowed_concurrency": state.allowed_concurrency,
            "last_policy_update_source": state.last_policy_update_source,
        }

    def _record_frontier_learning_event(
        self,
        db: Session,
        *,
        event_type: str,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        attempt: FrontierAttempt,
        crawl_job: CrawlJob,
        host_budget_state: HostBudgetState,
        before_json: dict[str, object],
        after_json: dict[str, object],
        evidence_json: dict[str, object],
        effective_at: datetime,
    ) -> None:
        db.add(
            FrontierLearningEvent(
                event_type=event_type,
                source="auto",
                reviewed=False,
                url_id=item.url.id,
                topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
                frontier_attempt_id=attempt.id,
                crawl_job_id=crawl_job.id,
                host_budget_state_id=host_budget_state.id,
                effective_at=effective_at,
                before_json=before_json,
                after_json=after_json,
                evidence_json=evidence_json,
            )
        )

    def _flush_if_possible(self, db: Session) -> None:
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()

    def _ensure_frontier_lease_marker(self, db: Session, lease: FrontierLease) -> int | None:
        if lease.id is None and _is_sqlalchemy_session(db):
            lease.id = secrets.randbits(63) or 1
        return lease.id

    def _add_frontier_lease_compat(self, db: Session, lease: FrontierLease) -> None:
        self._ensure_frontier_lease_marker(db, lease)
        if _is_sqlalchemy_session(db):
            return
        add = getattr(db, "add", None)
        if not callable(add):
            return
        try:
            add(lease)
        except UnmappedInstanceError:
            return
        except Exception:
            return

    def _claim_frontier_lease(self, item: RuntimeFrontierItem, *, now: datetime) -> FrontierLease:
        return FrontierLease(
            url_id=item.url.id,
            url=item.url.original_url,
            lease_token=uuid4().hex,
            status="claimed",
            expires_at=now + _FRONTIER_LEASE_TTL,
            created_at=now,
        )

    def _finish_frontier_lease(
        self,
        lease: FrontierLease,
        *,
        status: str,
        result: dict[str, object],
    ) -> None:
        lease.status = status
        lease.finished_at = datetime.now(UTC)
        lease.result_json = result

    def renew_frontier_lease(
        self,
        db: Session,
        *,
        lease_id: int,
        lease_token: str,
        now: datetime | None = None,
    ) -> FrontierLease | None:
        now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            ready_row = (
                db.query(FrontierReadyQueue)
                .filter(FrontierReadyQueue.crawl_status == "claimed")
                .all()
            )
            matching_row: FrontierReadyQueue | None = None
            matching_claim: dict[str, object] | None = None
            for row in ready_row:
                row_key_json = getattr(row, "row_key_json", None)
                if not isinstance(row_key_json, dict):
                    continue
                claim = dict(row_key_json.get("claim") or {})
                if claim.get("frontier_lease_id") != lease_id or claim.get("status") != "claimed":
                    continue
                token_hash = claim.get("frontier_lease_token_hash")
                if token_hash != _frontier_lease_token_hash(lease_token):
                    continue
                matching_row = row
                matching_claim = claim
                break
            if matching_row is None or matching_claim is None:
                return None
            expires_at = now + _FRONTIER_LEASE_TTL
            matching_claim.update(
                {
                    "claim_expires_at": expires_at.isoformat(),
                    "renewed_at": now.isoformat(),
                    "frontier_lease_renewal": {
                        "profile": "bullmq-temporal-inspired-lease-renewal-v1",
                        "source": "manual_renew_frontier_lease",
                        "visibility_timeout_seconds": int(_FRONTIER_LEASE_TTL.total_seconds()),
                        "renewed_at": now.isoformat(),
                        "expires_at": expires_at.isoformat(),
                        "requires_matching_lease_token": True,
                        "limitations": [
                            "not_background_heartbeat_loop",
                            "not_worker_liveness_probe",
                            "not_exactly_once_commit",
                        ],
                    },
                }
            )
            row_key_json = dict(matching_row.row_key_json or {})
            row_key_json["claim"] = matching_claim
            matching_row.row_key_json = row_key_json
            db.commit()
            return FrontierLease(
                id=lease_id,
                url_id=matching_row.url_id,
                url=None,
                lease_token=None,
                status="claimed",
                expires_at=expires_at,
                result_json={"status": "renewed", "frontier_lease_renewal": matching_claim["frontier_lease_renewal"]},
                created_at=_parse_optional_datetime(matching_claim.get("claimed_at")),
            )
        lease = (
            db.query(FrontierLease)
            .filter(
                FrontierLease.id == lease_id,
                FrontierLease.lease_token == lease_token,
                FrontierLease.status == "claimed",
            )
            .one_or_none()
        )
        if lease is None:
            return None
        lease.expires_at = now + _FRONTIER_LEASE_TTL
        lease.result_json = {
            "status": "renewed",
            "frontier_lease_renewal": {
                "profile": "bullmq-temporal-inspired-lease-renewal-v1",
                "source": "manual_renew_frontier_lease",
                "visibility_timeout_seconds": int(_FRONTIER_LEASE_TTL.total_seconds()),
                "renewed_at": now.isoformat(),
                "expires_at": lease.expires_at.isoformat(),
                "requires_matching_lease_token": True,
                "limitations": [
                    "not_background_heartbeat_loop",
                    "not_worker_liveness_probe",
                    "not_exactly_once_commit",
                ],
            },
        }
        db.commit()
        return lease

    def acquire_frontier_worker_lease(
        self,
        db: Session,
        *,
        worker_id: str,
        shard_id: int,
        host_partition_id: int | None = None,
        worker_set_hash: str | None = None,
        lease_duration_seconds: int = 30,
        heartbeat_interval_seconds: int = 10,
        now: datetime | None = None,
    ) -> FrontierWorkerLease:
        worker_id = _normalize_worker_id(worker_id)
        if not worker_id:
            raise ValueError("worker_id is required")
        if isinstance(shard_id, bool) or shard_id < 0:
            raise ValueError("shard_id must be >= 0")
        if host_partition_id is not None and (isinstance(host_partition_id, bool) or host_partition_id < 0):
            raise ValueError("host_partition_id must be >= 0")
        if isinstance(lease_duration_seconds, bool) or lease_duration_seconds < 1:
            raise ValueError("lease_duration_seconds must be >= 1")
        if isinstance(heartbeat_interval_seconds, bool) or heartbeat_interval_seconds < 1:
            raise ValueError("heartbeat_interval_seconds must be >= 1")
        if heartbeat_interval_seconds > lease_duration_seconds:
            raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")
        lease_now = now or datetime.now(UTC)
        if lease_now.tzinfo is None:
            lease_now = lease_now.replace(tzinfo=UTC)
        expires_at = lease_now + timedelta(seconds=lease_duration_seconds)
        existing = (
            db.query(FrontierWorkerLease)
            .filter(FrontierWorkerLease.shard_id == shard_id)
            .one_or_none()
        )
        previous_holder = getattr(existing, "worker_id", None)
        if existing is None:
            lease = FrontierWorkerLease(
                worker_id=worker_id,
                shard_id=shard_id,
                host_partition_id=host_partition_id,
                lease_generation=1,
                status="active",
                acquired_at=lease_now,
                renewed_at=lease_now,
                expires_at=expires_at,
                lease_duration_seconds=lease_duration_seconds,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
                transition_count=0,
                worker_set_hash=worker_set_hash,
                lease_json={},
            )
            db.add(lease)
        else:
            existing.worker_id = worker_id
            existing.host_partition_id = host_partition_id
            existing.lease_generation = int(existing.lease_generation or 0) + 1
            existing.status = "active"
            existing.acquired_at = lease_now
            existing.renewed_at = lease_now
            existing.expires_at = expires_at
            existing.lease_duration_seconds = lease_duration_seconds
            existing.heartbeat_interval_seconds = heartbeat_interval_seconds
            existing.transition_count = int(existing.transition_count or 0) + 1
            existing.worker_set_hash = worker_set_hash
            lease = existing
        lease.lease_json = self._frontier_worker_lease_evidence(
            lease,
            status="acquired",
            now=lease_now,
            previous_holder_identity=previous_holder if previous_holder != worker_id else None,
        )
        db.commit()
        return lease

    def renew_frontier_worker_lease(
        self,
        db: Session,
        *,
        shard_id: int,
        worker_id: str,
        lease_generation: int,
        now: datetime | None = None,
    ) -> FrontierWorkerLease | None:
        if isinstance(shard_id, bool) or shard_id < 0:
            raise ValueError("shard_id must be >= 0")
        worker_id = _normalize_worker_id(worker_id)
        if not worker_id:
            raise ValueError("worker_id is required")
        if isinstance(lease_generation, bool) or lease_generation < 1:
            raise ValueError("lease_generation must be >= 1")
        lease_now = now or datetime.now(UTC)
        if lease_now.tzinfo is None:
            lease_now = lease_now.replace(tzinfo=UTC)
        lease = (
            db.query(FrontierWorkerLease)
            .filter(
                FrontierWorkerLease.shard_id == shard_id,
                FrontierWorkerLease.worker_id == worker_id,
                FrontierWorkerLease.lease_generation == lease_generation,
                FrontierWorkerLease.status == "active",
                FrontierWorkerLease.expires_at > lease_now,
            )
            .one_or_none()
        )
        if lease is None:
            return None
        expires_at = lease.expires_at
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at <= lease_now:
                return None
        lease.renewed_at = lease_now
        lease.expires_at = lease_now + timedelta(seconds=int(lease.lease_duration_seconds or 30))
        lease.lease_json = self._frontier_worker_lease_evidence(lease, status="renewed", now=lease_now)
        db.commit()
        return lease

    def frontier_worker_lease_liveness_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if limit > 1000:
            raise ValueError("limit must be <= 1000")
        if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
            raise ValueError("shard_id must be >= 0")
        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)
        query = db.query(FrontierWorkerLease)
        if shard_id is not None:
            query = query.filter(FrontierWorkerLease.shard_id == shard_id)
        rows = query.order_by(FrontierWorkerLease.expires_at.asc(), FrontierWorkerLease.id.asc()).limit(limit + 1).all()
        sampled_rows = rows[:limit]
        status_counts: Counter[str] = Counter()
        liveness_counts: Counter[str] = Counter()
        generation_counts: Counter[str] = Counter()
        active_shard_ids: set[int] = set()
        expired_shard_ids: set[int] = set()
        worker_hash_counts: Counter[str] = Counter()
        lease_profiles: list[dict[str, object]] = []
        for row in sampled_rows:
            status = str(row.status or "unknown")
            status_counts[status] += 1
            expires_at = row.expires_at
            if isinstance(expires_at, datetime) and expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            renewed_at = row.renewed_at
            if isinstance(renewed_at, datetime) and renewed_at.tzinfo is None:
                renewed_at = renewed_at.replace(tzinfo=UTC)
            seconds_until_expiry = int((expires_at - profile_now).total_seconds()) if isinstance(expires_at, datetime) else None
            renewable = status == "active" and isinstance(expires_at, datetime) and expires_at > profile_now
            heartbeat_interval = int(row.heartbeat_interval_seconds or 0)
            if renewable:
                liveness = "active"
                if seconds_until_expiry is not None and heartbeat_interval > 0 and seconds_until_expiry <= heartbeat_interval:
                    liveness = "expiring_soon"
                active_shard_ids.add(int(row.shard_id))
            elif status == "active":
                liveness = "expired_active"
                expired_shard_ids.add(int(row.shard_id))
            else:
                liveness = status or "unknown"
            liveness_counts[liveness] += 1
            generation_counts[str(int(row.lease_generation or 0))] += 1
            worker_hash = hashlib.sha256(str(row.worker_id or "").encode("utf-8")).hexdigest()[:16]
            worker_hash_counts[worker_hash] += 1
            lease_profiles.append(
                {
                    "worker_lease_id": row.id,
                    "worker_id_hash_prefix": worker_hash,
                    "shard_id": row.shard_id,
                    "host_partition_id": row.host_partition_id,
                    "lease_generation": row.lease_generation,
                    "status": status,
                    "liveness": liveness,
                    "renewable": renewable,
                    "renewed_at": renewed_at.isoformat() if isinstance(renewed_at, datetime) else None,
                    "expires_at": expires_at.isoformat() if isinstance(expires_at, datetime) else None,
                    "seconds_until_expiry": seconds_until_expiry,
                    "heartbeat_interval_seconds": row.heartbeat_interval_seconds,
                    "transition_count": row.transition_count,
                    "worker_set_hash_prefix": str(row.worker_set_hash)[:16] if row.worker_set_hash else None,
                }
            )
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
            "source": "frontier_worker_leases",
            "sample_coverage": {
                "lease_limit": limit,
                "sampled_lease_count": len(sampled_rows),
                "lease_sample_truncated": len(rows) > limit,
                "shard_id": shard_id,
                "observed_at": profile_now.isoformat(),
            },
            "status_counts": dict(sorted(status_counts.items())),
            "liveness_counts": dict(sorted(liveness_counts.items())),
            "worker_hash_counts": dict(sorted(worker_hash_counts.items())),
            "generation_counts": dict(sorted(generation_counts.items())),
            "ownership_summary": {
                "active_shard_count": len(active_shard_ids),
                "expired_active_shard_count": len(expired_shard_ids),
                "active_shard_ids": sorted(active_shard_ids)[:25],
                "expired_active_shard_ids": sorted(expired_shard_ids)[:25],
                "shard_sample_truncated": len(active_shard_ids) > 25 or len(expired_shard_ids) > 25,
            },
            "lease_profiles": lease_profiles,
            "execution_policy": {
                "metadata_only": True,
                "bounded_worker_lease_scan": True,
                "lease_mutation": False,
                "worker_process_probe": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "metadata_only_worker_lease_liveness_profile",
                "bounded_worker_lease_scan",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_leader_election",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_alert_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        thresholds = {
            "expiring_soon_warning_threshold": expiring_soon_warning_threshold,
            "expiring_soon_critical_threshold": expiring_soon_critical_threshold,
            "expired_active_warning_threshold": expired_active_warning_threshold,
            "expired_active_critical_threshold": expired_active_critical_threshold,
            "oldest_expired_active_age_warning_seconds": oldest_expired_active_age_warning_seconds,
            "oldest_expired_active_age_critical_seconds": oldest_expired_active_age_critical_seconds,
        }
        for name, value in thresholds.items():
            _validate_alert_threshold(value, name=name)
        for warning_name, critical_name in (
            ("expiring_soon_warning_threshold", "expiring_soon_critical_threshold"),
            ("expired_active_warning_threshold", "expired_active_critical_threshold"),
            (
                "oldest_expired_active_age_warning_seconds",
                "oldest_expired_active_age_critical_seconds",
            ),
        ):
            if thresholds[warning_name] > thresholds[critical_name]:
                raise ValueError(f"{warning_name} must be <= {critical_name}")

        liveness_profile = self.frontier_worker_lease_liveness_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            now=now,
        )
        liveness_counts = liveness_profile["liveness_counts"]
        assert isinstance(liveness_counts, dict)
        lease_profiles = liveness_profile["lease_profiles"]
        assert isinstance(lease_profiles, list)
        oldest_expired_active_age_seconds = 0
        for lease_profile in lease_profiles:
            if not isinstance(lease_profile, dict) or lease_profile.get("liveness") != "expired_active":
                continue
            seconds_until_expiry = lease_profile.get("seconds_until_expiry")
            if isinstance(seconds_until_expiry, int) and seconds_until_expiry < 0:
                oldest_expired_active_age_seconds = max(
                    oldest_expired_active_age_seconds,
                    abs(seconds_until_expiry),
                )

        alert_specs = [
            (
                "expiring_soon_frontier_worker_leases",
                int(liveness_counts.get("expiring_soon") or 0),
                expiring_soon_warning_threshold,
                expiring_soon_critical_threshold,
            ),
            (
                "expired_active_frontier_worker_leases",
                int(liveness_counts.get("expired_active") or 0),
                expired_active_warning_threshold,
                expired_active_critical_threshold,
            ),
            (
                "oldest_expired_active_lease_age_seconds",
                oldest_expired_active_age_seconds,
                oldest_expired_active_age_warning_seconds,
                oldest_expired_active_age_critical_seconds,
            ),
        ]
        alerts: list[dict[str, object]] = []
        severity_order = {"ok": 0, "warning": 1, "critical": 2}
        alert_status = "ok"
        alert_counts = {"ok": 0, "warning": 0, "critical": 0}
        for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
            severity = _severity_for_thresholds(
                observed_value,
                warning_threshold=warning_threshold,
                critical_threshold=critical_threshold,
            )
            alert_counts[severity] += 1
            if severity_order[severity] > severity_order[alert_status]:
                alert_status = severity
            alerts.append(
                {
                    "alert_name": alert_name,
                    "severity": severity,
                    "observed_value": observed_value,
                    "warning_threshold": warning_threshold,
                    "critical_threshold": critical_threshold,
                    "source": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
                }
            )

        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-alert-profile-v1",
            "source": "frontier_worker_leases",
            "as_of": liveness_profile["sample_coverage"]["observed_at"],
            "alert_status": alert_status,
            "alert_counts": alert_counts,
            "alerts": alerts,
            "thresholds": thresholds,
            "sample_coverage": liveness_profile["sample_coverage"],
            "status_counts": liveness_profile["status_counts"],
            "liveness_counts": liveness_counts,
            "ownership_summary": liveness_profile["ownership_summary"],
            "liveness_summary": {
                "expiring_soon_count": int(liveness_counts.get("expiring_soon") or 0),
                "expired_active_count": int(liveness_counts.get("expired_active") or 0),
                "oldest_expired_active_age_seconds": oldest_expired_active_age_seconds,
            },
            "execution_policy": {
                "metadata_only": True,
                "bounded_worker_lease_scan": True,
                "lease_mutation": False,
                "worker_process_probe": False,
                "worker_membership_mutation": False,
                "raw_worker_identity_returned": False,
                "derived_from_liveness_profile": True,
            },
            "limitations": [
                "bounded_frontier_worker_lease_liveness_alert_profile",
                "derived_from_frontier_worker_lease_liveness_profile",
                "metadata_only_worker_lease_liveness_profile",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_leader_election",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_runbook_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        alert_profile = self.frontier_worker_lease_liveness_alert_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
            now=now,
        )
        alerts = alert_profile.get("alerts")
        recommended_actions: list[dict[str, object]] = []
        action_counts = {"warning": 0, "critical": 0, "unknown": 0}
        if isinstance(alerts, list):
            for alert in alerts:
                if not isinstance(alert, dict):
                    continue
                severity = str(alert.get("severity") or "unknown")
                if severity == "ok":
                    continue
                if severity not in action_counts:
                    severity = "unknown"
                action_counts[severity] += 1
                alert_name = str(alert.get("alert_name") or "unknown")
                action = _FRONTIER_WORKER_LEASE_RUNBOOK_ACTIONS.get(
                    alert_name,
                    {
                        "recommended_action": "inspect_frontier_worker_lease_liveness",
                        "operator_steps": [
                            "run_frontier_worker_lease_liveness_profile",
                            "review_low_cardinality_liveness_counts",
                        ],
                        "related_cli": ["frontier-worker-daemon"],
                        "related_api": ["GET /api/frontier/worker-leases/liveness-profile"],
                    },
                )
                recommended_actions.append(
                    {
                        "alert_name": alert_name,
                        "severity": severity,
                        "observed_value": alert.get("observed_value"),
                        "warning_threshold": alert.get("warning_threshold"),
                        "critical_threshold": alert.get("critical_threshold"),
                        "recommended_action": action["recommended_action"],
                        "operator_steps": action["operator_steps"],
                        "related_cli": action["related_cli"],
                        "related_api": action["related_api"],
                        "automation_policy": {
                            "auto_remediation": False,
                            "requires_operator_review": True,
                        },
                    }
                )

        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-runbook-profile-v1",
            "source": "frontier_worker_lease_liveness_alert_profile",
            "as_of": alert_profile.get("as_of"),
            "runbook_status": alert_profile.get("alert_status"),
            "action_counts": action_counts,
            "recommended_action_count": len(recommended_actions),
            "recommended_actions": recommended_actions,
            "alert_summary": {
                "alert_status": alert_profile.get("alert_status"),
                "alert_counts": alert_profile.get("alert_counts"),
                "liveness_summary": alert_profile.get("liveness_summary"),
                "ownership_summary": alert_profile.get("ownership_summary"),
            },
            "sample_coverage": alert_profile.get("sample_coverage"),
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_liveness_alert_profile": True,
                "lease_mutation": False,
                "worker_process_probe": False,
                "worker_membership_mutation": False,
                "auto_remediation": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_runbook_profile",
                "metadata_only_runbook_profile",
                "derived_from_frontier_worker_lease_liveness_alert_profile",
                "operator_guidance_only",
                "not_prometheus_rule_engine",
                "not_notification_delivery",
                "not_auto_remediation",
                "not_on_call_rotation_system",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_leader_election",
                "not_exactly_once_worker_runtime",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_prometheus_metrics(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        runbook_profile = self.frontier_worker_lease_liveness_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
            now=now,
        )
        status = str(runbook_profile.get("runbook_status") or "unknown")
        status_value = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
        action_counts = runbook_profile.get("action_counts")
        if not isinstance(action_counts, dict):
            action_counts = {}
        alert_summary = runbook_profile.get("alert_summary")
        if not isinstance(alert_summary, dict):
            alert_summary = {}
        liveness_summary = alert_summary.get("liveness_summary")
        if not isinstance(liveness_summary, dict):
            liveness_summary = {}

        lines = [
            "# profile: kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1",
            "# limitations: minimal_prometheus_text_snapshot,low_cardinality_metrics_only,not_prometheus_rule_engine,not_worker_process_probe",
            "# HELP webarchiver_frontier_worker_lease_runbook_status Frontier worker lease liveness runbook status (0 ok, 1 warning, 2 critical, -1 unknown).",
            "# TYPE webarchiver_frontier_worker_lease_runbook_status gauge",
            _prometheus_metric_line("webarchiver_frontier_worker_lease_runbook_status", status_value),
            "# HELP webarchiver_frontier_worker_lease_runbook_actions_total Frontier worker lease liveness recommended action count by severity.",
            "# TYPE webarchiver_frontier_worker_lease_runbook_actions_total gauge",
        ]
        for severity in ("warning", "critical", "unknown"):
            lines.append(
                _prometheus_metric_line(
                    "webarchiver_frontier_worker_lease_runbook_actions_total",
                    _safe_int(action_counts.get(severity)),
                    {"severity": severity},
                )
            )
        lines.extend(
            [
                "# HELP webarchiver_frontier_worker_lease_expiring_soon_total Frontier worker leases expiring soon in the bounded sample.",
                "# TYPE webarchiver_frontier_worker_lease_expiring_soon_total gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_worker_lease_expiring_soon_total",
                    _safe_int(liveness_summary.get("expiring_soon_count")),
                ),
                "# HELP webarchiver_frontier_worker_lease_expired_active_total Frontier worker leases active but expired in the bounded sample.",
                "# TYPE webarchiver_frontier_worker_lease_expired_active_total gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_worker_lease_expired_active_total",
                    _safe_int(liveness_summary.get("expired_active_count")),
                ),
                "# HELP webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds Oldest expired active frontier worker lease age in seconds.",
                "# TYPE webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds gauge",
                _prometheus_metric_line(
                    "webarchiver_frontier_worker_lease_oldest_expired_active_age_seconds",
                    _safe_int(liveness_summary.get("oldest_expired_active_age_seconds")),
                ),
                "# HELP webarchiver_frontier_worker_lease_liveness_sample_limit Bounded worker lease sample limit used to derive this snapshot.",
                "# TYPE webarchiver_frontier_worker_lease_liveness_sample_limit gauge",
                _prometheus_metric_line("webarchiver_frontier_worker_lease_liveness_sample_limit", limit),
            ]
        )
        text = "\n".join(lines) + "\n"
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1",
            "source": "frontier_worker_lease_liveness_runbook_profile",
            "as_of": runbook_profile.get("as_of"),
            "content_type": "text/plain; version=0.0.4",
            "text": text,
            "line_count": len(lines),
            "runbook_status": status,
            "action_counts": action_counts,
            "sample_coverage": runbook_profile.get("sample_coverage"),
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_liveness_runbook_profile": True,
                "low_cardinality_metrics_only": True,
                "lease_mutation": False,
                "worker_process_probe": False,
                "metrics_push": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_prometheus_metrics",
                "minimal_prometheus_text_snapshot",
                "low_cardinality_metrics_only",
                "derived_from_frontier_worker_lease_liveness_runbook_profile",
                "not_prometheus_rule_engine",
                "not_opentelemetry_exporter",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_prometheus_alert_rules(self) -> dict[str, object]:
        text = "\n".join(
            [
                "# profile: kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1",
                "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
                "groups:",
                "- name: webarchiver.frontier_worker_lease_liveness",
                "  rules:",
                "  - alert: WebArchiverFrontierWorkerLeaseLivenessCritical",
                "    expr: webarchiver_frontier_worker_lease_runbook_status >= 2",
                "    for: 2m",
                "    labels:",
                "      severity: critical",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier worker lease liveness is critical",
                "      description: Frontier worker leases have critical expired-active or oldest-expired lease pressure.",
                "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
                "  - alert: WebArchiverFrontierWorkerLeaseLivenessWarning",
                "    expr: webarchiver_frontier_worker_lease_runbook_status == 1",
                "    for: 5m",
                "    labels:",
                "      severity: warning",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier worker lease liveness needs review",
                "      description: Frontier worker leases have warning-level expiring-soon or expired-active pressure.",
                "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
                "  - alert: WebArchiverFrontierWorkerLeaseExpiredActiveBacklog",
                "    expr: webarchiver_frontier_worker_lease_expired_active_total > 0",
                "    for: 5m",
                "    labels:",
                "      severity: warning",
                "      service: webarchiver",
                "      subsystem: frontier",
                "    annotations:",
                "      summary: Frontier worker leases include expired active holders",
                "      description: One or more frontier worker leases are still marked active after expiration.",
                "      runbook: GET /api/frontier/worker-leases/liveness-runbook-profile",
            ]
        ) + "\n"
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1",
            "source": "frontier_worker_lease_liveness_prometheus_metrics",
            "content_type": "application/yaml",
            "text": text,
            "rule_count": 3,
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "database_read": False,
                "prometheus_rule_execution": False,
                "notification_delivery": False,
                "lease_mutation": False,
                "worker_process_probe": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_prometheus_alert_rules",
                "prometheus_alert_rule_template",
                "derived_from_frontier_worker_lease_liveness_prometheus_metrics",
                "not_prometheus_rule_engine",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_webhook_payload_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        shard_id: int | None = None,
        min_status: str = "warning",
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if min_status not in {"warning", "critical"}:
            raise ValueError("min_status must be warning or critical")
        runbook_profile = self.frontier_worker_lease_liveness_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
            now=now,
        )
        status = str(runbook_profile.get("runbook_status") or "unknown")
        status_rank = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
        min_status_rank = {"warning": 1, "critical": 2}[min_status]
        delivery_recommended = status_rank >= min_status_rank
        payload = {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1",
            "source": "frontier_worker_lease_liveness_runbook_profile",
            "alert_status": status,
            "min_status": min_status,
            "delivery_recommended": delivery_recommended,
            "recommended_action_count": runbook_profile.get("recommended_action_count"),
            "action_counts": runbook_profile.get("action_counts"),
            "recommended_actions": runbook_profile.get("recommended_actions"),
            "alert_summary": runbook_profile.get("alert_summary"),
            "sample_coverage": runbook_profile.get("sample_coverage"),
            "related_profiles": {
                "liveness_profile": "GET /api/frontier/worker-leases/liveness-profile",
                "alert_profile": "GET /api/frontier/worker-leases/liveness-alert-profile",
                "runbook_profile": "GET /api/frontier/worker-leases/liveness-runbook-profile",
                "metrics_profile": "GET /api/frontier/worker-leases/liveness-prometheus-metrics",
            },
            "delivery_boundaries": {
                "low_cardinality_payload_only": True,
                "webhook_url_included": False,
                "raw_worker_identity_included": False,
                "worker_hash_included": False,
                "claim_tokens_included": False,
                "raw_urls_included": False,
                "payload_bytes_included": False,
                "notification_delivery_performed": False,
            },
        }
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-profile-v1",
            "source": "frontier_worker_lease_liveness_runbook_profile",
            "as_of": runbook_profile.get("as_of"),
            "delivery_recommended": delivery_recommended,
            "payload": payload,
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "derived_from_liveness_runbook_profile": True,
                "low_cardinality_payload_only": True,
                "webhook_url_accepted": False,
                "notification_delivery": False,
                "lease_mutation": False,
                "worker_process_probe": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_webhook_payload_profile",
                "low_cardinality_notification_payload",
                "payload_preview_only",
                "derived_from_frontier_worker_lease_liveness_runbook_profile",
                "not_webhook_sender",
                "not_notification_delivery",
                "not_notification_retry_queue",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_on_call_rotation_system",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_notification_enqueue_preview(
        self,
        db: Session,
        *,
        target_key: str = "default",
        limit: int = 100,
        shard_id: int | None = None,
        min_status: str = "warning",
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        target_key_text = _required_low_cardinality_text(target_key, field_name="target_key")
        preview_now = now or datetime.now(UTC)
        if preview_now.tzinfo is None:
            preview_now = preview_now.replace(tzinfo=UTC)
        payload_profile = self.frontier_worker_lease_liveness_webhook_payload_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
            now=preview_now,
        )
        payload = payload_profile.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        alert_status = str(payload.get("alert_status") or "unknown")
        recommended_action_count = _safe_int(payload.get("recommended_action_count"))
        hour_bucket = preview_now.astimezone(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
        notification_key_payload = {
            "target_key": target_key_text,
            "min_status": min_status,
            "alert_status": alert_status,
            "recommended_action_count": recommended_action_count,
            "hour_bucket": hour_bucket,
        }
        notification_key_digest = hashlib.sha256(
            json.dumps(notification_key_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        enqueue_recommended = bool(payload_profile.get("delivery_recommended"))
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-enqueue-preview-v1",
            "source": "frontier_worker_lease_liveness_webhook_payload_profile",
            "as_of": preview_now.isoformat(),
            "target_key": target_key_text,
            "notification_kind": "frontier_worker_lease_liveness",
            "enqueue_recommended": enqueue_recommended,
            "enqueue_result_preview": "would_enqueue" if enqueue_recommended else "skipped_below_threshold",
            "notification_key_hash_prefix": notification_key_digest[:16],
            "notification_key_returned": False,
            "notification_key_basis": {
                "target_key": target_key_text,
                "min_status": min_status,
                "alert_status": alert_status,
                "recommended_action_count": recommended_action_count,
                "hour_bucket": hour_bucket,
            },
            "payload_profile": payload_profile.get("profile"),
            "payload": payload,
            "delivery_metadata_preview": {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-metadata-v1",
                "target_key": target_key_text,
                "webhook_url_persisted": False,
                "webhook_url_returned": False,
                "payload_body_returned": True,
                "created_from_payload_profile": payload_profile.get("profile"),
            },
            "execution_policy": {
                "metadata_only": True,
                "read_only": True,
                "durable_queue_write": False,
                "notification_delivery": False,
                "webhook_url_accepted": False,
                "webhook_url_persisted": False,
                "notification_key_returned": False,
                "lease_mutation": False,
                "worker_process_probe": False,
                "raw_worker_identity_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_enqueue_preview",
                "enqueue_preview_only",
                "durable_notification_queue_not_written",
                "low_cardinality_notification_payload",
                "notification_key_hash_only_returned",
                "not_webhook_sender",
                "not_notification_delivery",
                "not_notification_retry_queue",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_notification_enqueue(
        self,
        db: Session,
        *,
        target_key: str = "default",
        limit: int = 100,
        shard_id: int | None = None,
        min_status: str = "warning",
        max_attempts: int = 3,
        expiring_soon_warning_threshold: int = 1,
        expiring_soon_critical_threshold: int = 100,
        expired_active_warning_threshold: int = 1,
        expired_active_critical_threshold: int = 10,
        oldest_expired_active_age_warning_seconds: int = 300,
        oldest_expired_active_age_critical_seconds: int = 1800,
        now: datetime | None = None,
    ) -> dict[str, object]:
        target_key_text = _required_low_cardinality_text(target_key, field_name="target_key")
        if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        enqueue_now = now or datetime.now(UTC)
        if enqueue_now.tzinfo is None:
            enqueue_now = enqueue_now.replace(tzinfo=UTC)
        payload_profile = self.frontier_worker_lease_liveness_webhook_payload_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
            now=enqueue_now,
        )
        payload = payload_profile.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if not payload.get("delivery_recommended"):
            return self._frontier_worker_lease_liveness_notification_enqueue_response(
                enqueue_result="skipped_below_threshold",
                row=None,
                target_key=target_key_text,
                payload=payload,
            )

        if _is_sqlalchemy_session(db):
            result = self._frontier_worker_lease_liveness_notification_enqueue_response(
                enqueue_result="skipped_removed_queue",
                row=None,
                target_key=target_key_text,
                payload=payload,
            )
            result["removed_table"] = "frontier_worker_lease_liveness_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["durable_notification_queue"] = False
            result["execution_policy"]["delivery_ledger"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "frontier_notification_queue_table_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result

        alert_status = str(payload.get("alert_status") or "unknown")
        recommended_action_count = _safe_int(payload.get("recommended_action_count"))
        hour_bucket = enqueue_now.astimezone(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
        notification_key_payload = {
            "target_key": target_key_text,
            "min_status": min_status,
            "alert_status": alert_status,
            "recommended_action_count": recommended_action_count,
            "hour_bucket": hour_bucket,
        }
        notification_digest = hashlib.sha256(
            json.dumps(notification_key_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:32]
        notification_key = f"frontier-worker-lease-liveness:{notification_digest}"
        existing = (
            db.query(FrontierWorkerLeaseLivenessNotification)
            .filter(FrontierWorkerLeaseLivenessNotification.notification_key == notification_key)
            .one_or_none()
        )
        if existing is not None:
            return self._frontier_worker_lease_liveness_notification_enqueue_response(
                enqueue_result="skipped_existing_notification",
                row=existing,
                target_key=target_key_text,
                payload=payload,
            )

        row = FrontierWorkerLeaseLivenessNotification(
            notification_key=notification_key,
            target_key=target_key_text,
            notification_kind="frontier_worker_lease_liveness",
            status="pending",
            min_status=str(payload.get("min_status") or min_status),
            alert_status=alert_status,
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=enqueue_now,
            payload_json=payload,
            delivery_json={
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-metadata-v1",
                "target_key": target_key_text,
                "webhook_url_persisted": False,
                "webhook_url_returned": False,
                "created_from_payload_profile": payload_profile.get("profile"),
            },
        )
        db.add(row)
        db.flush()
        return self._frontier_worker_lease_liveness_notification_enqueue_response(
            enqueue_result="enqueued",
            row=row,
            target_key=target_key_text,
            payload=payload,
        )

    def _frontier_worker_lease_liveness_notification_enqueue_response(
        self,
        *,
        enqueue_result: str,
        row: FrontierWorkerLeaseLivenessNotification | None,
        target_key: str,
        payload: dict[str, object],
    ) -> dict[str, object]:
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-enqueue-v1",
            "source": "frontier_worker_lease_liveness_webhook_payload_profile",
            "enqueue_result": enqueue_result,
            "enqueued_notification_count": 1 if enqueue_result == "enqueued" else 0,
            "notification_id": getattr(row, "id", None) if row is not None else None,
            "notification_key_hash_prefix": notification_key_hash_prefix,
            "notification_key_returned": False,
            "target_key": target_key,
            "notification_required": bool(payload.get("delivery_recommended")),
            "alert_status": payload.get("alert_status"),
            "min_status": payload.get("min_status"),
            "payload_profile": payload.get("profile"),
            "execution_policy": {
                "durable_notification_queue": True,
                "delivery_ledger": True,
                "webhook_url_persisted": False,
                "webhook_url_required_at_delivery_time": True,
                "notification_delivery": False,
                "queue_mutation": enqueue_result == "enqueued",
                "row_lock": False,
                "lease_mutation": False,
                "worker_process_probe": False,
                "raw_worker_identity_returned": False,
                "notification_key_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_enqueue",
                "low_cardinality_notification_payload",
                "webhook_url_required_at_delivery_time",
                "not_raw_webhook_url_store",
                "notification_key_hash_only_returned",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_notification_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_notification_queue_profile(
        self,
        db: Session,
        *,
        limit: int = 20,
        target_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 10_000)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            result = _removed_frontier_notification_queue_payload(
                profile="kubernetes-inspired-frontier-worker-lease-liveness-notification-queue-profile-v1",
                source="frontier_worker_lease_liveness_webhook_payload_profile",
                removed_table="frontier_worker_lease_liveness_notifications",
                limit=bounded_limit,
                target_key=target_key_text,
                now=profile_now,
            )
            result["profile_policy"]["returns_raw_worker_identity"] = False
            result["profile_policy"]["mutates_worker_leases"] = False
            result["limitations"] = [*result["limitations"], "raw_worker_identity_not_returned"]
            return result
        query = db.query(FrontierWorkerLeaseLivenessNotification)
        if target_key_text is not None:
            query = query.filter(FrontierWorkerLeaseLivenessNotification.target_key == target_key_text)
        rows = (
            query.order_by(
                FrontierWorkerLeaseLivenessNotification.next_attempt_at.asc(),
                FrontierWorkerLeaseLivenessNotification.id.asc(),
            )
            .limit(bounded_limit + 1)
            .all()
        )
        sample_rows = rows[:bounded_limit]
        status_counts: dict[str, int] = {}
        alert_status_counts: dict[str, int] = {}
        notification_kind_counts: dict[str, int] = {}
        error_kind_counts: dict[str, int] = {}
        http_status_counts: dict[str, int] = {}
        pending_due_count = 0
        pending_delayed_count = 0
        retry_pending_count = 0
        sent_count = 0
        failed_count = 0
        oldest_due_age_seconds: int | None = None
        notification_profiles: list[dict[str, object]] = []
        for row in sample_rows:
            status = _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown")
            alert_status = _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown")
            notification_kind = _compact_low_cardinality_value(
                getattr(row, "notification_kind", None),
                fallback="unknown",
            )
            _increment_counter(status_counts, status)
            _increment_counter(alert_status_counts, alert_status)
            _increment_counter(notification_kind_counts, notification_kind)
            error_kind = _compact_low_cardinality_value(
                getattr(row, "last_error_kind", None),
                fallback="",
                max_length=120,
            )
            if error_kind:
                _increment_counter(error_kind_counts, error_kind)
            http_status = getattr(row, "last_http_status", None)
            if isinstance(http_status, int) and not isinstance(http_status, bool):
                _increment_counter(http_status_counts, str(http_status))

            attempt_count = _safe_int(getattr(row, "attempt_count", 0))
            max_attempts = _safe_int(getattr(row, "max_attempts", 0))
            next_attempt_at = getattr(row, "next_attempt_at", None)
            seconds_until_next_attempt = None
            due_lag_seconds = None
            if isinstance(next_attempt_at, datetime):
                if next_attempt_at.tzinfo is None:
                    next_attempt_at = next_attempt_at.replace(tzinfo=UTC)
                seconds_until_next_attempt = int((next_attempt_at - profile_now).total_seconds())
                if status == "pending":
                    if next_attempt_at <= profile_now:
                        pending_due_count += 1
                        due_lag_seconds = max(0, int((profile_now - next_attempt_at).total_seconds()))
                        oldest_due_age_seconds = max(oldest_due_age_seconds or 0, due_lag_seconds)
                    else:
                        pending_delayed_count += 1
                    if attempt_count > 0:
                        retry_pending_count += 1
            elif status == "pending":
                pending_delayed_count += 1

            if status == "sent":
                sent_count += 1
            elif status == "failed":
                failed_count += 1

            notification_key = getattr(row, "notification_key", None)
            notification_key_hash_prefix = (
                hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
                if isinstance(notification_key, str) and notification_key
                else None
            )
            payload_json = getattr(row, "payload_json", None)
            delivery_json = getattr(row, "delivery_json", None)
            payload_profile = payload_json.get("profile") if isinstance(payload_json, dict) else None
            delivery_profile = delivery_json.get("profile") if isinstance(delivery_json, dict) else None
            notification_profiles.append(
                {
                    "notification_id": getattr(row, "id", None),
                    "notification_key_hash_prefix": notification_key_hash_prefix,
                    "notification_key_returned": False,
                    "target_key": getattr(row, "target_key", None),
                    "notification_kind": notification_kind,
                    "status": status,
                    "min_status": _compact_low_cardinality_value(getattr(row, "min_status", None), fallback="unknown"),
                    "alert_status": alert_status,
                    "attempt_count": attempt_count,
                    "max_attempts": max_attempts,
                    "seconds_until_next_attempt": seconds_until_next_attempt,
                    "due_lag_seconds": due_lag_seconds,
                    "last_http_status": (
                        http_status if isinstance(http_status, int) and not isinstance(http_status, bool) else None
                    ),
                    "last_error_kind": error_kind or None,
                    "payload_profile": payload_profile,
                    "delivery_profile": delivery_profile,
                    "webhook_url_returned": False,
                    "claim_token_returned": False,
                    "payload_body_returned": False,
                    "raw_worker_identity_returned": False,
                }
            )
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-queue-profile-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "as_of": profile_now.isoformat(),
            "limit": bounded_limit,
            "target_key_filter": target_key_text,
            "notification_count": len(sample_rows),
            "notification_truncated": len(rows) > bounded_limit,
            "status_counts": dict(sorted(status_counts.items())),
            "alert_status_counts": dict(sorted(alert_status_counts.items())),
            "notification_kind_counts": dict(sorted(notification_kind_counts.items())),
            "error_kind_counts": dict(sorted(error_kind_counts.items())),
            "http_status_counts": dict(sorted(http_status_counts.items())),
            "delivery_summary": {
                "pending_due_count": pending_due_count,
                "pending_delayed_count": pending_delayed_count,
                "retry_pending_count": retry_pending_count,
                "sent_count": sent_count,
                "failed_count": failed_count,
                "oldest_due_age_seconds": oldest_due_age_seconds,
            },
            "notifications": notification_profiles,
            "profile_policy": {
                "metadata_only_notification_queue_sample": True,
                "bounded_lag_summary": True,
                "reads_payload_body": False,
                "returns_webhook_url": False,
                "returns_notification_key": False,
                "returns_claim_token": False,
                "returns_raw_worker_identity": False,
                "sends_notifications": False,
                "mutates_queue": False,
                "mutates_worker_leases": False,
            },
            "limitations": [
                "bounded_frontier_worker_lease_liveness_notification_queue_profile",
                "metadata_only_notification_queue_sample",
                "metadata_only_notification_lag_summary",
                "notification_key_hash_only_returned",
                "raw_webhook_urls_not_returned",
                "claim_tokens_not_returned",
                "raw_worker_identity_not_returned",
                "not_notification_delivery",
                "not_notification_claim_next",
                "not_notification_retry_worker",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
            ],
        }

    def claim_next_frontier_worker_lease_liveness_notification(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        normalized_worker_id = _required_low_cardinality_text(worker_id, field_name="worker_id", max_length=255)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
            raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
        claim_now = now or datetime.now(UTC)
        if claim_now.tzinfo is None:
            claim_now = claim_now.replace(tzinfo=UTC)
        lease_expires_at = claim_now + timedelta(seconds=visibility_timeout_seconds)
        if _is_sqlalchemy_session(db):
            result = self._frontier_worker_lease_liveness_notification_claim_response(
                row=None,
                claim_next_result="skipped_removed_queue",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )
            result["removed_table"] = "frontier_worker_lease_liveness_notifications"
            result["removed_queue_table_query"] = False
            result["execution_policy"]["notification_claim_next"] = False
            result["execution_policy"]["removed_queue_table_query"] = False
            result["limitations"] = [
                *result["limitations"],
                "frontier_notification_queue_table_removed",
                "no_persisted_notification_queue_rows",
            ]
            return result
        query = (
            db.query(FrontierWorkerLeaseLivenessNotification)
            .filter(FrontierWorkerLeaseLivenessNotification.status == "pending")
            .filter(FrontierWorkerLeaseLivenessNotification.next_attempt_at <= claim_now)
        )
        if target_key_text is not None:
            query = query.filter(FrontierWorkerLeaseLivenessNotification.target_key == target_key_text)
        rows = list(
            query.order_by(
                FrontierWorkerLeaseLivenessNotification.next_attempt_at.asc(),
                FrontierWorkerLeaseLivenessNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .all()
        )
        row = rows[0] if rows else None
        if row is None:
            return self._frontier_worker_lease_liveness_notification_claim_response(
                row=None,
                claim_next_result="no_pending_notification",
                worker_id=normalized_worker_id,
                claim_token=None,
                claim_token_hash_prefix=None,
                claimed_at=claim_now,
                lease_expires_at=lease_expires_at,
                visibility_timeout_seconds=visibility_timeout_seconds,
            )

        claim_token = secrets.token_urlsafe(32)
        claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
        worker_hash_prefix = hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16]
        row.status = "claimed"
        row.claimed_by = normalized_worker_id
        row.claimed_by_hash_prefix = worker_hash_prefix
        row.claim_token_hash = claim_token_hash
        row.claim_token_hash_prefix = claim_token_hash[:16]
        row.claimed_at = claim_now
        row.lease_expires_at = lease_expires_at
        delivery_json = getattr(row, "delivery_json", None)
        if not isinstance(delivery_json, dict):
            delivery_json = {}
        claim_attempt_count = _safe_int(delivery_json.get("claim_attempt_count")) + 1
        delivery_json["claim_attempt_count"] = claim_attempt_count
        delivery_json["active_claim"] = {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-claim-v1",
            "worker_id_hash_prefix": worker_hash_prefix,
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claimed_at": claim_now.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "claim_attempt_count": claim_attempt_count,
            "claim_token_returned_once": True,
            "raw_webhook_url_recorded": False,
            "raw_worker_identity_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        return self._frontier_worker_lease_liveness_notification_claim_response(
            row=row,
            claim_next_result="claimed",
            worker_id=normalized_worker_id,
            claim_token=claim_token,
            claim_token_hash_prefix=claim_token_hash[:16],
            claimed_at=claim_now,
            lease_expires_at=lease_expires_at,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    def _frontier_worker_lease_liveness_notification_claim_response(
        self,
        *,
        row: FrontierWorkerLeaseLivenessNotification | None,
        claim_next_result: str,
        worker_id: str,
        claim_token: str | None,
        claim_token_hash_prefix: str | None,
        claimed_at: datetime,
        lease_expires_at: datetime,
        visibility_timeout_seconds: int,
    ) -> dict[str, object]:
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        payload = getattr(row, "payload_json", None) if row is not None else None
        public_payload = _frontier_worker_lease_liveness_notification_public_payload(payload)
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-claim-next-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "claim_next_result": claim_next_result,
            "notification": {
                "notification_id": getattr(row, "id", None),
                "notification_key_hash_prefix": notification_key_hash_prefix,
                "notification_key_returned": False,
                "target_key": getattr(row, "target_key", None),
                "notification_kind": _compact_low_cardinality_value(
                    getattr(row, "notification_kind", None),
                    fallback="unknown",
                ),
                "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                "attempt_count": _safe_int(getattr(row, "attempt_count", 0)),
                "max_attempts": max(1, _safe_int(getattr(row, "max_attempts", 1))),
                "payload_profile": public_payload.get("profile") if isinstance(public_payload, dict) else None,
                "webhook_url_returned": False,
                "payload_body_returned": False,
                "raw_worker_identity_returned": False,
            }
            if row is not None
            else None,
            "payload": public_payload,
            "claim_token": claim_token,
            "claim_token_returned_once": claim_token is not None,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "worker_id_hash_prefix": hashlib.sha256(worker_id.encode("utf-8")).hexdigest()[:16],
            "claimed_at": claimed_at.isoformat(),
            "lease_expires_at": lease_expires_at.isoformat(),
            "visibility_timeout_seconds": visibility_timeout_seconds,
            "execution_policy": {
                "notification_claim_next": True,
                "raw_claim_token_persisted": False,
                "raw_claim_token_returned_once": claim_token is not None,
                "claim_token_hash_only_persisted": claim_token is not None,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "raw_worker_identity_returned": False,
                "notification_delivery_performed": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_claim_next",
                "claim_token_returned_once",
                "claim_token_hash_only_persisted",
                "external_notification_delivery_worker_handoff_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def record_frontier_worker_lease_liveness_notification_delivery_result(
        self,
        db: Session,
        *,
        notification_id: int,
        delivery_result: str,
        http_status: int | None = None,
        error_kind: str | None = None,
        retry_delay_seconds: int = 300,
        worker_id: str | None = None,
        claim_token: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if isinstance(notification_id, bool) or not isinstance(notification_id, int) or notification_id <= 0:
            raise ValueError("notification_id must be a positive integer")
        result_value = _compact_low_cardinality_value(delivery_result, fallback="", max_length=32)
        if result_value not in {"sent", "retry_scheduled", "failed"}:
            raise ValueError("delivery_result must be one of failed, retry_scheduled, sent")
        if http_status is not None and (isinstance(http_status, bool) or not isinstance(http_status, int) or not 100 <= http_status <= 599):
            raise ValueError("http_status must be between 100 and 599")
        error_kind_value = _compact_low_cardinality_value(error_kind, fallback="", max_length=120) or None
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        delivery_now = now or datetime.now(UTC)
        if delivery_now.tzinfo is None:
            delivery_now = delivery_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            raise ValueError("frontier worker lease liveness notification queue table has been removed")
        row = (
            db.query(FrontierWorkerLeaseLivenessNotification)
            .filter(FrontierWorkerLeaseLivenessNotification.id == notification_id)
            .one_or_none()
        )
        if row is None:
            raise ValueError("notification not found")
        if getattr(row, "claim_token_hash", None):
            normalized_worker_id = _required_low_cardinality_text(worker_id, field_name="worker_id", max_length=255)
            normalized_claim_token = _required_low_cardinality_text(claim_token, field_name="claim_token", max_length=512)
            expected_worker_hash = _compact_low_cardinality_value(
                getattr(row, "claimed_by_hash_prefix", None),
                fallback="",
                max_length=16,
            )
            actual_worker_hash = hashlib.sha256(normalized_worker_id.encode("utf-8")).hexdigest()[:16]
            if expected_worker_hash != actual_worker_hash:
                raise ValueError("worker_id does not match claimed notification")
            lease_expires_at = getattr(row, "lease_expires_at", None)
            if not isinstance(lease_expires_at, datetime):
                raise ValueError("notification claim lease expired")
            if lease_expires_at.tzinfo is None:
                lease_expires_at = lease_expires_at.replace(tzinfo=UTC)
            if lease_expires_at <= delivery_now:
                raise ValueError("notification claim lease expired")
            submitted_claim_token_hash = hashlib.sha256(normalized_claim_token.encode("utf-8")).hexdigest()
            if not secrets.compare_digest(submitted_claim_token_hash, str(getattr(row, "claim_token_hash", ""))):
                raise ValueError("claim_token does not match claimed notification")

        row.attempt_count = _safe_int(getattr(row, "attempt_count", 0)) + 1
        row.last_attempt_at = delivery_now
        row.last_http_status = http_status
        row.last_error_kind = error_kind_value
        row.claimed_by = None
        row.claimed_by_hash_prefix = None
        row.claim_token_hash = None
        row.claim_token_hash_prefix = None
        row.claimed_at = None
        row.lease_expires_at = None
        if result_value == "sent":
            row.status = "sent"
            row.delivered_at = delivery_now
            row.next_attempt_at = delivery_now
        elif result_value == "failed":
            row.status = "failed"
            row.next_attempt_at = delivery_now
        else:
            row.status = "pending"
            row.next_attempt_at = delivery_now + timedelta(seconds=retry_delay_seconds)
        delivery_json = getattr(row, "delivery_json", None)
        if not isinstance(delivery_json, dict):
            delivery_json = {}
        delivery_json["last_delivery_result"] = {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-record-v1",
            "delivery_result": result_value,
            "http_status": http_status,
            "error_kind": error_kind_value,
            "recorded_at": delivery_now.isoformat(),
            "retry_delay_seconds": retry_delay_seconds if result_value == "retry_scheduled" else None,
            "notification_delivery_performed_by_endpoint": False,
            "raw_webhook_url_recorded": False,
            "raw_worker_identity_recorded": False,
        }
        row.delivery_json = delivery_json
        db.flush()
        notification_key = getattr(row, "notification_key", None)
        notification_key_hash_prefix = (
            hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
            if isinstance(notification_key, str) and notification_key
            else None
        )
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-record-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "record_result": "recorded",
            "delivery_result": result_value,
            "notification": {
                "notification_id": getattr(row, "id", None),
                "notification_key_hash_prefix": notification_key_hash_prefix,
                "notification_key_returned": False,
                "target_key": getattr(row, "target_key", None),
                "notification_kind": _compact_low_cardinality_value(getattr(row, "notification_kind", None), fallback="unknown"),
                "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                "attempt_count": _safe_int(getattr(row, "attempt_count", 0)),
                "last_http_status": http_status,
                "last_error_kind": error_kind_value,
                "webhook_url_returned": False,
                "claim_token_returned": False,
                "payload_body_returned": False,
                "raw_worker_identity_returned": False,
            },
            "execution_policy": {
                "delivery_result_record": True,
                "notification_delivery_performed_by_endpoint": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_recorded": False,
                "raw_worker_identity_returned": False,
                "claim_token_hash_only_verified": bool(worker_id and claim_token),
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_delivery_record",
                "external_delivery_result_record_only",
                "claim_token_hash_only_verified",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def reclaim_expired_frontier_worker_lease_liveness_notification_claims(
        self,
        db: Session,
        *,
        limit: int = 20,
        retry_delay_seconds: int = 300,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 10_000)
        if isinstance(retry_delay_seconds, bool) or not isinstance(retry_delay_seconds, int) or not 0 <= retry_delay_seconds <= 86_400:
            raise ValueError("retry_delay_seconds must be between 0 and 86400")
        reclaim_now = now or datetime.now(UTC)
        if reclaim_now.tzinfo is None:
            reclaim_now = reclaim_now.replace(tzinfo=UTC)
        if _is_sqlalchemy_session(db):
            return {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-expired-claim-reclaim-v1",
                "source": "frontier_worker_lease_liveness_webhook_payload_profile",
                "queue_table": None,
                "removed_table": "frontier_worker_lease_liveness_notifications",
                "queue_status": "skipped_removed_queue",
                "limit": bounded_limit,
                "processed_count": 0,
                "reclaimed_count": 0,
                "failed_count": 0,
                "retry_delay_seconds": retry_delay_seconds,
                "notifications": [],
                "execution_policy": {
                    "expired_claim_reclaim": False,
                    "removed_queue_table_query": False,
                    "raw_claim_token_returned": False,
                    "raw_claim_token_persisted": False,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "raw_worker_identity_returned": False,
                    "notification_delivery_performed": False,
                    "payload_bytes_read": False,
                    "auto_remediation": False,
                },
                "limitations": [
                    "frontier_worker_lease_liveness_notification_expired_claim_reclaim",
                    "frontier_notification_queue_table_removed",
                    "no_persisted_notification_queue_rows",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_worker_process_probe",
                    "not_worker_membership_registry",
                    "not_auto_rebalance",
                    "not_auto_remediation",
                    "raw_webhook_urls_not_returned",
                    "raw_worker_identity_not_returned",
                ],
            }
        rows = list(
            db.query(FrontierWorkerLeaseLivenessNotification)
            .filter(FrontierWorkerLeaseLivenessNotification.status == "claimed")
            .filter(FrontierWorkerLeaseLivenessNotification.lease_expires_at <= reclaim_now)
            .order_by(
                FrontierWorkerLeaseLivenessNotification.lease_expires_at.asc(),
                FrontierWorkerLeaseLivenessNotification.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(bounded_limit)
            .all()
        )
        reclaimed_count = 0
        failed_count = 0
        notification_profiles: list[dict[str, object]] = []
        for row in rows:
            delivery_json = getattr(row, "delivery_json", None)
            if not isinstance(delivery_json, dict):
                delivery_json = {}
            claim_attempt_count = _safe_int(delivery_json.get("claim_attempt_count"))
            max_attempts = max(1, _safe_int(getattr(row, "max_attempts", 1)))
            previous_claim = {
                "worker_id_hash_prefix": _compact_low_cardinality_value(
                    getattr(row, "claimed_by_hash_prefix", None),
                    fallback="",
                    max_length=16,
                )
                or None,
                "claim_token_hash_prefix": _compact_low_cardinality_value(
                    getattr(row, "claim_token_hash_prefix", None),
                    fallback="",
                    max_length=16,
                )
                or None,
                "claimed_at": getattr(row, "claimed_at", None).isoformat()
                if isinstance(getattr(row, "claimed_at", None), datetime)
                else None,
                "lease_expires_at": getattr(row, "lease_expires_at", None).isoformat()
                if isinstance(getattr(row, "lease_expires_at", None), datetime)
                else None,
            }
            if claim_attempt_count >= max_attempts:
                row.status = "failed"
                row.next_attempt_at = reclaim_now
                row.last_error_kind = "claim_lease_expired"
                failed_count += 1
                reclaim_result = "failed_max_claim_attempts"
            else:
                row.status = "pending"
                row.next_attempt_at = reclaim_now + timedelta(seconds=retry_delay_seconds)
                reclaimed_count += 1
                reclaim_result = "reclaimed_to_pending"
            row.claimed_by = None
            row.claimed_by_hash_prefix = None
            row.claim_token_hash = None
            row.claim_token_hash_prefix = None
            row.claimed_at = None
            row.lease_expires_at = None
            delivery_json["last_expired_claim_reclaim"] = {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-expired-claim-reclaim-v1",
                "reclaim_result": reclaim_result,
                "reclaimed_at": reclaim_now.isoformat(),
                "retry_delay_seconds": retry_delay_seconds if reclaim_result == "reclaimed_to_pending" else None,
                "claim_attempt_count": claim_attempt_count,
                "max_attempts": max_attempts,
                "previous_claim": previous_claim,
                "raw_claim_token_returned": False,
                "raw_webhook_url_recorded": False,
                "raw_worker_identity_recorded": False,
                "notification_delivery_performed": False,
            }
            row.delivery_json = delivery_json
            notification_key = getattr(row, "notification_key", None)
            notification_key_hash_prefix = (
                hashlib.sha256(str(notification_key).encode("utf-8")).hexdigest()[:16]
                if isinstance(notification_key, str) and notification_key
                else None
            )
            notification_profiles.append(
                {
                    "notification_id": getattr(row, "id", None),
                    "notification_key_hash_prefix": notification_key_hash_prefix,
                    "notification_key_returned": False,
                    "target_key": getattr(row, "target_key", None),
                    "notification_kind": _compact_low_cardinality_value(getattr(row, "notification_kind", None), fallback="unknown"),
                    "status": _compact_low_cardinality_value(getattr(row, "status", None), fallback="unknown"),
                    "alert_status": _compact_low_cardinality_value(getattr(row, "alert_status", None), fallback="unknown"),
                    "reclaim_result": reclaim_result,
                    "claim_token_returned": False,
                    "webhook_url_returned": False,
                    "payload_body_returned": False,
                    "raw_worker_identity_returned": False,
                }
            )
        if rows:
            db.flush()
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-expired-claim-reclaim-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "limit": bounded_limit,
            "processed_count": len(rows),
            "reclaimed_count": reclaimed_count,
            "failed_count": failed_count,
            "retry_delay_seconds": retry_delay_seconds,
            "notifications": notification_profiles,
            "execution_policy": {
                "expired_claim_reclaim": True,
                "raw_claim_token_returned": False,
                "raw_claim_token_persisted": False,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "raw_worker_identity_returned": False,
                "notification_delivery_performed": False,
                "payload_bytes_read": False,
                "auto_remediation": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_expired_claim_reclaim",
                "bounded_expired_claim_reclaim",
                "claim_token_hash_only_cleared",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_lease_liveness_notification_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        target_key: str | None = None,
        visibility_timeout_seconds: int = 300,
        retry_delay_seconds: int = 300,
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> dict[str, object]:
        if dry_run is not True:
            raise ValueError("frontier worker lease liveness notification worker only supports dry_run=True")
        tick_now = now or datetime.now(UTC)
        if tick_now.tzinfo is None:
            tick_now = tick_now.replace(tzinfo=UTC)
        target_key_text = (
            _required_low_cardinality_text(target_key, field_name="target_key", max_length=96)
            if target_key is not None
            else None
        )
        claim = self.claim_next_frontier_worker_lease_liveness_notification(
            db,
            worker_id=worker_id,
            target_key=target_key_text,
            visibility_timeout_seconds=visibility_timeout_seconds,
            now=tick_now,
        )
        claim_next_result = str(claim.get("claim_next_result") if isinstance(claim, dict) else "unknown")
        if claim_next_result != "claimed":
            return {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-tick-v1",
                "source": "frontier_worker_lease_liveness_notifications",
                "worker_tick_result": claim_next_result,
                "delivery_result": "idle",
                "dry_run": dry_run,
                "target_key": target_key_text,
                "notification_claim": claim,
                "delivery_record": None,
                "execution_policy": {
                    "claim_next": True,
                    "records_delivery_result": False,
                    "notification_delivery_performed": False,
                    "dry_run_default": True,
                    "raw_webhook_url_required": False,
                    "raw_webhook_url_returned": False,
                    "raw_worker_identity_returned": False,
                    "raw_claim_token_persisted": False,
                },
                "limitations": [
                    "frontier_worker_lease_liveness_notification_worker_tick",
                    "single_notification_per_tick",
                    "dry_run_delivery_placeholder_only",
                    "not_webhook_sender",
                    "not_secret_manager",
                    "not_alertmanager_delivery",
                    "not_worker_process_probe",
                    "not_worker_membership_registry",
                    "not_auto_rebalance",
                    "not_auto_remediation",
                    "raw_webhook_urls_not_returned",
                    "raw_worker_identity_not_returned",
                ],
            }
        notification = claim.get("notification") if isinstance(claim, dict) else None
        notification_id = notification.get("notification_id") if isinstance(notification, dict) else None
        claim_token = claim.get("claim_token") if isinstance(claim, dict) else None
        if not isinstance(notification_id, int) or isinstance(notification_id, bool) or not isinstance(claim_token, str):
            raise ValueError("claim response missing notification_id or claim_token")
        public_claim = dict(claim)
        public_claim.pop("claim_token", None)
        public_claim["claim_token_returned_once"] = False
        public_claim_policy = (
            dict(public_claim.get("execution_policy"))
            if isinstance(public_claim.get("execution_policy"), dict)
            else {}
        )
        public_claim_policy["raw_claim_token_returned_once"] = False
        public_claim_policy["raw_claim_token_returned"] = False
        public_claim["execution_policy"] = public_claim_policy
        delivery_record = self.record_frontier_worker_lease_liveness_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result="retry_scheduled",
            error_kind="dry_run_notification_delivery_not_sent",
            retry_delay_seconds=retry_delay_seconds,
            worker_id=worker_id,
            claim_token=claim_token,
            now=tick_now,
        )
        return {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-tick-v1",
            "source": "frontier_worker_lease_liveness_notifications",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "dry_run": dry_run,
            "target_key": target_key_text,
            "retry_delay_seconds": retry_delay_seconds,
            "notification_claim": public_claim,
            "delivery_record": delivery_record,
            "execution_policy": {
                "claim_next": True,
                "records_delivery_result": True,
                "notification_delivery_performed": False,
                "dry_run_default": True,
                "raw_webhook_url_required": False,
                "raw_webhook_url_returned": False,
                "raw_worker_identity_returned": False,
                "raw_claim_token_persisted": False,
                "raw_claim_token_returned": False,
            },
            "limitations": [
                "frontier_worker_lease_liveness_notification_worker_tick",
                "single_notification_per_tick",
                "dry_run_delivery_placeholder_only",
                "not_webhook_sender",
                "not_secret_manager",
                "not_alertmanager_delivery",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_auto_rebalance",
                "not_auto_remediation",
                "raw_webhook_urls_not_returned",
                "raw_worker_identity_not_returned",
            ],
        }

    def frontier_worker_tick(
        self,
        db: Session,
        *,
        worker_id: str,
        shard_id: int,
        worker_lease_generation: int,
        crawl_job_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        worker_id = _normalize_worker_id(worker_id)
        if not worker_id:
            raise ValueError("worker_id is required")
        if isinstance(shard_id, bool) or shard_id < 0:
            raise ValueError("shard_id must be >= 0")
        if isinstance(worker_lease_generation, bool) or worker_lease_generation < 1:
            raise ValueError("worker_lease_generation must be >= 1")
        if crawl_job_id is not None and (isinstance(crawl_job_id, bool) or crawl_job_id < 1):
            raise ValueError("crawl_job_id must be >= 1")
        tick_now = now or datetime.now(UTC)
        if tick_now.tzinfo is None:
            tick_now = tick_now.replace(tzinfo=UTC)
        lease = self.renew_frontier_worker_lease(
            db,
            shard_id=shard_id,
            worker_id=worker_id,
            lease_generation=worker_lease_generation,
            now=tick_now,
        )
        base_payload: dict[str, object] = {
            "profile": "kubernetes-inspired-frontier-worker-tick-v1",
            "source": "frontier_worker_leases",
            "worker_id": worker_id,
            "shard_id": shard_id,
            "worker_lease_generation": worker_lease_generation,
            "crawl_job_id": crawl_job_id,
            "ticked_at": tick_now.isoformat(),
            "limitations": [
                "single_synchronous_tick_only",
                "not_background_worker_daemon",
                "not_leader_election",
                "not_exactly_once_worker_side_effect",
            ],
        }
        if lease is None:
            return {
                **base_payload,
                "status": "worker_lease_not_active",
                "worker_lease": None,
                "run_next": None,
                "limitations": [
                    *base_payload["limitations"],
                    "lease_renewal_required_before_claim",
                ],
            }
        worker_lease_payload = {
            "profile": "kubernetes-inspired-frontier-worker-tick-lease-renewal-v1",
            "source": "frontier_worker_leases",
            "worker_lease_id": lease.id,
            "worker_id": lease.worker_id,
            "shard_id": lease.shard_id,
            "worker_lease_generation": lease.lease_generation,
            "status": lease.status,
            "renewed_at": lease.renewed_at.isoformat() if lease.renewed_at else None,
            "expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "lease": lease.lease_json,
        }
        run_next_result = self.run_next_from_frontier_ready_queue(
            db,
            shard_id=shard_id,
            crawl_job_id=crawl_job_id,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
            now=tick_now,
        )
        return {
            **base_payload,
            "status": "ran" if run_next_result is not None else "no_claimable_ready_queue_item",
            "worker_lease": worker_lease_payload,
            "run_next": run_next_result,
        }

    def _frontier_worker_lease_evidence(
        self,
        lease: FrontierWorkerLease,
        *,
        status: str,
        now: datetime,
        previous_holder_identity: str | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "profile": "kubernetes-inspired-frontier-worker-lease-v1",
            "source": "frontier_worker_leases",
            "status": status,
            "worker_id": lease.worker_id,
            "shard_id": lease.shard_id,
            "host_partition_id": lease.host_partition_id,
            "lease_generation": lease.lease_generation,
            "lease_duration_seconds": lease.lease_duration_seconds,
            "heartbeat_interval_seconds": lease.heartbeat_interval_seconds,
            "renewed_at": now.isoformat(),
            "expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "transition_count": lease.transition_count,
            "worker_set_hash": lease.worker_set_hash,
            "ready_queue_claim_evidence": {
                "fields": ["worker_id", "worker_lease_generation", "frontier_lease_id", "frontier_attempt_id"],
                "heartbeat_history_persisted_in_hot_row": False,
            },
            "per_attempt_claim_boundary": {
                "table": None,
                "removed_table": "frontier_leases",
                "purpose": "attempt_ready_queue_and_result_commit_claim_marker",
                "not_replaced_by_worker_lease": True,
            },
            "limitations": [
                "not_frontier_claim",
                "not_exactly_once_commit",
                "not_background_worker_health_service",
            ],
        }
        if previous_holder_identity is not None:
            payload["previous_holder_identity"] = previous_holder_identity
        return payload

    def expire_stale_leases(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[FrontierLease]:
        now = now or datetime.now(UTC)
        if _is_sqlalchemy_session(db):
            claimed_rows = (
                db.query(FrontierReadyQueue)
                .filter(FrontierReadyQueue.crawl_status == "claimed")
                .order_by(FrontierReadyQueue.id.asc())
                .limit(limit * 4 if limit > 0 else 0)
                .all()
            )
            leases = []
            for row in claimed_rows:
                row_key_json = getattr(row, "row_key_json", None)
                if not isinstance(row_key_json, dict):
                    continue
                claim = dict(row_key_json.get("claim") or {})
                if claim.get("status") != "claimed":
                    continue
                expires_at = _parse_optional_datetime(claim.get("claim_expires_at"))
                if not isinstance(expires_at, datetime) or _aware_datetime(expires_at) > _aware_datetime(now):
                    continue
                leases.append(
                    FrontierLease(
                        id=_int_or_default(claim.get("frontier_lease_id"), 0) or None,
                        url_id=row.url_id,
                        url=None,
                        lease_token=None,
                        status="claimed",
                        expires_at=expires_at,
                        created_at=_parse_optional_datetime(claim.get("claimed_at")),
                    )
                )
                if len(leases) >= limit:
                    break
        else:
            leases = (
                db.query(FrontierLease)
                .filter(FrontierLease.status == "claimed", FrontierLease.expires_at <= now)
                .order_by(FrontierLease.expires_at.asc(), FrontierLease.id.asc())
                .limit(limit)
                .all()
            )
        result = {
            "status": "expired",
            "reason": "lease_expired",
            "expired_at": now.isoformat(),
        }
        self._attach_frontier_claim_update(result, attempt_status="expired")
        self._attach_frontier_reclaim_evidence(result, limit=limit)
        for lease in leases:
            lease.status = "expired"
            lease.finished_at = now
            lease.result_json = result
            self._expire_attempts_for_stale_lease(db, lease, result=result, now=now)
            self._requeue_ready_queue_rows_for_stale_lease(db, lease, now=now)
        db.commit()
        return leases

    def _expire_attempts_for_stale_lease(
        self,
        db: Session,
        lease: FrontierLease,
        *,
        result: dict[str, object],
        now: datetime,
    ) -> None:
        attempts = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.frontier_lease_id == lease.id, FrontierAttempt.status == "selected")
            .all()
        )
        for attempt in attempts:
            attempt.status = "expired"
            attempt.finished_at = now
            attempt_result = dict(result)
            self._attach_frontier_result_commit(attempt_result, attempt=attempt, attempt_status="expired")
            self._record_frontier_result_commit_ledger(
                db,
                result=attempt_result,
                attempt=attempt,
                lease=lease,
                attempt_status="expired",
            )
            attempt.result_json = attempt_result
            self._release_host_budget_from_attempt_snapshot(db, attempt)

    def _requeue_ready_queue_rows_for_stale_lease(
        self,
        db: Session,
        lease: FrontierLease,
        *,
        now: datetime,
    ) -> None:
        rows = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.url_id == lease.url_id, FrontierReadyQueue.crawl_status == "claimed")
            .all()
        )
        ready_bucket_seconds = 300
        ready_bucket = int(now.timestamp()) // ready_bucket_seconds * ready_bucket_seconds
        for row in rows:
            row_key_json = dict(row.row_key_json or {})
            claim = dict(row_key_json.get("claim") or {})
            if claim.get("frontier_lease_id") != lease.id:
                continue
            frontier_attempt_id = claim.get("frontier_attempt_id")
            row.crawl_status = "retry"
            row.ready_at = now
            row.ready_bucket = ready_bucket
            claim.update(
                {
                    "status": "expired",
                    "expired_at": now.isoformat(),
                    "requeued_at": now.isoformat(),
                }
            )
            row_key_json["claim"] = claim
            row_key_json["reclaim"] = {
                "profile": "sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1",
                "source": "manual_expire_stale_leases",
                "frontier_lease_id": lease.id,
                "frontier_attempt_id": frontier_attempt_id,
                "status": "requeued",
                "crawl_status": "retry",
                "ready_at": now.isoformat(),
                "requeued_at": now.isoformat(),
                "limitations": [
                    "not_background_reclaim_scheduler",
                    "not_skip_locked",
                    "not_dead_letter_queue",
                    "not_exactly_once_commit",
                ],
            }
            row.row_key_json = row_key_json

    def _release_host_budget_from_attempt_snapshot(self, db: Session, attempt: FrontierAttempt) -> None:
        snapshot = attempt.host_budget_snapshot_json if isinstance(attempt.host_budget_snapshot_json, dict) else {}
        host_budget_state_id = snapshot.get("host_budget_state_id")
        if host_budget_state_id is None:
            return
        state = db.query(HostBudgetState).filter(HostBudgetState.id == host_budget_state_id).one_or_none()
        if not isinstance(state, HostBudgetState):
            return
        self._release_host_budget_capacity(state)
        state.last_policy_update_source = "lease_reclaim"

    def _frontier_counts(self, items: list[RuntimeFrontierItem]) -> dict[str, int]:
        return {
            "total": len(items),
            "eligible": sum(1 for item in items if self._is_executable_projection(item)),
            "blocked": sum(1 for item in items if item.status == "blocked"),
            "suppressed": sum(1 for item in items if item.status == "suppressed"),
        }

    def _normalize_frontier_row(self, row: object | None) -> _FrontierRow | None:
        if row is None:
            return None
        try:
            values = tuple(row)
        except TypeError:
            return None
        if len(values) == 4:
            url_row, full_domain, apex_domain, frontier_state = values
        elif len(values) == 3:
            url_row, full_domain, apex_domain = values
            frontier_state = None
        else:
            return None
        return _FrontierRow(
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            frontier_state=frontier_state,
        )

    def _frontier_next_eligible_at(
        self,
        state: TopicFrontierState | None,
        *,
        now: datetime,
    ) -> datetime | None:
        if state is None:
            return None
        compact_next_eligible = getattr(state, "next_eligible_at", None)
        if compact_next_eligible is not None and compact_next_eligible > now:
            return compact_next_eligible
        if state.crawl_status == "retry" and state.retry_after is not None and state.retry_after > now:
            return state.retry_after
        if state.crawl_status == "revisit" and state.revisit_after is not None and state.revisit_after > now:
            return state.revisit_after
        return None

    def _ensure_runtime_frontier_state(
        self,
        db: Session,
        item: RuntimeFrontierItem,
        *,
        now: datetime,
    ) -> TopicFrontierState | None:
        if item.frontier_state is not None:
            return item.frontier_state
        try:
            state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == item.url.id).one_or_none()
        except Exception:
            return None
        if state is not None:
            return state if isinstance(state, TopicFrontierState) else None
        state = TopicFrontierState(
            url_id=item.url.id,
            discovered_at=now,
            discovery_depth=0,
            crawl_status="queued",
            priority_score=item.hints.priority_hint,
            topic_score=item.topic_hit_score,
            uncertainty_score=item.topic_uncertainty_score,
            score_breakdown_json=item.topic_breakdown,
            selected_count=0,
            success_count=0,
            failure_count=0,
            next_eligible_at=None,
        )
        db.add(state)
        item.frontier_state = state
        return state

    def _mark_frontier_selected(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.last_selected_at = now
        state.selected_count = (state.selected_count or 0) + 1

    def _mark_frontier_success(
        self,
        state: TopicFrontierState,
        *,
        now: datetime,
        revisit_hint: str = "normal",
        content_signature: str | None = None,
    ) -> None:
        state.success_count = (state.success_count or 0) + 1
        state.crawl_status = "revisit"
        state.retry_after = None
        effective_hint = self._adaptive_revisit_hint(
            state, revisit_hint, content_signature=content_signature
        )
        state.revisit_after = now + self._revisit_delay(effective_hint)
        state.next_eligible_at = state.revisit_after
        if content_signature is not None:
            state.last_content_signature = content_signature

    def _adaptive_revisit_hint(
        self,
        state: TopicFrontierState,
        base_hint: str,
        *,
        content_signature: str | None,
    ) -> str:
        if content_signature is None:
            return base_hint
        previous_signature = getattr(state, "last_content_signature", None)
        if previous_signature is None:
            return base_hint
        if content_signature == previous_signature:
            hint_escalation = {"rapid": "normal", "normal": "slow", "slow": "rare"}
            return hint_escalation.get(base_hint, base_hint)
        hint_deescalation = {"rare": "slow", "slow": "normal", "normal": "rapid"}
        return hint_deescalation.get(base_hint, base_hint)

    def _revisit_delay(self, revisit_hint: str) -> timedelta:
        key = f"{revisit_hint}_revisit_seconds"
        value = self._runtime_frontier_strategy.refetch_policy.get(key)
        if isinstance(value, int) and value > 0:
            return timedelta(seconds=value)
        normal_value = self._runtime_frontier_strategy.refetch_policy.get("normal_revisit_seconds")
        if isinstance(normal_value, int) and normal_value > 0:
            return timedelta(seconds=normal_value)
        return _FRONTIER_REVISIT_DELAY

    def _mark_frontier_failure(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.failure_count = (state.failure_count or 0) + 1
        state.crawl_status = "retry"
        state.retry_after = now + _FRONTIER_RETRY_DELAY
        state.revisit_after = None
        state.next_eligible_at = state.retry_after

    def _dedupe_projected_items(
        self,
        items: list[RuntimeFrontierItem],
        *,
        include_suppressed: bool,
    ) -> list[RuntimeFrontierItem]:
        deduped: list[RuntimeFrontierItem] = []
        seen_keys: dict[str, int] = {}
        for item in items:
            canonical_key = canonical_frontier_key(item.url.original_url)
            item.canonical_key = canonical_key
            duplicate_cluster_key = canonical_frontier_hash(canonical_key)
            if item.frontier_state is not None and item.frontier_state.duplicate_cluster_key != duplicate_cluster_key:
                item.frontier_state.duplicate_cluster_key = duplicate_cluster_key
            duplicate_of_frontier_id = seen_keys.get(canonical_key)
            if duplicate_of_frontier_id is not None:
                if include_suppressed:
                    deduped.append(
                        RuntimeFrontierItem(
                            frontier_id=item.frontier_id,
                            url=item.url,
                            full_domain=item.full_domain,
                            apex_domain=item.apex_domain,
                            hints=PathHeuristicHints(
                                path_class=getattr(item.hints, "path_class", "other"),
                                priority_hint=item.hints.priority_hint,
                                revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
                                suppression_hint="duplicate-canonical-url",
                                should_render_hint=item.hints.should_render_hint,
                                reason_tags=tuple(
                                    dict.fromkeys((*item.hints.reason_tags, "duplicate-canonical-url"))
                                ),
                            ),
                            status="suppressed",
                            eligible_by_domain=False,
                            next_eligible_at=item.next_eligible_at,
                            attempt_count=item.attempt_count,
                            topic_hit_score=item.topic_hit_score,
                            topic_uncertainty_score=item.topic_uncertainty_score,
                            topic_breakdown=item.topic_breakdown,
                            branch_yield_adjustment=item.branch_yield_adjustment,
                            branch_yield_score=item.branch_yield_score,
                            scorer_version=item.scorer_version,
                            frontier_state=item.frontier_state,
                            canonical_key=canonical_key,
                            duplicate_of_frontier_id=duplicate_of_frontier_id,
                        )
                    )
                continue
            seen_keys[canonical_key] = item.frontier_id
            deduped.append(item)
        return deduped


def _scorecard_rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def _scorecard_mean(values: list[int]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 4)


def _topic_label_value(label: object) -> str:
    if isinstance(label, TopicPageLabel):
        return label.value
    return str(label or "").strip().lower()


def _topic_calibration_example(label: TopicPageLabelRecord, state: TopicFrontierState | None) -> dict[str, object] | None:
    if state is None:
        return None
    label_value = _topic_label_value(label.label)
    if label_value not in {"strong", "weak", "irrelevant"}:
        return None
    score = max(0, min(100, _int_or_default(getattr(state, "topic_score", 0), 0)))
    breakdown = getattr(state, "score_breakdown_json", None)
    scorer_version = None
    if isinstance(breakdown, dict):
        scorer_version = breakdown.get("scorer_version")
    return {
        "label": label_value,
        "positive_label": label_value in {"strong", "weak"},
        "topic_score": score,
        "predicted_positive": score >= 50,
        "scorer_version": str(scorer_version or "unknown"),
    }


def _topic_calibration_summary(examples: list[dict[str, object]]) -> dict[str, object]:
    true_positive = sum(1 for item in examples if item["positive_label"] and item["predicted_positive"])
    false_positive = sum(1 for item in examples if not item["positive_label"] and item["predicted_positive"])
    true_negative = sum(1 for item in examples if not item["positive_label"] and not item["predicted_positive"])
    false_negative = sum(1 for item in examples if item["positive_label"] and not item["predicted_positive"])
    return {
        "positive_threshold": 50,
        "positive_labels": ["strong", "weak"],
        "negative_labels": ["irrelevant"],
        "confusion": {
            "true_positive": true_positive,
            "false_positive": false_positive,
            "true_negative": true_negative,
            "false_negative": false_negative,
        },
        "precision": round(_scorecard_rate(true_positive, true_positive + false_positive), 3),
        "recall": round(_scorecard_rate(true_positive, true_positive + false_negative), 3),
        "false_positive_rate": round(_scorecard_rate(false_positive, false_positive + true_negative), 3),
    }


def _topic_score_buckets(examples: list[dict[str, object]]) -> dict[str, dict[str, int]]:
    buckets = {
        "0-19": {"strong": 0, "weak": 0, "irrelevant": 0},
        "20-49": {"strong": 0, "weak": 0, "irrelevant": 0},
        "50-79": {"strong": 0, "weak": 0, "irrelevant": 0},
        "80-100": {"strong": 0, "weak": 0, "irrelevant": 0},
    }
    for item in examples:
        score = int(item["topic_score"])
        if score < 20:
            bucket = "0-19"
        elif score < 50:
            bucket = "20-49"
        elif score < 80:
            bucket = "50-79"
        else:
            bucket = "80-100"
        label = str(item["label"])
        buckets[bucket][label] += 1
    return buckets


def _topic_window_drift(examples: list[dict[str, object]]) -> dict[str, object]:
    midpoint = len(examples) // 2
    current = examples[:midpoint]
    reference = examples[midpoint:]
    current_score = _scorecard_mean([int(item["topic_score"]) for item in current])
    reference_score = _scorecard_mean([int(item["topic_score"]) for item in reference])
    current_positive_rate = _scorecard_rate(
        sum(1 for item in current if item["positive_label"]),
        len(current),
    )
    reference_positive_rate = _scorecard_rate(
        sum(1 for item in reference if item["positive_label"]),
        len(reference),
    )
    return {
        "comparison": "recent_half_vs_older_half",
        "current_window": {
            "label_count": len(current),
            "mean_topic_score": current_score,
            "positive_label_rate": current_positive_rate,
        },
        "reference_window": {
            "label_count": len(reference),
            "mean_topic_score": reference_score,
            "positive_label_rate": reference_positive_rate,
        },
        "mean_topic_score_delta": round(current_score - reference_score, 4),
        "positive_label_rate_delta": round(current_positive_rate - reference_positive_rate, 4),
    }


def _topic_drift_flags(examples: list[dict[str, object]], calibration: dict[str, object]) -> list[str]:
    flags: list[str] = []
    if len(examples) < 4:
        flags.append("insufficient_profiled_labels")
    confusion = calibration.get("confusion") if isinstance(calibration, dict) else {}
    if isinstance(confusion, dict) and int(confusion.get("false_positive") or 0) > int(confusion.get("true_positive") or 0):
        flags.append("false_positive_pressure")
    drift = _topic_window_drift(examples)
    if abs(float(drift["mean_topic_score_delta"])) >= 20:
        flags.append("mean_score_shift")
    if abs(float(drift["positive_label_rate_delta"])) >= 0.25:
        flags.append("label_mix_shift")
    return flags


def _frontier_scorecard_evidence_coverage(counts: dict[str, int]) -> dict[str, object]:
    attempts = int(counts.get("attempts") or 0)
    matchable_attempts = int(counts.get("search_index_matchable_attempts") or 0)
    return {
        "profile": "frontier-strategy-scorecard-evidence-coverage-v1",
        "discovery": _frontier_scorecard_coverage_item(
            covered=int(counts.get("discovery_evidence_attempts") or 0),
            denominator=attempts,
            denominator_name="attempts",
        ),
        "saved_information": _frontier_scorecard_coverage_item(
            covered=int(counts.get("saved_information_summary_attempts") or 0),
            denominator=attempts,
            denominator_name="attempts",
        ),
        "search_index_matchable": _frontier_scorecard_coverage_item(
            covered=matchable_attempts,
            denominator=attempts,
            denominator_name="attempts",
        ),
        "search_index_quality_evidence": _frontier_scorecard_coverage_item(
            covered=int(counts.get("search_index_quality_evidence_hits") or 0),
            denominator=matchable_attempts,
            denominator_name="search_index_matchable_attempts",
        ),
    }


def _frontier_scorecard_coverage_item(*, covered: int, denominator: int, denominator_name: str) -> dict[str, object]:
    covered = max(0, covered)
    denominator = max(0, denominator)
    return {
        "covered_attempts": covered,
        "missing_attempts": max(0, denominator - covered),
        "coverage_rate": _scorecard_rate(covered, denominator),
        "denominator": denominator_name,
    }


def _frontier_scorecard_evidence_gaps(evidence_coverage: dict[str, object]) -> list[dict[str, object]]:
    reasons = {
        "discovery": "missing_discovery_evidence",
        "saved_information": "missing_saved_information_summary",
        "search_index_matchable": "missing_capture_search_index_key",
        "search_index_quality_evidence": "missing_search_index_quality_evidence",
    }
    gaps: list[dict[str, object]] = []
    for evidence in ("discovery", "saved_information", "search_index_matchable", "search_index_quality_evidence"):
        item = evidence_coverage.get(evidence)
        if not isinstance(item, dict):
            continue
        missing_attempts = int(item.get("missing_attempts") or 0)
        if missing_attempts <= 0:
            continue
        gaps.append(
            {
                "evidence": evidence,
                "reason": reasons[evidence],
                "missing_attempts": missing_attempts,
                "coverage_rate": item.get("coverage_rate"),
                "denominator": item.get("denominator"),
            }
        )
    return gaps


def _frontier_strategy_comparison_score(scorecard: dict[str, object]) -> float:
    metrics = scorecard.get("metrics")
    if not isinstance(metrics, dict):
        return 0.0
    weighted = (
        float(metrics.get("topic_hit_rate") or 0.0) * 0.4
        + float(metrics.get("capture_success_rate") or 0.0) * 0.3
        + float(metrics.get("discovery_hit_rate") or 0.0) * 0.2
        + float(metrics.get("low_noise_search_index_hit_rate") or 0.0) * 0.1
    )
    return round(weighted, 4)


def _canonical_json_digest(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _non_empty_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    items: list[str] = []
    for item in value:
        text = _non_empty_string(item)
        if text is not None and text not in items:
            items.append(text)
    return items


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _increment_counter(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1
