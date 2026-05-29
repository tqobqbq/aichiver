from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Any, Callable, ClassVar
from urllib.parse import urlsplit

from sqlalchemy import or_ as db_or
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from webarchiver.codebooks import request_method_codes, scheme_codes
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.models import (
    ApexDomain,
    BranchYieldMetric,
    CaptureSearchDocument,
    CrawlJob,
    FrontierAttempt,
    FrontierLearningEvent,
    FrontierReadyQueue,
    FrontierResultCommit,
    FrontierStrategyVersion,
    FrontierWorkerLease,
    FullDomain,
    HostBudgetState,
    TopicPageLabelRecord,
    TopicScorerVersion,
    TopicFrontierState,
    Url,
)
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence, FrontierClaimMarker
from webarchiver.application import frontier_cardinality_observation
from webarchiver.application import frontier_checkpoint_recovery
from webarchiver.application import frontier_claim_marker_health
from webarchiver.application import frontier_claim_pressure
from webarchiver.application import frontier_cold_export
from webarchiver.application import frontier_capture_result_evidence
from webarchiver.application import frontier_crawl_trap_pressure
from webarchiver.application import frontier_generate_readiness
from webarchiver.application import frontier_host_pacing
from webarchiver.application import frontier_projection_summary
from webarchiver.application import frontier_ready_queue_claim_plan
from webarchiver.application import frontier_ready_queue_lag
from webarchiver.application import frontier_ready_queue_ordering
from webarchiver.application import frontier_scorecard_metrics
from webarchiver.application import frontier_scorecard_profile
from webarchiver.application import frontier_scorecard_replay
from webarchiver.application import frontier_scope_profile
from webarchiver.application import frontier_strategy_comparison
from webarchiver.application import frontier_strategy_versions
from webarchiver.application import frontier_topic_calibration
from webarchiver.application import frontier_url_seen_observation
from webarchiver.application import frontier_worker_commit_profile
from webarchiver.application import frontier_worker_lease_liveness
from webarchiver.application import frontier_worker_rebalance
from webarchiver.application.work_queue_lifecycle import (
    claim_expires_at as _work_queue_claim_expires_at,
    claim_token_hash as _work_queue_claim_token_hash,
    claim_token_hash_prefix as _work_queue_claim_token_hash_prefix,
    claim_token_hash_prefix_from_hash as _work_queue_claim_token_hash_prefix_from_hash,
    claim_token_matches as _work_queue_claim_token_matches,
    issue_claim_token as _issue_work_queue_claim_token,
    validate_visibility_timeout_seconds as _validate_work_queue_visibility_timeout_seconds,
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
from webarchiver.application import frontier_adaptive_refetch
from webarchiver.scheduler.url_identity import (
    canonical_frontier_hash,
    canonical_frontier_key,
    frontier_host_partition,
    frontier_ready_row_key,
    frontier_worker_assignment,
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


def _ready_queue_claim_expires_at(claimed_at: datetime) -> datetime:
    return _work_queue_claim_expires_at(
        claimed_at,
        int(_FRONTIER_LEASE_TTL.total_seconds()),
    )


_FRONTIER_REVISIT_DELAY = timedelta(days=7)
_LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX = 0.25
def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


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
    claim_marker_status: str

    _PROFILE: ClassVar[str] = "frontier-claim-update-contract-v1"
    _STAGE_NAMES: ClassVar[tuple[str, ...]] = (
        "scheduler_claim",
        "capture_execute",
        "frontier_state_update",
    )
    _ALLOWED_CLAIM_MARKER_STATUSES: ClassVar[tuple[str, ...]] = (
        "claimed",
        "completed",
        "failed",
        "blocked",
        "expired",
    )
    _ATTEMPT_TO_CLAIM_MARKER_STATUS: ClassVar[dict[str, str]] = {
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
    def allowed_claim_marker_statuses(cls) -> tuple[str, ...]:
        return cls._ALLOWED_CLAIM_MARKER_STATUSES

    @classmethod
    def for_attempt_status(cls, attempt_status: str) -> "FrontierClaimUpdate":
        try:
            claim_marker_status = cls._ATTEMPT_TO_CLAIM_MARKER_STATUS[attempt_status]
        except KeyError as exc:
            raise ValueError(f"unsupported frontier attempt status: {attempt_status}") from exc
        return cls(attempt_status=attempt_status, claim_marker_status=claim_marker_status)

    def as_json(self) -> dict[str, object]:
        return {
            "profile": self._PROFILE,
            "stage_names": list(self._STAGE_NAMES),
            "attempt_status": self.attempt_status,
            "claim_marker_status": self.claim_marker_status,
            "stage_statuses": {
                "scheduler_claim": "claimed",
                "capture_execute": self.attempt_status,
                "frontier_state_update": self.claim_marker_status,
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
        return [frontier_strategy_versions.serialize_strategy_version(row) for row in rows]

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
        candidate = frontier_strategy_versions.candidate_inputs(
            name=name,
            version=version,
            descriptor_json=descriptor_json,
            metadata_json=metadata_json,
        )
        event = FrontierLearningEvent(
            **frontier_strategy_versions.candidate_created_event_kwargs(
                strategy_name=str(candidate["name"]),
                strategy_version=str(candidate["version"]),
                created_by=created_by,
            )
        )
        db.add(event)
        db.flush()
        strategy = FrontierStrategyVersion(
            name=str(candidate["name"]),
            version=str(candidate["version"]),
            status="candidate",
            descriptor_json=candidate["descriptor_json"],
            created_by_event_id=event.id,
            metadata_json=candidate["metadata_json"],
        )
        db.add(strategy)
        db.commit()
        return frontier_strategy_versions.serialize_strategy_version(strategy)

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
        frontier_strategy_versions.validate_supported_strategy_name(strategy.name)
        validate_frontier_strategy_descriptor_json(strategy.descriptor_json)
        scorecard = self.evaluate_frontier_strategy_scorecard(
            db,
            descriptor_json=strategy.descriptor_json,
            name=strategy.name,
            version=strategy.version,
        )
        if blocker_error := frontier_strategy_versions.activation_blocker_error(scorecard):
            raise ValueError(blocker_error)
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
                **frontier_strategy_versions.activated_event_kwargs(
                    strategy_id=int(strategy.id),
                    strategy_version=strategy.version,
                    reviewer=reviewer,
                    effective_at=now,
                )
            )
        )
        db.commit()
        return frontier_strategy_versions.serialize_strategy_version(strategy)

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
        search_index_capture_keys = self._frontier_attempt_search_index_capture_keys(attempts)
        search_index_document_rows = self._frontier_attempt_search_index_document_rows(
            db,
            search_index_capture_keys,
        )
        search_index_document_counts = frontier_scorecard_metrics.search_index_document_counts(
            search_index_document_rows,
            search_index_capture_keys,
        )
        readable_search_index_document_counts = frontier_scorecard_metrics.search_index_document_counts(
            search_index_document_rows,
            search_index_capture_keys,
            predicate=frontier_scorecard_metrics.search_document_probably_readable,
        )
        low_noise_search_index_document_counts = frontier_scorecard_metrics.search_index_document_counts(
            search_index_document_rows,
            search_index_capture_keys,
            predicate=lambda row: frontier_scorecard_metrics.search_document_low_noise(
                row,
                template_noise_ratio_max=_LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX,
            ),
        )
        quality_evidence_search_index_document_counts = frontier_scorecard_metrics.search_index_document_counts(
            search_index_document_rows,
            search_index_capture_keys,
            predicate=frontier_scorecard_metrics.search_document_has_readability_signal,
        )
        counts = frontier_scorecard_metrics.scorecard_counts(
            attempts,
            search_index_document_counts=search_index_document_counts,
            readable_search_index_document_counts=readable_search_index_document_counts,
            low_noise_search_index_document_counts=low_noise_search_index_document_counts,
            quality_evidence_search_index_document_counts=quality_evidence_search_index_document_counts,
        )
        metrics = frontier_scorecard_metrics.scorecard_metrics(
            attempts,
            counts,
            policy,
            search_index_document_counts=search_index_document_counts,
            readable_search_index_document_counts=readable_search_index_document_counts,
            low_noise_search_index_document_counts=low_noise_search_index_document_counts,
        )
        shadow_replay = frontier_scorecard_replay.attempt_shadow_replay(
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
        candidate_snapshot_replay = frontier_scorecard_replay.candidate_snapshot_replay(
            decision_audits,
            candidate_descriptor=descriptor,
            policy=policy,
        )
        return frontier_scorecard_profile.scorecard_profile(
            descriptor=descriptor,
            policy=policy,
            counts=counts,
            metrics=metrics,
            shadow_replay=shadow_replay,
            candidate_snapshot_replay=candidate_snapshot_replay,
            low_noise_template_noise_ratio_max=_LOW_NOISE_TEMPLATE_NOISE_RATIO_MAX,
        )

    def compare_frontier_strategy_scorecards(
        self,
        db: Session,
        *,
        candidates: list[dict[str, object]],
    ) -> dict[str, object]:
        scorecards: list[dict[str, object]] = []
        for candidate in frontier_strategy_comparison.normalized_candidates(candidates):
            scorecard = self.evaluate_frontier_strategy_scorecard(
                db,
                descriptor_json=candidate["descriptor_json"],
                name=str(candidate["name"]),
                version=str(candidate["version"]),
            )
            scorecards.append(scorecard)
        return frontier_strategy_comparison.comparison_profile(scorecards)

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
        return frontier_topic_calibration.drift_profile(rows, limit=bounded_limit)

    def _frontier_attempt_search_index_document_rows(
        self,
        db: Session,
        capture_keys: set[tuple[str, int]],
    ) -> list[CaptureSearchDocument]:
        if not capture_keys:
            return []

        capture_kinds = sorted({kind for kind, _capture_id in capture_keys})
        capture_ids = sorted({capture_id for _kind, capture_id in capture_keys})
        return (
            db.query(CaptureSearchDocument)
            .filter(
                CaptureSearchDocument.capture_kind.in_(capture_kinds),
                CaptureSearchDocument.capture_id.in_(capture_ids),
            )
            .all()
        )

    def _frontier_attempt_search_index_capture_keys(
        self,
        attempts: list[FrontierAttempt],
    ) -> set[tuple[str, int]]:
        return {
            capture_key
            for attempt in attempts
            if (capture_key := frontier_scorecard_metrics.capture_key_for_attempt(attempt)) is not None
        }

    def _frontier_strategy_scorecard_decision_audits(
        self,
        db: Session,
        *,
        attempts: list[FrontierAttempt],
        decision_kind: str,
        limit: int,
    ) -> list[object]:
        return self._frontier_attempt_decision_audits(attempts, decision_kind=decision_kind, limit=limit)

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

        topic_score_bucket = frontier_ready_queue_ordering.topic_score_bucket(
            getattr(item, "topic_hit_score", 0)
        )
        branch_yield_score_int = frontier_ready_queue_ordering.branch_yield_score(
            getattr(item, "branch_yield_score", None)
        )
        ready_key_with_evidence = dict(ready_key)
        ready_key_with_evidence["claim_ordering_evidence"] = (
            frontier_ready_queue_ordering.claim_ordering_evidence(
                topic_score_bucket=topic_score_bucket,
                branch_yield_score=branch_yield_score_int,
            )
        )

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
        claim_order_policy = frontier_ready_queue_ordering.claim_order_policy(
            single_shard_scan=shard_id is not None
        )
        rows = (
            query.order_by(
                *frontier_ready_queue_ordering.claim_ordering(single_shard_scan=shard_id is not None)
            )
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
        frontier_claim_pressure.validate_limit(limit=limit, shard_id=shard_id)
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
        claim_order_policy = frontier_ready_queue_ordering.claim_order_policy(
            single_shard_scan=single_shard_scan
        )
        if effective_worker_shard_ids is not None and not effective_worker_shard_ids:
            return frontier_claim_pressure.empty_profile(
                limit=limit,
                shard_id=shard_id,
                ready_at_lte=profile_now,
                claim_order_policy=claim_order_policy,
                worker_shard_filter_evidence=worker_shard_filter_evidence,
            )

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
            query.order_by(*frontier_ready_queue_ordering.claim_ordering(single_shard_scan=single_shard_scan))
            .limit(limit + 1)
            .all()
        )
        sampled_rows = rows[:limit]
        candidate_profiles = [
            frontier_claim_pressure.candidate_profile(
                row,
                claimability=claimability,
                reason=reason,
            )
            for row in sampled_rows
            for claimability, reason in (
                self._ready_queue_claim_pressure_candidate_status(
                    db,
                    ready_row=row,
                    worker_id=worker_id,
                    worker_lease_generation=worker_lease_generation,
                    now=profile_now,
                ),
            )
        ]
        return frontier_claim_pressure.profile(
            candidate_profiles=candidate_profiles,
            limit=limit,
            shard_id=shard_id,
            ready_at_lte=profile_now,
            sample_truncated=len(rows) > limit,
            claim_order_policy=claim_order_policy,
            worker_shard_filter_evidence=worker_shard_filter_evidence,
        )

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
        return frontier_ready_queue_claim_plan.single_sql_claim_plan(
            expected_ready_row_count=expected_ready_row_count,
            expected_claims_per_second=expected_claims_per_second,
            visibility_timeout_seconds=visibility_timeout_seconds,
            average_claim_row_bytes=average_claim_row_bytes,
            shard_count=shard_count,
            worker_count=worker_count,
        )

    def frontier_ready_queue_worker_commit_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        attempt_limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        frontier_worker_commit_profile.validate_limits(
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
        )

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

        attempt_rows = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.status.in_(frontier_worker_commit_profile.TERMINAL_ATTEMPT_STATUSES))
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

        return frontier_worker_commit_profile.profile(
            ready_rows=sampled_ready_rows,
            attempt_rows=sampled_attempts,
            ledger_attempt_ids=ledger_attempt_ids,
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
            sampled_at=profile_now,
            ready_rows_truncated=len(ready_rows) > limit,
            attempt_rows_truncated=len(attempt_rows) > attempt_limit,
            worker_lease_policy_required=self.require_ready_queue_worker_lease,
        )

    def record_frontier_attempt_cold_export_manifest(
        self,
        db: Session,
        *,
        cutoff_before: datetime,
        limit: int = 1000,
        partition_key: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        return frontier_cold_export.record_frontier_attempt_cold_export_manifest(
            db,
            cutoff_before=cutoff_before,
            limit=limit,
            partition_key=partition_key,
            now=now,
        )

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

        return frontier_cold_export.export_frontier_attempt_cold_export_artifact(
            manifest_id=manifest_id,
            export_key=export_key,
        )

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

        return frontier_cold_export.export_frontier_attempt_full_fidelity_cold_export_artifact(
            manifest_id=manifest_id,
            export_key=export_key,
        )

    def export_pending_frontier_attempt_cold_export_artifacts(
        self,
        db: Session,
        *,
        limit: int = 10,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Write cold-export artifacts for a bounded batch of recorded manifest rows."""

        return frontier_cold_export.export_pending_frontier_attempt_cold_export_artifacts(
            limit=limit,
            now=now,
        )

    def frontier_attempt_cold_export_artifact_fixity_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify bounded cold-export artifact object fixity from internal ledger pointers."""

        return frontier_cold_export.frontier_attempt_cold_export_artifact_fixity_profile(limit=limit)

    def record_frontier_attempt_cold_export_artifact_fixity(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Verify cold-export artifacts and persist compact fixity evidence to the manifest ledger."""

        return frontier_cold_export.record_frontier_attempt_cold_export_artifact_fixity(
            limit=limit,
            now=now,
        )

    def frontier_attempt_hot_row_delete_candidate_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        """Return a bounded dry-run profile for terminal attempt hot-row deletion eligibility."""

        return frontier_cold_export.frontier_attempt_hot_row_delete_candidate_profile(limit=limit)

    def record_frontier_attempt_hot_row_delete_candidates(
        self,
        db: Session,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Persist compact hot-row deletion candidate evidence for verified cold-export manifests."""

        return frontier_cold_export.record_frontier_attempt_hot_row_delete_candidates(
            limit=limit,
            now=now,
        )

    def execute_frontier_attempt_hot_row_deletes(
        self,
        db: Session,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Delete bounded hot frontier_attempt rows whose verified cold-export evidence is rechecked."""

        return frontier_cold_export.execute_frontier_attempt_hot_row_deletes(
            limit=limit,
            now=now,
        )

    def frontier_attempt_cold_restore_verification_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify deleted hot attempt batches still have readable cold-export attempt entries."""

        return frontier_cold_export.frontier_attempt_cold_restore_verification_profile(limit=limit)

    def frontier_attempt_full_fidelity_cold_restore_verification_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
    ) -> dict[str, object]:
        """Verify full-fidelity cold artifacts contain restorable frontier_attempt rows."""

        return frontier_cold_export.frontier_attempt_full_fidelity_cold_restore_verification_profile(limit=limit)

    def restore_frontier_attempts_from_full_fidelity_cold_export(
        self,
        db: Session,
        *,
        limit: int = 100,
        storage: Any | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        """Restore bounded deleted frontier_attempt rows from verified full-fidelity cold artifacts."""

        return frontier_cold_export.restore_frontier_attempts_from_full_fidelity_cold_export(
            limit=limit,
            now=now,
        )

    def frontier_attempt_cold_restore_plan(
        self,
        db: Session,
        *,
        limit: int = 100,
    ) -> dict[str, object]:
        """Describe which frontier_attempt columns are restorable from current cold artifacts."""

        return frontier_cold_export.frontier_attempt_cold_restore_plan(limit=limit)

    def frontier_checkpoint_recovery_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        attempt_limit: int = 100,
        shard_id: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, object]:
        frontier_checkpoint_recovery.validate_limits(
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
        )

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

        return frontier_checkpoint_recovery.readiness_profile(
            ready_rows=sampled_ready_rows,
            attempt_rows=sampled_attempts,
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
            sampled_at=profile_now,
            ready_rows_truncated=len(ready_rows) > limit,
            attempt_rows_truncated=len(attempt_rows) > attempt_limit,
        )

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
        frontier_ready_queue_lag.validate_lag_profile_inputs(limit=limit, shard_id=shard_id)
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
        return frontier_ready_queue_lag.profile(
            sampled_rows,
            limit=limit,
            shard_id=shard_id,
            ready_at_lte=ready_at_lte,
            sample_truncated=len(rows) > limit,
        )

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
        frontier_ready_queue_lag.validate_alert_thresholds(
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
        lag_profile = self.frontier_ready_queue_lag_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            now=now,
        )
        return frontier_ready_queue_lag.alert_profile(
            lag_profile,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )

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
        return frontier_ready_queue_lag.runbook_profile(alert_profile)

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
        return frontier_ready_queue_lag.prometheus_metrics(runbook_profile)

    def frontier_ready_queue_lag_prometheus_alert_rules(self) -> dict[str, object]:
        return frontier_ready_queue_lag.prometheus_alert_rules()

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
        frontier_ready_queue_lag.validate_webhook_min_status(min_status)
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
        return frontier_ready_queue_lag.webhook_payload_profile(runbook_profile, min_status=min_status)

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
        claim_order_policy = frontier_ready_queue_ordering.claim_order_policy(
            single_shard_scan=single_shard_scan
        )
        rows = (
            query.order_by(*frontier_ready_queue_ordering.claim_ordering(single_shard_scan=single_shard_scan))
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
        lease = self._claim_ready_queue_marker(item, now=claim_now)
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
        claim_token_hash = lease.claim_token_hash
        if claim_token_hash is None:
            claim_token_hash = _work_queue_claim_token_hash(lease.lease_token)
        claim_token_hash_prefix = (
            lease.claim_token_hash_prefix
            or _work_queue_claim_token_hash_prefix_from_hash(claim_token_hash)
        )
        row_key_json["claim"] = {
            "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
            "status": "claimed",
            "claimed_at": claim_now.isoformat(),
            "claim_marker_id": lease.id,
            "claim_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "claim_token_hash": claim_token_hash,
            "claim_token_hash_prefix": claim_token_hash_prefix,
            "frontier_attempt_id": attempt.id,
            "crawl_job_id": crawl_job.id,
        }
        if not _is_sqlalchemy_session(db):
            row_key_json["claim"]["claim_token"] = lease.lease_token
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
            "claim_marker_id": lease.id,
            "claim_token": lease.lease_token,
            "claim_expires_at": lease.expires_at.isoformat() if lease.expires_at else None,
            "claim_token_returned_once": True,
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
        claim_payload = dict(dict(ready_row.row_key_json or {}).get("claim") or {})
        lease = FrontierClaimMarker(
            id=_int_or_default(claim.get("claim_marker_id"), 0) or None,
            url_id=row.url.id,
            url=row.url.original_url,
            lease_token=claim_payload.get("claim_token")
            if isinstance(claim_payload.get("claim_token"), str)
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
                "claim_marker_id": lease.id,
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
            self._finish_ready_queue_claim_marker(lease, status="failed", result=recorded_payload)
            ready_row.crawl_status = "blocked"
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "trial_failed",
                "error_kind": error_kind,
                "claim_marker_id": lease.id,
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
                "claim_marker_id": lease.id,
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
            self._finish_ready_queue_claim_marker(lease, status="failed", result=recorded_payload)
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
                "claim_marker_id": lease.id,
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
                "claim_marker_id": lease.id,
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
            self._finish_ready_queue_claim_marker(lease, status="blocked", result=recorded_payload)
            ready_row.crawl_status = "blocked"
            row_key_json = dict(ready_row.row_key_json or {})
            row_key_json["run_next"] = {
                "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
                "status": "blocked_trial_quota",
                "claim_marker_id": lease.id,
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
                "claim_marker_id": lease.id,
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
            self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
                "claim_marker_id": lease.id,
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
                "claim_marker_id": lease.id,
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
            self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
                "claim_marker_id": lease.id,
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
            "claim_marker_id": lease.id,
            "frontier_attempt_id": attempt.id,
            "execution_latency_ms": execution_latency_ms,
            "limitations": [
                "single_row_ready_queue_execution_only",
                "not_single_sql_dequeue_update",
            ],
        }
        payload.update(frontier_capture_result_evidence.capture_result_evidence(result.result))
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
        self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
            "claim_marker_id": lease.id,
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
            "status_flow_summary": frontier_projection_summary.status_flow_summary(diagnostic_projected),
            "frontier_queue_summary": frontier_projection_summary.frontier_queue_summary(diagnostic_projected),
            "next_eligible_at": frontier_projection_summary.earliest_next_eligible_at(diagnostic_projected),
        }

    def frontier_scope_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        return frontier_scope_profile.scope_profile(
            projected,
            limit=limit,
            truncated=truncated,
        )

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
        return frontier_generate_readiness.readiness_profile(
            projected,
            limit=limit,
            projection_truncated=projection_truncated,
            top_n=top_n,
            min_topic_score=min_topic_score,
            now=datetime.now(UTC),
        )

    def frontier_crawl_trap_pressure_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        return frontier_crawl_trap_pressure.pressure_profile(
            projected,
            limit=limit,
            projection_truncated=projection_truncated,
        )

    def host_pacing_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        projection_truncated = len(projected_sample) > limit
        host_budget_sample = db.query(HostBudgetState).order_by(HostBudgetState.id.desc()).limit(limit + 1).all()
        host_budgets = host_budget_sample[:limit]
        host_budget_truncated = len(host_budget_sample) > limit
        return frontier_host_pacing.pacing_profile(
            projected=projected,
            host_budgets=host_budgets,
            limit=limit,
            projection_truncated=projection_truncated,
            host_budget_truncated=host_budget_truncated,
            now=datetime.now(UTC),
        )

    def frontier_adaptive_refetch_status_profile(
        self,
        db: Session,
        *,
        limit: int = 1000,
        now: datetime | None = None,
    ) -> dict[str, object]:
        frontier_adaptive_refetch.validate_limit(limit)
        now = now or datetime.now(UTC)
        sample_rows = (
            db.query(TopicFrontierState)
            .order_by(TopicFrontierState.id.desc())
            .limit(limit + 1)
            .all()
        )
        rows = sample_rows[:limit]
        sample_truncated = len(sample_rows) > limit
        return frontier_adaptive_refetch.status_profile(
            rows,
            limit=limit,
            sample_truncated=sample_truncated,
            now=now,
            refetch_policy=self._runtime_frontier_strategy.refetch_policy,
        )

    def frontier_ready_queue_claim_marker_health_profile(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> dict[str, object]:
        now = now or datetime.now(UTC)
        sampled_rows = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.crawl_status == "claimed")
            .order_by(FrontierReadyQueue.id.desc())
            .limit(limit + 1)
            .all()
        )
        rows = [row for row in sampled_rows[:limit] if isinstance(row, FrontierReadyQueue)]
        claim_marker_sample_truncated = len(sampled_rows) > limit
        return frontier_claim_marker_health.health_profile(
            rows=rows,
            limit=limit,
            now=now,
            claim_marker_sample_truncated=claim_marker_sample_truncated,
            visibility_timeout_seconds=int(_FRONTIER_LEASE_TTL.total_seconds()),
        )

    def frontier_cardinality_observation_profile(self, db: Session, *, limit: int = 100) -> dict[str, object]:
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        return frontier_cardinality_observation.observation_profile(
            projected,
            limit=limit,
            truncated=truncated,
        )

    def frontier_url_seen_observation_profile(
        self,
        db: Session,
        *,
        limit: int = 100,
        false_positive_rate: float = 0.01,
    ) -> dict[str, object]:
        frontier_url_seen_observation.validate_false_positive_rate(false_positive_rate)
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        return frontier_url_seen_observation.observation_profile(
            projected,
            limit=limit,
            truncated=truncated,
            false_positive_rate=false_positive_rate,
        )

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
        frontier_worker_rebalance.validate_limit(limit)
        projected_sample = self.project_frontier(db, limit=limit + 1, include_suppressed=True)
        projected = projected_sample[:limit]
        truncated = len(projected_sample) > limit
        return frontier_worker_rebalance.rebalance_plan(
            projected,
            limit=limit,
            truncated=truncated,
            current_worker_ids=current_worker_ids,
            next_worker_ids=next_worker_ids,
            current_ring_version=current_ring_version,
            next_ring_version=next_ring_version,
            replica_count=replica_count,
        )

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
        lease = self._claim_ready_queue_marker(chosen, now=now)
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
            self._finish_ready_queue_claim_marker(lease, status="failed", result=recorded_payload)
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
            self._finish_ready_queue_claim_marker(lease, status="failed", result=recorded_payload)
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
            self._finish_ready_queue_claim_marker(lease, status="blocked", result=recorded_payload)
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
            self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
            self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
        payload.update(frontier_capture_result_evidence.capture_result_evidence(result.result))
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
        self._finish_ready_queue_claim_marker(lease, status="completed", result=recorded_payload)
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
            "next_eligible_at": frontier_projection_summary.earliest_next_eligible_at(projected),
            "frontier_queue_summary": frontier_projection_summary.frontier_queue_summary(projected),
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

    def _frontier_attempt_decision_audits(
        self,
        attempts: list[FrontierAttempt],
        *,
        decision_kind: str | None = None,
        limit: int | None = None,
    ) -> list[FrontierDecisionEvidence]:
        rows: list[FrontierDecisionEvidence] = []
        for attempt in attempts:
            result = attempt.result_json if isinstance(getattr(attempt, "result_json", None), dict) else {}
            payload = result.get("frontier_decision_audit")
            if not isinstance(payload, dict):
                continue
            payload_decision_kind = str(payload.get("decision_kind") or "")
            if decision_kind is not None and payload_decision_kind != decision_kind:
                continue
            rows.append(
                FrontierDecisionEvidence(
                    id=getattr(attempt, "id", None),
                    decision_kind=payload_decision_kind or None,
                    status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
                    reason=str(payload.get("reason") or getattr(attempt, "decision_reason", "") or "") or None,
                    selected_url_id=_int_or_default(payload.get("selected_url_id"), 0)
                    or _int_or_default(getattr(attempt, "url_id", None), 0)
                    or None,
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
        lease: FrontierClaimMarker,
        host_budget_state: HostBudgetState,
        now: datetime,
    ) -> FrontierAttempt:
        attempt = FrontierAttempt(
            crawl_job_id=crawl_job.id,
            url_id=item.url.id,
            topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
            claim_marker_id=lease.id,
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
        lease: FrontierClaimMarker | None = None,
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
        attempt.status = status
        attempt.result_json = result
        attempt.error_kind = error_kind
        attempt.error_message = error_message
        attempt.finished_at = datetime.now(UTC)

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
        claim_marker_id = attempt.claim_marker_id
        attempt_id = attempt.id
        url_id = attempt.url_id
        result["frontier_result_commit"] = {
            "profile": "temporal-inspired-frontier-result-commit-v1",
            "commit_key": (
                f"claim-marker:{claim_marker_id if claim_marker_id is not None else 'unknown'}:"
                f"attempt:{attempt_id if attempt_id is not None else 'unknown'}:"
                f"url:{url_id if url_id is not None else 'unknown'}"
            ),
            "idempotency_scope": "claim_marker_attempt_url",
            "url_id": url_id,
            "claim_marker_id": claim_marker_id,
            "frontier_attempt_id": attempt_id,
            "attempt_status": attempt_status,
            "requires_matching_claim_token": True,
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
        lease: FrontierClaimMarker | None,
        attempt_status: str,
    ) -> FrontierResultCommit | None:
        evidence = result.get("frontier_result_commit")
        if not isinstance(evidence, dict):
            return None
        if not self._should_write_frontier_result_commit_ledger(db):
            return None
        claim_marker_id = attempt.claim_marker_id
        attempt_id = attempt.id
        url_id = attempt.url_id
        if claim_marker_id is None or attempt_id is None or url_id is None:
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
                claim_marker_id=claim_marker_id,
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
            claim_marker_id=claim_marker_id,
            frontier_attempt_id=attempt_id,
            url_id=url_id,
            attempt_status=attempt_status,
            commit_status="committed",
            claim_token_hash_prefix=self._claim_token_hash_prefix(lease),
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
        claim_marker_id: int,
        attempt_id: int,
        url_id: int,
        attempt_status: str,
        lease: FrontierClaimMarker | None,
    ) -> FrontierResultCommit | None:
        insert_evidence = dict(evidence)
        insert_evidence["ledger_table"] = "frontier_result_commits"
        insert_evidence["ledger_status"] = "inserted"
        self._mark_frontier_result_commit_ledger_limitations(insert_evidence, atomic_upsert=True)
        statement = (
            pg_insert(FrontierResultCommit)
            .values(
                commit_key=commit_key,
                claim_marker_id=claim_marker_id,
                frontier_attempt_id=attempt_id,
                url_id=url_id,
                attempt_status=attempt_status,
                commit_status="committed",
                claim_token_hash_prefix=self._claim_token_hash_prefix(lease),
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

    def _claim_token_hash_prefix(self, lease: FrontierClaimMarker | None) -> str | None:
        if lease is None:
            return None
        claim_token = getattr(lease, "lease_token", None)
        if claim_token is None:
            return None
        claim_token_hash_prefix = getattr(lease, "claim_token_hash_prefix", None)
        if isinstance(claim_token_hash_prefix, str) and claim_token_hash_prefix:
            return claim_token_hash_prefix
        return _work_queue_claim_token_hash_prefix(str(claim_token))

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
            "source": "manual_reclaim_expired_ready_queue_claims",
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

    def _claim_ready_queue_marker(self, item: RuntimeFrontierItem, *, now: datetime) -> FrontierClaimMarker:
        claim_token = _issue_work_queue_claim_token()
        return FrontierClaimMarker(
            id=secrets.randbits(63) or 1,
            url_id=item.url.id,
            url=item.url.original_url,
            lease_token=claim_token.token,
            claim_token_hash=claim_token.token_hash,
            claim_token_hash_prefix=claim_token.token_hash_prefix,
            status="claimed",
            expires_at=_ready_queue_claim_expires_at(now),
            created_at=now,
        )

    def _finish_ready_queue_claim_marker(
        self,
        lease: FrontierClaimMarker,
        *,
        status: str,
        result: dict[str, object],
    ) -> None:
        lease.status = status
        lease.finished_at = datetime.now(UTC)
        lease.result_json = result

    def renew_ready_queue_claim_marker(
        self,
        db: Session,
        *,
        claim_marker_id: int,
        claim_token: str,
        now: datetime | None = None,
    ) -> FrontierClaimMarker | None:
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
                if claim.get("claim_marker_id") != claim_marker_id or claim.get("status") != "claimed":
                    continue
                token_hash = claim.get("claim_token_hash")
                if not _work_queue_claim_token_matches(
                    claim_token=claim_token,
                    expected_hash=token_hash if isinstance(token_hash, str) else None,
                ):
                    continue
                matching_row = row
                matching_claim = claim
                break
            if matching_row is None or matching_claim is None:
                return None
            expires_at = _ready_queue_claim_expires_at(now)
            matching_claim.update(
                {
                    "claim_expires_at": expires_at.isoformat(),
                    "renewed_at": now.isoformat(),
                    "claim_renewal": {
                        "profile": "bullmq-temporal-inspired-claim-renewal-v1",
                        "source": "manual_renew_ready_queue_claim_marker",
                        "visibility_timeout_seconds": int(_FRONTIER_LEASE_TTL.total_seconds()),
                        "renewed_at": now.isoformat(),
                        "expires_at": expires_at.isoformat(),
                        "requires_matching_claim_token": True,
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
            return FrontierClaimMarker(
                id=claim_marker_id,
                url_id=matching_row.url_id,
                url=None,
                lease_token=None,
                status="claimed",
                expires_at=expires_at,
                result_json={"status": "renewed", "claim_renewal": matching_claim["claim_renewal"]},
                created_at=_parse_optional_datetime(matching_claim.get("claimed_at")),
            )
        return None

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
        frontier_worker_lease_liveness.validate_liveness_profile_inputs(limit=limit, shard_id=shard_id)
        profile_now = now or datetime.now(UTC)
        if profile_now.tzinfo is None:
            profile_now = profile_now.replace(tzinfo=UTC)
        query = db.query(FrontierWorkerLease)
        if shard_id is not None:
            query = query.filter(FrontierWorkerLease.shard_id == shard_id)
        rows = query.order_by(FrontierWorkerLease.expires_at.asc(), FrontierWorkerLease.id.asc()).limit(limit + 1).all()
        sampled_rows = rows[:limit]
        return frontier_worker_lease_liveness.profile(
            sampled_rows,
            limit=limit,
            shard_id=shard_id,
            observed_at=profile_now,
            sample_truncated=len(rows) > limit,
        )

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
        frontier_worker_lease_liveness.validate_alert_thresholds(
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
        liveness_profile = self.frontier_worker_lease_liveness_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            now=now,
        )
        return frontier_worker_lease_liveness.alert_profile(
            liveness_profile,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )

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
        return frontier_worker_lease_liveness.runbook_profile(alert_profile)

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
        return frontier_worker_lease_liveness.prometheus_metrics(runbook_profile)

    def frontier_worker_lease_liveness_prometheus_alert_rules(self) -> dict[str, object]:
        return frontier_worker_lease_liveness.prometheus_alert_rules()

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
        frontier_worker_lease_liveness.validate_webhook_min_status(min_status)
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
        return frontier_worker_lease_liveness.webhook_payload_profile(runbook_profile, min_status=min_status)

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
                "fields": ["worker_id", "worker_lease_generation", "claim_marker_id", "frontier_attempt_id"],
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

    def reclaim_expired_ready_queue_claims(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[FrontierClaimMarker]:
        now = now or datetime.now(UTC)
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
                FrontierClaimMarker(
                    id=_int_or_default(claim.get("claim_marker_id"), 0) or None,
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
        result = {
            "status": "expired",
            "reason": "claim_expired",
            "expired_at": now.isoformat(),
        }
        self._attach_frontier_claim_update(result, attempt_status="expired")
        self._attach_frontier_reclaim_evidence(result, limit=limit)
        for lease in leases:
            lease.status = "expired"
            lease.finished_at = now
            lease.result_json = result
            self._expire_attempts_for_stale_claim_marker(db, lease, result=result, now=now)
            self._requeue_ready_queue_rows_for_stale_claim_marker(db, lease, now=now)
        db.commit()
        return leases

    def _expire_attempts_for_stale_claim_marker(
        self,
        db: Session,
        lease: FrontierClaimMarker,
        *,
        result: dict[str, object],
        now: datetime,
    ) -> None:
        attempts = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.claim_marker_id == lease.id, FrontierAttempt.status == "selected")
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

    def _requeue_ready_queue_rows_for_stale_claim_marker(
        self,
        db: Session,
        lease: FrontierClaimMarker,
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
            if claim.get("claim_marker_id") != lease.id:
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
                "source": "manual_reclaim_expired_ready_queue_claims",
                "claim_marker_id": lease.id,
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
        state.last_policy_update_source = "claim_reclaim"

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
