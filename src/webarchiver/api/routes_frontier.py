from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.db.models import (
    CrawlJob,
    FrontierAttempt,
    FrontierDecisionAudit,
    FrontierLease,
    FrontierLearningEvent,
    FrontierReadyQueue,
    FrontierWorkerLease,
    HostBudgetState,
    TopicFrontierState,
    Url,
)
from webarchiver.domain_stats import current_budget_score
from webarchiver.scheduler.sitemaps import sitemap_refresh_capacity_plan as build_sitemap_refresh_capacity_plan
from webarchiver.scheduler.url_identity import (
    frontier_attempt_retention_plan,
    frontier_cardinality_sketch_plan,
    frontier_checkpoint_recovery_plan,
    frontier_citus_distribution_plan,
    frontier_host_politeness_token_bucket_plan as build_frontier_host_politeness_token_bucket_plan,
    frontier_host_priority_bucket_plan,
    frontier_hot_queue_storage_plan,
    frontier_opic_cash_capacity_plan,
    frontier_ready_bucket_scan_plan,
    frontier_refetch_due_window_plan,
    frontier_topic_velocity_recrawl_plan,
    frontier_exploration_bandit_plan,
    frontier_system_storage_envelope_summary,
    frontier_service_contract_plan as build_frontier_service_contract_plan,
    frontier_state_log_compaction_plan,
    frontier_tiered_seen_filter_plan,
    frontier_url_seen_filter_key as build_frontier_url_seen_filter_key,
    frontier_url_seen_filter_plan,
    frontier_worker_lease_plan as build_frontier_worker_lease_plan,
)

router = APIRouter(prefix="/api/frontier", tags=["frontier"])
service = archive_service
_ACTIVE_FRONTIER_STATUSES = {"queued", "retry", "revisit"}
_STANDARD_FRONTIER_STATUSES = ("queued", "retry", "revisit", "blocked", "suppressed")


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


def _isoformat_or_none(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def _frontier_state_fields(item: object) -> dict[str, object]:
    state = getattr(item, "frontier_state", None)
    persisted_next_eligible_at = getattr(state, "next_eligible_at", None)
    runtime_next_eligible_at = getattr(item, "next_eligible_at", None)
    return {
        "retry_after": _isoformat_or_none(getattr(state, "retry_after", None)),
        "revisit_after": _isoformat_or_none(getattr(state, "revisit_after", None)),
        "next_eligible_at": _isoformat_or_none(runtime_next_eligible_at or persisted_next_eligible_at),
        "last_selected_at": _isoformat_or_none(getattr(state, "last_selected_at", None)),
        "selected_count": getattr(state, "selected_count", 0) if state is not None else 0,
        "success_count": getattr(state, "success_count", 0) if state is not None else 0,
        "failure_count": getattr(state, "failure_count", 0) if state is not None else 0,
    }


def _frontier_status_counts(items: list[object]) -> dict[str, int]:
    counts = {status: 0 for status in _STANDARD_FRONTIER_STATUSES}
    for item in items:
        status = str(getattr(item, "status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return counts


def _is_active_frontier_item(item: object) -> bool:
    hints = getattr(item, "hints", None)
    suppression_hint = getattr(hints, "suppression_hint", None)
    return (
        getattr(item, "status", None) in _ACTIVE_FRONTIER_STATUSES
        and bool(getattr(item, "eligible_by_domain", False))
        and suppression_hint is None
    )


def _is_quota_blocked_frontier_item(item: object) -> bool:
    hints = getattr(item, "hints", None)
    reason_tags = tuple(getattr(hints, "reason_tags", ()) or ())
    return getattr(hints, "suppression_hint", None) == "domain-quota-window" or "domain-quota-window" in reason_tags


def _earliest_next_eligible_at(items: list[object]) -> str | None:
    next_times = [item.next_eligible_at for item in items if getattr(item, "next_eligible_at", None) is not None]
    if not next_times:
        return None
    return min(next_times).isoformat()


@router.get("")
def list_frontier(db: Session = Depends(db_session)) -> dict[str, list]:
    items = service.frontier_runner.project_frontier(db, limit=500, include_suppressed=False)
    return {
        "items": [
            {
                "id": item.frontier_id,
                "url_id": item.url.id,
                "status": item.status,
                "depth": 0,
                "suggested_priority": item.hints.priority_hint,
                "reason": _serialize_reason_tags(item.hints.reason_tags),
                "should_render": item.hints.should_render_hint,
                "suppression_hint": item.hints.suppression_hint,
                "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
                "attempt_count": item.attempt_count,
                "topic_hit_score": getattr(item, "topic_hit_score", 0),
                "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
                "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
                **_frontier_state_fields(item),
            }
            for item in items
        ]
    }


@router.get("/summary")
def frontier_summary(db: Session = Depends(db_session)) -> dict[str, object]:
    items = service.frontier_runner.project_frontier(db, limit=500, include_suppressed=True)
    status_counts = _frontier_status_counts(items)
    return {
        "total_count": len(items),
        "eligible_count": sum(1 for item in items if _is_active_frontier_item(item)),
        "blocked_count": status_counts.get("blocked", 0),
        "suppressed_count": status_counts.get("suppressed", 0),
        "quota_blocked_count": sum(1 for item in items if _is_quota_blocked_frontier_item(item)),
        "next_eligible_at": _earliest_next_eligible_at(items),
        "status_counts": status_counts,
    }


@router.get("/next-decision")
def next_frontier_decision(db: Session = Depends(db_session)) -> dict[str, object]:
    return service.frontier_runner.next_decision(db)


@router.get("/decision-audits")
def frontier_decision_audits(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    if not isinstance(db, Session):
        try:
            legacy_rows = db.query(FrontierDecisionAudit).order_by().limit(50).all()
        except Exception:
            legacy_rows = []
        if legacy_rows:
            return {"items": [_serialize_frontier_decision_audit(row) for row in legacy_rows]}

    rows = db.query(FrontierAttempt).order_by(FrontierAttempt.id.desc()).limit(50).all()
    items: list[dict[str, object]] = []
    for row in rows:
        result = row.result_json if isinstance(row.result_json, dict) else {}
        audit = result.get("frontier_decision_audit")
        if not isinstance(audit, dict):
            continue
        items.append(
            {
                "id": row.id,
                "frontier_attempt_id": row.id,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "decision_kind": audit.get("decision_kind"),
                "status": audit.get("status"),
                "reason": audit.get("reason"),
                "selected_url_id": audit.get("selected_url_id"),
                "selected_status": audit.get("selected_status"),
                "decision": audit.get("decision_json") if isinstance(audit.get("decision_json"), dict) else {},
                "counts": audit.get("counts_json") if isinstance(audit.get("counts_json"), dict) else {},
                "result": audit.get("result_json") if isinstance(audit.get("result_json"), dict) else {},
                "source": "frontier_attempts.result_json.frontier_decision_audit",
            }
        )
    return {"items": items}


def _serialize_frontier_decision_audit(row: object) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "decision_kind": getattr(row, "decision_kind", None),
        "status": getattr(row, "status", None),
        "reason": getattr(row, "reason", None),
        "selected_url_id": getattr(row, "selected_url_id", None),
        "selected_url": getattr(row, "selected_url", None),
        "selected_status": getattr(row, "selected_status", None),
        "decision": getattr(row, "decision_json", None) if isinstance(getattr(row, "decision_json", None), dict) else {},
        "counts": getattr(row, "counts_json", None) if isinstance(getattr(row, "counts_json", None), dict) else {},
        "result": getattr(row, "result_json", None) if isinstance(getattr(row, "result_json", None), dict) else {},
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


def _serialize_frontier_worker_lease(row: FrontierWorkerLease) -> dict[str, object]:
    return {
        "id": row.id,
        "worker_id": row.worker_id,
        "shard_id": row.shard_id,
        "host_partition_id": row.host_partition_id,
        "lease_generation": row.lease_generation,
        "status": row.status,
        "acquired_at": row.acquired_at.isoformat() if row.acquired_at else None,
        "renewed_at": row.renewed_at.isoformat() if row.renewed_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "lease_duration_seconds": row.lease_duration_seconds,
        "heartbeat_interval_seconds": row.heartbeat_interval_seconds,
        "transition_count": row.transition_count,
        "worker_set_hash": row.worker_set_hash,
        "lease": row.lease_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _serialize_crawl_job(row: CrawlJob) -> dict[str, object]:
    return {
        "id": row.id,
        "name": row.name,
        "status": row.status,
        "topic": row.topic,
        "objective": row.objective,
        "frontier_strategy": row.frontier_strategy,
        "scorer_version": row.scorer_version,
        "seed_urls": row.seed_urls_json or [],
        "policy_snapshot": row.policy_snapshot_json,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "paused_at": row.paused_at.isoformat() if row.paused_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "stop_reason": row.stop_reason,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/jobs")
def frontier_jobs(db: Session = Depends(db_session), limit: int = 50) -> dict[str, list[dict[str, object]]]:
    rows = service.frontier_runner.list_crawl_jobs(db, limit=limit)
    return {"items": [_serialize_crawl_job(row) for row in rows]}


@router.post("/jobs")
def create_crawl_job(payload: dict[str, object] = Body(...), db: Session = Depends(db_session)) -> dict[str, object]:
    seed_urls = payload.get("seed_urls") or []
    if not isinstance(seed_urls, list):
        raise HTTPException(status_code=400, detail="seed_urls must be a list")
    row = service.frontier_runner.create_crawl_job(
        db,
        name=str(payload.get("name") or "frontier-job"),
        topic=str(payload["topic"]) if payload.get("topic") is not None else None,
        objective=str(payload["objective"]) if payload.get("objective") is not None else None,
        seed_urls=[str(url) for url in seed_urls],
    )
    return _serialize_crawl_job(row)


@router.post("/jobs/{job_id}/pause")
def pause_crawl_job(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    row = service.frontier_runner.pause_crawl_job(db, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="crawl job not found")
    return _serialize_crawl_job(row)


@router.post("/jobs/{job_id}/resume")
def resume_crawl_job(job_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    row = service.frontier_runner.resume_crawl_job(db, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="crawl job not found")
    return _serialize_crawl_job(row)


@router.post("/jobs/{job_id}/finish")
def finish_crawl_job(
    job_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    row = service.frontier_runner.finish_crawl_job(
        db,
        job_id,
        stop_reason=str(body["stop_reason"]) if body.get("stop_reason") is not None else None,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="crawl job not found")
    return _serialize_crawl_job(row)


@router.get("/leases")
def frontier_leases(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    if isinstance(db, Session):
        rows = (
            db.query(FrontierReadyQueue)
            .filter(FrontierReadyQueue.crawl_status == "claimed")
            .order_by(FrontierReadyQueue.id.desc())
            .limit(50)
            .all()
        )
        return {"items": [_serialize_frontier_ready_queue_claim_as_lease(row) for row in rows]}
    rows = db.query(FrontierLease).order_by().limit(50).all()
    return {"items": [_serialize_frontier_lease(row) for row in rows]}


def _serialize_frontier_ready_queue_claim_as_lease(row: object) -> dict[str, object]:
    row_key_json = getattr(row, "row_key_json", None)
    claim = dict(row_key_json.get("claim") or {}) if isinstance(row_key_json, dict) else {}
    return {
        "id": claim.get("frontier_lease_id"),
        "url_id": getattr(row, "url_id", None),
        "url": None,
        "lease_token": None,
        "status": claim.get("status") or getattr(row, "crawl_status", None),
        "expires_at": claim.get("claim_expires_at"),
        "finished_at": None,
        "result": claim.get("frontier_lease_renewal") if isinstance(claim.get("frontier_lease_renewal"), dict) else {},
        "created_at": claim.get("claimed_at"),
    }


@router.post("/leases/expire-stale")
def expire_stale_frontier_leases(db: Session = Depends(db_session)) -> dict[str, object]:
    rows = service.frontier_runner.expire_stale_leases(db)
    return {"expired_count": len(rows), "items": [_serialize_frontier_lease(row) for row in rows]}


@router.post("/leases/{lease_id}/renew")
def renew_frontier_lease(
    lease_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    lease_token = body.get("lease_token")
    if not isinstance(lease_token, str) or not lease_token:
        raise HTTPException(status_code=400, detail="lease_token is required")
    row = service.frontier_runner.renew_frontier_lease(db, lease_id=lease_id, lease_token=lease_token)
    if row is None:
        raise HTTPException(status_code=404, detail="frontier lease not found")
    return _serialize_frontier_lease(row)


def _serialize_frontier_lease(row: object) -> dict[str, object]:
    return {
        "id": getattr(row, "id", None),
        "url_id": getattr(row, "url_id", None),
        "url": getattr(row, "url", None),
        "lease_token": getattr(row, "lease_token", None),
        "status": getattr(row, "status", None),
        "expires_at": row.expires_at.isoformat() if getattr(row, "expires_at", None) else None,
        "finished_at": row.finished_at.isoformat() if getattr(row, "finished_at", None) else None,
        "result": getattr(row, "result_json", None) if isinstance(getattr(row, "result_json", None), dict) else {},
        "created_at": row.created_at.isoformat() if getattr(row, "created_at", None) else None,
    }


@router.post("/worker-leases/acquire")
def acquire_frontier_worker_lease(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    worker_id = _required_str_body_value(body, "worker_id")
    shard_id = body.get("shard_id")
    if not isinstance(shard_id, int) or isinstance(shard_id, bool):
        raise HTTPException(status_code=400, detail="shard_id is required")
    host_partition_raw = body.get("host_partition_id")
    host_partition_id = host_partition_raw if isinstance(host_partition_raw, int) and not isinstance(host_partition_raw, bool) else None
    worker_set_hash = body.get("worker_set_hash")
    try:
        row = service.frontier_runner.acquire_frontier_worker_lease(
            db,
            worker_id=worker_id,
            shard_id=shard_id,
            host_partition_id=host_partition_id,
            worker_set_hash=str(worker_set_hash) if worker_set_hash is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _serialize_frontier_worker_lease(row)


@router.post("/worker-leases/{shard_id}/renew")
def renew_frontier_worker_lease(
    shard_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    worker_id = _required_str_body_value(body, "worker_id")
    lease_generation = body.get("lease_generation")
    if not isinstance(lease_generation, int) or isinstance(lease_generation, bool):
        raise HTTPException(status_code=400, detail="lease_generation is required")
    try:
        row = service.frontier_runner.renew_frontier_worker_lease(
            db,
            shard_id=shard_id,
            worker_id=worker_id,
            lease_generation=lease_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="frontier worker lease not found or not renewable")
    return _serialize_frontier_worker_lease(row)


@router.get("/worker-leases/liveness-profile")
def frontier_worker_lease_liveness_profile(
    limit: int = 100,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_profile(
            db,
            limit=limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-alert-profile")
def frontier_worker_lease_liveness_alert_profile(
    limit: int = 100,
    shard_id: int | None = None,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_active_warning_threshold: int = 1,
    expired_active_critical_threshold: int = 10,
    oldest_expired_active_age_warning_seconds: int = 300,
    oldest_expired_active_age_critical_seconds: int = 1800,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_alert_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-runbook-profile")
def frontier_worker_lease_liveness_runbook_profile(
    limit: int = 100,
    shard_id: int | None = None,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_active_warning_threshold: int = 1,
    expired_active_critical_threshold: int = 10,
    oldest_expired_active_age_warning_seconds: int = 300,
    oldest_expired_active_age_critical_seconds: int = 1800,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-prometheus-metrics")
def frontier_worker_lease_liveness_prometheus_metrics(
    limit: int = 100,
    shard_id: int | None = None,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_active_warning_threshold: int = 1,
    expired_active_critical_threshold: int = 10,
    oldest_expired_active_age_warning_seconds: int = 300,
    oldest_expired_active_age_critical_seconds: int = 1800,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_prometheus_metrics(
            db,
            limit=limit,
            shard_id=shard_id,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-prometheus-alert-rules")
def frontier_worker_lease_liveness_prometheus_alert_rules() -> dict[str, object]:
    return service.frontier_runner.frontier_worker_lease_liveness_prometheus_alert_rules()


@router.get("/worker-leases/liveness-webhook-payload-profile")
def frontier_worker_lease_liveness_webhook_payload_profile(
    limit: int = 100,
    shard_id: int | None = None,
    min_status: str = "warning",
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_active_warning_threshold: int = 1,
    expired_active_critical_threshold: int = 10,
    oldest_expired_active_age_warning_seconds: int = 300,
    oldest_expired_active_age_critical_seconds: int = 1800,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_webhook_payload_profile(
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
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-notification-enqueue-preview")
def frontier_worker_lease_liveness_notification_enqueue_preview(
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
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_notification_enqueue_preview(
            db,
            target_key=target_key,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-leases/liveness-notifications-enqueue")
def frontier_worker_lease_liveness_notification_enqueue(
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
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_notification_enqueue(
            db,
            target_key=target_key,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            max_attempts=max_attempts,
            expiring_soon_warning_threshold=expiring_soon_warning_threshold,
            expiring_soon_critical_threshold=expiring_soon_critical_threshold,
            expired_active_warning_threshold=expired_active_warning_threshold,
            expired_active_critical_threshold=expired_active_critical_threshold,
            oldest_expired_active_age_warning_seconds=oldest_expired_active_age_warning_seconds,
            oldest_expired_active_age_critical_seconds=oldest_expired_active_age_critical_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-leases/liveness-notification-queue-profile")
def frontier_worker_lease_liveness_notification_queue_profile(
    limit: int = 20,
    target_key: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_notification_queue_profile(
            db,
            limit=limit,
            target_key=target_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-leases/liveness-notification-claim-next")
def claim_next_frontier_worker_lease_liveness_notification(
    worker_id: str,
    target_key: str | None = None,
    visibility_timeout_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.claim_next_frontier_worker_lease_liveness_notification(
            db,
            worker_id=worker_id,
            target_key=target_key,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-leases/liveness-notifications/{notification_id}/delivery-result")
def record_frontier_worker_lease_liveness_notification_delivery_result(
    notification_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    try:
        return service.frontier_runner.record_frontier_worker_lease_liveness_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result=_required_str_body_value(payload, "delivery_result"),
            http_status=_optional_int_body_value(payload, "http_status"),
            error_kind=_optional_str_body_value(payload, "error_kind"),
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
            worker_id=_optional_str_body_value(payload, "worker_id"),
            claim_token=_optional_str_body_value(payload, "claim_token"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-leases/liveness-notification-reclaim-expired")
def reclaim_expired_frontier_worker_lease_liveness_notification_claims(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    limit = _optional_int_like_body_value(payload, "limit")
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    try:
        return service.frontier_runner.reclaim_expired_frontier_worker_lease_liveness_notification_claims(
            db,
            limit=limit if limit is not None else 20,
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-leases/liveness-notification-worker-tick")
def frontier_worker_lease_liveness_notification_worker_tick(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    visibility_timeout_seconds = _optional_int_like_body_value(payload, "visibility_timeout_seconds")
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    dry_run = payload.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise HTTPException(status_code=400, detail="dry_run must be a boolean")
    try:
        return service.frontier_runner.frontier_worker_lease_liveness_notification_worker_tick(
            db,
            worker_id=_required_str_body_value(payload, "worker_id"),
            target_key=_optional_str_body_value(payload, "target_key"),
            visibility_timeout_seconds=visibility_timeout_seconds if visibility_timeout_seconds is not None else 300,
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
            dry_run=dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/worker-tick")
def frontier_worker_tick(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    worker_id = _required_str_body_value(body, "worker_id")
    shard_id = body.get("shard_id")
    worker_lease_generation = body.get("worker_lease_generation")
    if not isinstance(shard_id, int) or isinstance(shard_id, bool):
        raise HTTPException(status_code=400, detail="shard_id is required")
    if not isinstance(worker_lease_generation, int) or isinstance(worker_lease_generation, bool):
        raise HTTPException(status_code=400, detail="worker_lease_generation is required")
    crawl_job_id = _optional_int_like_body_value(body, "crawl_job_id")
    try:
        return service.frontier_runner.frontier_worker_tick(
            db,
            worker_id=worker_id,
            shard_id=shard_id,
            worker_lease_generation=worker_lease_generation,
            crawl_job_id=crawl_job_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_frontier_attempt(row: FrontierAttempt) -> dict[str, object]:
    return {
        "id": row.id,
        "crawl_job_id": row.crawl_job_id,
        "url_id": row.url_id,
        "topic_frontier_state_id": row.topic_frontier_state_id,
        "frontier_lease_id": row.frontier_lease_id,
        "status": row.status,
        "selected_priority": row.selected_priority,
        "selected_topic_score": row.selected_topic_score,
        "selected_uncertainty_score": row.selected_uncertainty_score,
        "selected_frontier_status": row.selected_frontier_status,
        "decision_reason": row.decision_reason,
        "host_budget_snapshot": row.host_budget_snapshot_json,
        "result": row.result_json,
        "error_kind": row.error_kind,
        "error_message": row.error_message,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/attempts")
def frontier_attempts(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(FrontierAttempt).order_by(FrontierAttempt.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_attempt(row) for row in rows]}


@router.post("/attempts/cold-export-manifests")
def record_frontier_attempt_cold_export_manifest(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    cutoff_raw = body.get("cutoff_before")
    if not isinstance(cutoff_raw, str) or not cutoff_raw.strip():
        raise HTTPException(status_code=400, detail="cutoff_before is required")
    try:
        cutoff_before = datetime.fromisoformat(cutoff_raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="cutoff_before must be an ISO datetime") from exc
    limit = body.get("limit", 1000)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise HTTPException(status_code=400, detail="limit must be an integer")
    partition_key = body.get("partition_key")
    try:
        return service.frontier_runner.record_frontier_attempt_cold_export_manifest(
            db,
            cutoff_before=cutoff_before,
            limit=limit,
            partition_key=str(partition_key) if partition_key is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/cold-export-artifacts")
def export_frontier_attempt_cold_export_artifact(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    manifest_id_raw = body.get("manifest_id")
    export_key_raw = body.get("export_key")
    manifest_id: int | None = None
    if manifest_id_raw is not None:
        if not isinstance(manifest_id_raw, int) or isinstance(manifest_id_raw, bool):
            raise HTTPException(status_code=400, detail="manifest_id must be an integer")
        manifest_id = manifest_id_raw
    export_key = str(export_key_raw).strip() if export_key_raw is not None else None
    try:
        return service.frontier_runner.export_frontier_attempt_cold_export_artifact(
            db,
            manifest_id=manifest_id,
            export_key=export_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/full-fidelity-cold-export-artifacts")
def export_frontier_attempt_full_fidelity_cold_export_artifact(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    manifest_id = body.get("manifest_id")
    export_key = body.get("export_key")
    if manifest_id is not None and (not isinstance(manifest_id, int) or isinstance(manifest_id, bool)):
        raise HTTPException(status_code=400, detail="manifest_id must be an integer")
    if export_key is not None and not isinstance(export_key, str):
        raise HTTPException(status_code=400, detail="export_key must be a string")
    try:
        return service.frontier_runner.export_frontier_attempt_full_fidelity_cold_export_artifact(
            db,
            manifest_id=manifest_id,
            export_key=export_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempts/cold-export-artifact-fixity-profile")
def frontier_attempt_cold_export_artifact_fixity_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_attempt_cold_export_artifact_fixity_profile(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/cold-export-artifact-fixity-records")
def record_frontier_attempt_cold_export_artifact_fixity(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    limit = body.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise HTTPException(status_code=400, detail="limit must be an integer")
    try:
        return service.frontier_runner.record_frontier_attempt_cold_export_artifact_fixity(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempts/hot-row-delete-candidate-profile")
def frontier_attempt_hot_row_delete_candidate_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_attempt_hot_row_delete_candidate_profile(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/hot-row-delete-candidate-records")
def record_frontier_attempt_hot_row_delete_candidates(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    limit = body.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise HTTPException(status_code=400, detail="limit must be an integer")
    try:
        return service.frontier_runner.record_frontier_attempt_hot_row_delete_candidates(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/hot-row-deletes")
def execute_frontier_attempt_hot_row_deletes(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    limit = body.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise HTTPException(status_code=400, detail="limit must be an integer")
    try:
        return service.frontier_runner.execute_frontier_attempt_hot_row_deletes(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempts/cold-restore-verification-profile")
def frontier_attempt_cold_restore_verification_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_attempt_cold_restore_verification_profile(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempts/full-fidelity-cold-restore-verification-profile")
def frontier_attempt_full_fidelity_cold_restore_verification_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_attempt_full_fidelity_cold_restore_verification_profile(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attempts/full-fidelity-restores")
def restore_frontier_attempts_from_full_fidelity_cold_export(
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    limit = body.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise HTTPException(status_code=400, detail="limit must be an integer")
    try:
        return service.frontier_runner.restore_frontier_attempts_from_full_fidelity_cold_export(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempts/cold-restore-plan")
def frontier_attempt_cold_restore_plan(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_attempt_cold_restore_plan(
            db,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_host_budget_state(row: HostBudgetState) -> dict[str, object]:
    return {
        "id": row.id,
        "apex_domain_id": row.apex_domain_id,
        "host_key": row.host_key,
        "status": row.status,
        "cooldown_until": row.cooldown_until.isoformat() if row.cooldown_until else None,
        "recent_success_count": row.recent_success_count,
        "recent_failure_count": row.recent_failure_count,
        "crawl_count": row.crawl_count,
        "in_flight_count": row.in_flight_count,
        "allowed_concurrency": row.allowed_concurrency,
        "rolling_latency_ms": row.rolling_latency_ms,
        "rolling_yield_score": row.rolling_yield_score,
        "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
        "last_failure_at": row.last_failure_at.isoformat() if row.last_failure_at else None,
        "last_policy_update_source": row.last_policy_update_source,
        "metadata": row.metadata_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("/host-budgets")
def frontier_host_budgets(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(HostBudgetState).order_by(HostBudgetState.id.desc()).limit(50).all()
    return {"items": [_serialize_host_budget_state(row) for row in rows]}


@router.get("/host-pacing-profile")
def frontier_host_pacing_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    return service.frontier_runner.host_pacing_profile(db, limit=limit)


@router.get("/scope-profile")
def frontier_scope_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    return service.frontier_runner.frontier_scope_profile(db, limit=limit)


@router.get("/crawl-trap-pressure-profile")
def frontier_crawl_trap_pressure_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    return service.frontier_runner.frontier_crawl_trap_pressure_profile(db, limit=limit)


@router.get("/generate-readiness-profile")
def frontier_generate_readiness_profile(
    limit: int = 100,
    top_n: int = 25,
    min_topic_score: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_generate_readiness_profile(
            db,
            limit=limit,
            top_n=top_n,
            min_topic_score=min_topic_score,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/lease-health-profile")
def frontier_lease_health_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    return service.frontier_runner.frontier_lease_health_profile(db, limit=limit)


@router.get("/adaptive-refetch-status-profile")
def frontier_adaptive_refetch_status_profile(
    limit: int = 1000,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_adaptive_refetch_status_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/cardinality-observation-profile")
def frontier_cardinality_observation_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    return service.frontier_runner.frontier_cardinality_observation_profile(db, limit=limit)


@router.get("/seen-filter-observation-profile")
def frontier_url_seen_observation_profile(
    limit: int = 100,
    false_positive_rate: float = 0.01,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 500")
    try:
        return service.frontier_runner.frontier_url_seen_observation_profile(
            db,
            limit=limit,
            false_positive_rate=false_positive_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-rebalance-plan")
def frontier_worker_rebalance_plan(
    current_worker_ids: str,
    next_worker_ids: str,
    current_ring_version: str = "current",
    next_ring_version: str = "next",
    replica_count: int = 1,
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_worker_rebalance_plan(
            db,
            limit=limit,
            current_worker_ids=_parse_worker_ids(current_worker_ids) or [],
            next_worker_ids=_parse_worker_ids(next_worker_ids) or [],
            current_ring_version=current_ring_version,
            next_ring_version=next_ring_version,
            replica_count=replica_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_optional_datetime(value: object) -> datetime | None:
    if value in (None, "", "none"):
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="cooldown_until must be an ISO datetime string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="cooldown_until must be an ISO datetime string") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


@router.post("/host-budgets/{budget_id}/policy")
def update_host_budget_policy(
    budget_id: int,
    payload: dict[str, object] = Body(...),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    row = db.query(HostBudgetState).filter(HostBudgetState.id == budget_id).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="host budget not found")
    if "allowed_concurrency" in payload:
        try:
            allowed_concurrency = int(payload["allowed_concurrency"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="allowed_concurrency must be an integer") from exc
        if allowed_concurrency < 1:
            raise HTTPException(status_code=400, detail="allowed_concurrency must be >= 1")
        row.allowed_concurrency = allowed_concurrency
    if "status" in payload:
        status = str(payload["status"]).strip().lower()
        if status not in {"active", "paused", "banned"}:
            raise HTTPException(status_code=400, detail="status must be active, paused, or banned")
        row.status = status
    if "cooldown_until" in payload:
        row.cooldown_until = _parse_optional_datetime(payload.get("cooldown_until"))
    row.last_policy_update_source = "operator"
    db.commit()
    return _serialize_host_budget_state(row)


@router.get("/strategy-versions")
def frontier_strategy_versions(db: Session = Depends(db_session), limit: int = 50) -> dict[str, list[dict[str, object]]]:
    return {"items": service.frontier_runner.list_frontier_strategy_versions(db, limit=limit)}


@router.post("/strategy-versions")
def create_frontier_strategy_version(
    payload: dict[str, object] = Body(default_factory=dict),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    descriptor = body.get("descriptor", body.get("descriptor_json", {}))
    metadata = body.get("metadata", body.get("metadata_json", {}))
    try:
        return service.frontier_runner.create_frontier_strategy_version(
            db,
            name=str(body.get("name", "")),
            version=str(body.get("version", "")),
            descriptor_json=descriptor if isinstance(descriptor, dict) else descriptor,
            created_by=str(body["created_by"]) if body.get("created_by") is not None else None,
            metadata_json=metadata if isinstance(metadata, dict) else {},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/strategy-scorecard")
def frontier_strategy_scorecard(
    payload: dict[str, object] = Body(default_factory=dict),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    descriptor = body.get("descriptor", body.get("descriptor_json", {}))
    try:
        return service.frontier_runner.evaluate_frontier_strategy_scorecard(
            db,
            descriptor_json=descriptor if isinstance(descriptor, dict) else descriptor,
            name=str(body.get("name") or "single-topic-best-first"),
            version=str(body.get("version") or "single-topic-best-first-v1"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/strategy-comparison")
def frontier_strategy_comparison(
    payload: dict[str, object] = Body(default_factory=dict),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    candidates = body.get("candidates")
    try:
        return service.frontier_runner.compare_frontier_strategy_scorecards(
            db,
            candidates=candidates if isinstance(candidates, list) else [],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/strategy-versions/{strategy_version_id}/activate")
def activate_frontier_strategy_version(
    strategy_version_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    try:
        row = service.frontier_runner.activate_frontier_strategy_version(
            db,
            strategy_version_id=strategy_version_id,
            reviewer=str(body["reviewer"]) if body.get("reviewer") is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="frontier strategy version not found")
    return row


def _serialize_frontier_learning_event(row: FrontierLearningEvent) -> dict[str, object]:
    return {
        "id": row.id,
        "event_type": row.event_type,
        "source": row.source,
        "reviewed": row.reviewed,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "reviewer": row.reviewer,
        "review_status": row.review_status,
        "review_note": row.review_note,
        "url_id": row.url_id,
        "topic_frontier_state_id": row.topic_frontier_state_id,
        "frontier_attempt_id": row.frontier_attempt_id,
        "crawl_job_id": row.crawl_job_id,
        "host_budget_state_id": row.host_budget_state_id,
        "scorer_version": row.scorer_version,
        "policy_version": row.policy_version,
        "effective_at": row.effective_at.isoformat() if row.effective_at else None,
        "supersedes_event_id": row.supersedes_event_id,
        "relates_to_event_id": row.relates_to_event_id,
        "before": row.before_json,
        "after": row.after_json,
        "evidence": row.evidence_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/learning-events")
def frontier_learning_events(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(FrontierLearningEvent).order_by(FrontierLearningEvent.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_learning_event(row) for row in rows]}


@router.get("/topic-calibration-drift-profile")
def frontier_topic_calibration_drift_profile(
    limit: int = 500,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return service.frontier_runner.topic_calibration_drift_profile(db, limit=limit)


@router.get("/seen-filter-plan")
def url_seen_filter_plan(
    expected_url_count: int = 1_000_000_000,
    false_positive_rate: float = 0.01,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_url_seen_filter_plan(
            expected_url_count=expected_url_count,
            false_positive_rate=false_positive_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tiered-seen-filter-plan")
def url_tiered_seen_filter_plan(
    expected_url_count: int = 1_000_000_000,
    hot_mutable_url_count: int = 50_000_000,
    false_positive_rate: float = 0.01,
    shard_count: int = 1024,
    sealed_segment_count: int = 256,
) -> dict[str, object]:
    try:
        return frontier_tiered_seen_filter_plan(
            expected_url_count=expected_url_count,
            hot_mutable_url_count=hot_mutable_url_count,
            false_positive_rate=false_positive_rate,
            shard_count=shard_count,
            sealed_segment_count=sealed_segment_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/seen-filter-key")
def frontier_url_seen_filter_key(url: str, shard_count: int = 1024) -> dict[str, object]:
    try:
        return build_frontier_url_seen_filter_key(url, shard_count=shard_count)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/cardinality-sketch-plan")
def url_cardinality_sketch_plan(
    expected_url_count: int = 1_000_000_000,
    relative_standard_error: float = 0.01,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_cardinality_sketch_plan(
            expected_url_count=expected_url_count,
            relative_standard_error=relative_standard_error,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/hot-queue-storage-plan")
def url_hot_queue_storage_plan(
    expected_active_url_count: int = 1_000_000_000,
    expected_attempt_count: int = 1_000_000_000_000,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_hot_queue_storage_plan(
            expected_active_url_count=expected_active_url_count,
            expected_attempt_count=expected_attempt_count,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/citus-distribution-plan")
def url_citus_distribution_plan(
    expected_url_count: int = 1_000_000_000,
    expected_attempt_count: int = 100_000_000_000,
    shard_count: int = 1024,
    worker_count: int = 32,
) -> dict[str, object]:
    try:
        return frontier_citus_distribution_plan(
            expected_url_count=expected_url_count,
            expected_attempt_count=expected_attempt_count,
            shard_count=shard_count,
            worker_count=worker_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-bucket-scan-plan")
def url_ready_bucket_scan_plan(
    expected_active_url_count: int = 1_000_000_000,
    ready_window_seconds: int = 86_400,
    ready_bucket_seconds: int = 300,
    shard_count: int = 1024,
    target_page_size: int = 1000,
) -> dict[str, object]:
    try:
        return frontier_ready_bucket_scan_plan(
            expected_active_url_count=expected_active_url_count,
            ready_window_seconds=ready_window_seconds,
            ready_bucket_seconds=ready_bucket_seconds,
            shard_count=shard_count,
            target_page_size=target_page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/refetch-due-window-plan")
def url_refetch_due_window_plan(
    expected_revisit_url_count: int = 1_000_000_000,
    due_window_seconds: int = 86_400,
    average_refetch_interval_seconds: int = 604_800,
    ready_bucket_seconds: int = 300,
    shard_count: int = 1024,
    average_due_row_bytes: int = 128,
    target_page_size: int = 1000,
    expected_changed_rate: float = 0.2,
) -> dict[str, object]:
    try:
        return frontier_refetch_due_window_plan(
            expected_revisit_url_count=expected_revisit_url_count,
            due_window_seconds=due_window_seconds,
            average_refetch_interval_seconds=average_refetch_interval_seconds,
            ready_bucket_seconds=ready_bucket_seconds,
            shard_count=shard_count,
            average_due_row_bytes=average_due_row_bytes,
            target_page_size=target_page_size,
            expected_changed_rate=expected_changed_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/topic-velocity-recrawl-plan")
def url_topic_velocity_recrawl_plan(
    expected_topic_site_pair_count: int = 10_000_000,
    velocity_observation_window_hours: int = 168,
    high_band_fraction: float = 0.05,
    medium_band_fraction: float = 0.20,
    low_band_fraction: float = 0.50,
    high_band_interval_hours: int = 1,
    medium_band_interval_hours: int = 6,
    low_band_interval_hours: int = 24,
    stale_band_interval_hours: int = 168,
    recrawl_decision_row_bytes: int = 128,
    velocity_history_row_bytes: int = 64,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_topic_velocity_recrawl_plan(
            expected_topic_site_pair_count=expected_topic_site_pair_count,
            velocity_observation_window_hours=velocity_observation_window_hours,
            high_band_fraction=high_band_fraction,
            medium_band_fraction=medium_band_fraction,
            low_band_fraction=low_band_fraction,
            high_band_interval_hours=high_band_interval_hours,
            medium_band_interval_hours=medium_band_interval_hours,
            low_band_interval_hours=low_band_interval_hours,
            stale_band_interval_hours=stale_band_interval_hours,
            recrawl_decision_row_bytes=recrawl_decision_row_bytes,
            velocity_history_row_bytes=velocity_history_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/exploration-bandit-plan")
def url_exploration_bandit_plan(
    expected_frontier_decision_count_per_day: int = 1_000_000_000,
    exploration_arm_count: int = 6,
    initial_exploration_rate: float = 0.20,
    exploration_rate_decay_per_week: float = 0.95,
    exploration_window_weeks: int = 52,
    logged_bandit_row_bytes: int = 96,
    arm_reward_history_row_bytes: int = 64,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_exploration_bandit_plan(
            expected_frontier_decision_count_per_day=expected_frontier_decision_count_per_day,
            exploration_arm_count=exploration_arm_count,
            initial_exploration_rate=initial_exploration_rate,
            exploration_rate_decay_per_week=exploration_rate_decay_per_week,
            exploration_window_weeks=exploration_window_weeks,
            logged_bandit_row_bytes=logged_bandit_row_bytes,
            arm_reward_history_row_bytes=arm_reward_history_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/system-storage-envelope-summary")
def url_frontier_system_storage_envelope_summary(
    expected_url_count: int = 1_000_000_000,
    expected_arc_count: int = 100_000_000_000,
    expected_topic_site_pair_count: int = 10_000_000,
    expected_frontier_decision_count_per_day: int = 1_000_000_000,
    expected_topic_frontier_state_row_bytes: int = 256,
    expected_frontier_ready_queue_row_bytes: int = 192,
    naive_arc_row_bytes: int = 64,
    varint_arc_bytes: int = 6,
    webgraph_arc_bits: int = 4,
    vertex_index_row_bytes: int = 16,
    topic_velocity_history_row_bytes: int = 64,
    logged_bandit_row_bytes: int = 96,
    arm_reward_history_row_bytes: int = 64,
    bandit_arm_count: int = 6,
    bandit_window_days: int = 7,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_system_storage_envelope_summary(
            expected_url_count=expected_url_count,
            expected_arc_count=expected_arc_count,
            expected_topic_site_pair_count=expected_topic_site_pair_count,
            expected_frontier_decision_count_per_day=expected_frontier_decision_count_per_day,
            expected_topic_frontier_state_row_bytes=expected_topic_frontier_state_row_bytes,
            expected_frontier_ready_queue_row_bytes=expected_frontier_ready_queue_row_bytes,
            naive_arc_row_bytes=naive_arc_row_bytes,
            varint_arc_bytes=varint_arc_bytes,
            webgraph_arc_bits=webgraph_arc_bits,
            vertex_index_row_bytes=vertex_index_row_bytes,
            topic_velocity_history_row_bytes=topic_velocity_history_row_bytes,
            logged_bandit_row_bytes=logged_bandit_row_bytes,
            arm_reward_history_row_bytes=arm_reward_history_row_bytes,
            bandit_arm_count=bandit_arm_count,
            bandit_window_days=bandit_window_days,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/sitemap-refresh-capacity-plan")
def sitemap_refresh_capacity_plan(
    expected_site_count: int = 10_000_000,
    average_root_sitemap_refs_per_site: float = 2.0,
    average_child_sitemaps_per_index: float = 8.0,
    average_url_entries_per_sitemap: int = 5_000,
    refresh_interval_seconds: int = 86_400,
    average_sitemap_fetch_bytes: int = 65_536,
    average_refresh_row_bytes: int = 192,
    shard_count: int = 4096,
    max_index_depth: int = 2,
) -> dict[str, object]:
    try:
        return build_sitemap_refresh_capacity_plan(
            expected_site_count=expected_site_count,
            average_root_sitemap_refs_per_site=average_root_sitemap_refs_per_site,
            average_child_sitemaps_per_index=average_child_sitemaps_per_index,
            average_url_entries_per_sitemap=average_url_entries_per_sitemap,
            refresh_interval_seconds=refresh_interval_seconds,
            average_sitemap_fetch_bytes=average_sitemap_fetch_bytes,
            average_refresh_row_bytes=average_refresh_row_bytes,
            shard_count=shard_count,
            max_index_depth=max_index_depth,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/opic-cash-capacity-plan")
def url_opic_cash_capacity_plan(
    expected_url_count: int = 1_000_000_000,
    expected_fetches_per_day: int = 100_000_000,
    average_outlinks_per_fetch: int = 40,
    average_cash_state_row_bytes: int = 96,
    average_propagation_event_row_bytes: int = 64,
    propagation_event_retention_days: int = 3,
    cash_priority_bucket_count: int = 64,
    shard_count: int = 4096,
    target_updates_per_second_per_shard: int = 500,
) -> dict[str, object]:
    try:
        return frontier_opic_cash_capacity_plan(
            expected_url_count=expected_url_count,
            expected_fetches_per_day=expected_fetches_per_day,
            average_outlinks_per_fetch=average_outlinks_per_fetch,
            average_cash_state_row_bytes=average_cash_state_row_bytes,
            average_propagation_event_row_bytes=average_propagation_event_row_bytes,
            propagation_event_retention_days=propagation_event_retention_days,
            cash_priority_bucket_count=cash_priority_bucket_count,
            shard_count=shard_count,
            target_updates_per_second_per_shard=target_updates_per_second_per_shard,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/host-priority-bucket-plan")
def host_priority_bucket_plan(
    expected_host_count: int = 10_000_000,
    topic_bucket_count: int = 16,
    priority_bucket_count: int = 20,
    active_bucket_fraction: float = 0.25,
    average_bucket_row_bytes: int = 128,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return frontier_host_priority_bucket_plan(
            expected_host_count=expected_host_count,
            topic_bucket_count=topic_bucket_count,
            priority_bucket_count=priority_bucket_count,
            active_bucket_fraction=active_bucket_fraction,
            average_bucket_row_bytes=average_bucket_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/host-politeness-token-bucket-plan")
def host_politeness_token_bucket_plan(
    expected_active_host_count: int = 10_000_000,
    expected_fetches_per_second: int = 1_000_000,
    target_concurrency_per_host: float = 1.0,
    minimum_delay_ms: int = 1000,
    average_latency_ms: int = 1000,
    max_tokens_per_host: int = 4,
    average_state_row_bytes: int = 160,
    shard_count: int = 4096,
    refill_interval_seconds: int = 60,
) -> dict[str, object]:
    try:
        return build_frontier_host_politeness_token_bucket_plan(
            expected_active_host_count=expected_active_host_count,
            expected_fetches_per_second=expected_fetches_per_second,
            target_concurrency_per_host=target_concurrency_per_host,
            minimum_delay_ms=minimum_delay_ms,
            average_latency_ms=average_latency_ms,
            max_tokens_per_host=max_tokens_per_host,
            average_state_row_bytes=average_state_row_bytes,
            shard_count=shard_count,
            refill_interval_seconds=refill_interval_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/worker-lease-plan")
def frontier_worker_lease_plan(
    worker_count: int = 200,
    shard_count: int = 1024,
    host_partition_count: int = 8192,
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
) -> dict[str, object]:
    try:
        return build_frontier_worker_lease_plan(
            worker_count=worker_count,
            shard_count=shard_count,
            host_partition_count=host_partition_count,
            lease_duration_seconds=lease_duration_seconds,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/service-contract-plan")
def frontier_service_contract_plan(
    expected_fetches_per_second: int = 1_000_000,
    worker_count: int = 2000,
    get_urls_batch_size: int = 100,
    average_discovered_urls_per_fetch: int = 20,
    average_get_url_entry_bytes: int = 160,
    average_set_url_event_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return build_frontier_service_contract_plan(
            expected_fetches_per_second=expected_fetches_per_second,
            worker_count=worker_count,
            get_urls_batch_size=get_urls_batch_size,
            average_discovered_urls_per_fetch=average_discovered_urls_per_fetch,
            average_get_url_entry_bytes=average_get_url_entry_bytes,
            average_set_url_event_bytes=average_set_url_event_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/attempt-retention-plan")
def url_attempt_retention_plan(
    expected_attempt_count: int = 1_000_000_000_000,
    retention_horizon_days: int = 365,
    hot_retention_days: int = 14,
    shard_count: int = 1024,
    audit_sample_rate: float = 0.001,
) -> dict[str, object]:
    try:
        return frontier_attempt_retention_plan(
            expected_attempt_count=expected_attempt_count,
            retention_horizon_days=retention_horizon_days,
            hot_retention_days=hot_retention_days,
            shard_count=shard_count,
            audit_sample_rate=audit_sample_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/state-log-compaction-plan")
def url_state_log_compaction_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    expected_state_update_count: int = 100_000_000_000,
    uncompacted_head_fraction: float = 0.02,
    tombstone_fraction: float = 0.05,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_state_log_compaction_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            expected_state_update_count=expected_state_update_count,
            uncompacted_head_fraction=uncompacted_head_fraction,
            tombstone_fraction=tombstone_fraction,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/checkpoint-recovery-plan")
def url_checkpoint_recovery_plan(
    expected_frontier_url_count: int = 1_000_000_000,
    expected_state_update_rate_per_second: int = 1_000_000,
    checkpoint_interval_seconds: int = 60,
    recovery_replay_seconds: int = 300,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return frontier_checkpoint_recovery_plan(
            expected_frontier_url_count=expected_frontier_url_count,
            expected_state_update_rate_per_second=expected_state_update_rate_per_second,
            checkpoint_interval_seconds=checkpoint_interval_seconds,
            recovery_replay_seconds=recovery_replay_seconds,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/sync")
def frontier_ready_queue_sync(
    limit: int = 500,
    partition_count: int = 1024,
    ready_bucket_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if limit < 1 or limit > 5000:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 5000")
    try:
        return service.frontier_runner.sync_frontier_ready_queue(
            db,
            limit=limit,
            partition_count=partition_count,
            ready_bucket_seconds=ready_bucket_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/claim-preview")
def frontier_ready_queue_claim_preview(
    limit: int = 100,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_claim_preview(
            db,
            limit=limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-profile")
def frontier_ready_queue_lag_profile(
    limit: int = 1000,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_profile(
            db,
            limit=limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-alert-profile")
def frontier_ready_queue_lag_alert_profile(
    limit: int = 1000,
    shard_id: int | None = None,
    ready_row_sample_count_warning_threshold: int = 1,
    ready_row_sample_count_critical_threshold: int = 10_000,
    oldest_ready_lag_warning_seconds: int = 300,
    oldest_ready_lag_critical_seconds: int = 1800,
    ready_row_sample_truncated_warning_threshold: int = 1,
    ready_row_sample_truncated_critical_threshold: int = 1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_alert_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-runbook-profile")
def frontier_ready_queue_lag_runbook_profile(
    limit: int = 1000,
    shard_id: int | None = None,
    ready_row_sample_count_warning_threshold: int = 1,
    ready_row_sample_count_critical_threshold: int = 10_000,
    oldest_ready_lag_warning_seconds: int = 300,
    oldest_ready_lag_critical_seconds: int = 1800,
    ready_row_sample_truncated_warning_threshold: int = 1,
    ready_row_sample_truncated_critical_threshold: int = 1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_runbook_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-prometheus-metrics")
def frontier_ready_queue_lag_prometheus_metrics(
    limit: int = 1000,
    shard_id: int | None = None,
    ready_row_sample_count_warning_threshold: int = 1,
    ready_row_sample_count_critical_threshold: int = 10_000,
    oldest_ready_lag_warning_seconds: int = 300,
    oldest_ready_lag_critical_seconds: int = 1800,
    ready_row_sample_truncated_warning_threshold: int = 1,
    ready_row_sample_truncated_critical_threshold: int = 1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_prometheus_metrics(
            db,
            limit=limit,
            shard_id=shard_id,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-prometheus-alert-rules")
def frontier_ready_queue_lag_prometheus_alert_rules() -> dict[str, object]:
    return service.frontier_runner.frontier_ready_queue_lag_prometheus_alert_rules()


@router.get("/ready-queue/lag-webhook-payload-profile")
def frontier_ready_queue_lag_webhook_payload_profile(
    limit: int = 1000,
    shard_id: int | None = None,
    min_status: str = "warning",
    ready_row_sample_count_warning_threshold: int = 1,
    ready_row_sample_count_critical_threshold: int = 10_000,
    oldest_ready_lag_warning_seconds: int = 300,
    oldest_ready_lag_critical_seconds: int = 1800,
    ready_row_sample_truncated_warning_threshold: int = 1,
    ready_row_sample_truncated_critical_threshold: int = 1,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_webhook_payload_profile(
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
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-notification-enqueue-preview")
def frontier_ready_queue_lag_notification_enqueue_preview(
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
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_notification_enqueue_preview(
            db,
            target_key=target_key,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/lag-notifications-enqueue")
def frontier_ready_queue_lag_notification_enqueue(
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
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_notification_enqueue(
            db,
            target_key=target_key,
            limit=limit,
            shard_id=shard_id,
            min_status=min_status,
            max_attempts=max_attempts,
            ready_row_sample_count_warning_threshold=ready_row_sample_count_warning_threshold,
            ready_row_sample_count_critical_threshold=ready_row_sample_count_critical_threshold,
            oldest_ready_lag_warning_seconds=oldest_ready_lag_warning_seconds,
            oldest_ready_lag_critical_seconds=oldest_ready_lag_critical_seconds,
            ready_row_sample_truncated_warning_threshold=ready_row_sample_truncated_warning_threshold,
            ready_row_sample_truncated_critical_threshold=ready_row_sample_truncated_critical_threshold,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/lag-notification-queue-profile")
def frontier_ready_queue_lag_notification_queue_profile(
    limit: int = 20,
    target_key: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_lag_notification_queue_profile(
            db,
            limit=limit,
            target_key=target_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/lag-notification-claim-next")
def claim_next_frontier_ready_queue_lag_notification(
    worker_id: str,
    target_key: str | None = None,
    visibility_timeout_seconds: int = 300,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.claim_next_frontier_ready_queue_lag_notification(
            db,
            worker_id=worker_id,
            target_key=target_key,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/lag-notifications/{notification_id}/delivery-result")
def record_frontier_ready_queue_lag_notification_delivery_result(
    notification_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    try:
        return service.frontier_runner.record_frontier_ready_queue_lag_notification_delivery_result(
            db,
            notification_id=notification_id,
            delivery_result=_required_str_body_value(payload, "delivery_result"),
            http_status=_optional_int_body_value(payload, "http_status"),
            error_kind=_optional_str_body_value(payload, "error_kind"),
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
            worker_id=_optional_str_body_value(payload, "worker_id"),
            claim_token=_optional_str_body_value(payload, "claim_token"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/lag-notification-reclaim-expired")
def reclaim_expired_frontier_ready_queue_lag_notification_claims(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    limit = _optional_int_like_body_value(payload, "limit")
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    try:
        return service.frontier_runner.reclaim_expired_frontier_ready_queue_lag_notification_claims(
            db,
            limit=limit if limit is not None else 20,
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/lag-notification-worker-tick")
def frontier_ready_queue_lag_notification_worker_tick(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    visibility_timeout_seconds = _optional_int_like_body_value(payload, "visibility_timeout_seconds")
    retry_delay_seconds = _optional_int_like_body_value(payload, "retry_delay_seconds")
    dry_run = payload.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise HTTPException(status_code=400, detail="dry_run must be a boolean")
    try:
        return service.frontier_runner.frontier_ready_queue_lag_notification_worker_tick(
            db,
            worker_id=_required_str_body_value(payload, "worker_id"),
            target_key=_optional_str_body_value(payload, "target_key"),
            visibility_timeout_seconds=visibility_timeout_seconds if visibility_timeout_seconds is not None else 300,
            retry_delay_seconds=retry_delay_seconds if retry_delay_seconds is not None else 300,
            dry_run=dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/claim-pressure-profile")
def frontier_ready_queue_claim_pressure_profile(
    limit: int = 100,
    shard_id: int | None = None,
    worker_id: str | None = None,
    worker_lease_generation: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    normalized_worker_id = worker_id.strip() if isinstance(worker_id, str) else None
    _validate_worker_claim_body_values(
        worker_id=normalized_worker_id,
        worker_lease_generation=worker_lease_generation,
    )
    try:
        return service.frontier_runner.frontier_ready_queue_claim_pressure_profile(
            db,
            limit=limit,
            shard_id=shard_id,
            worker_id=normalized_worker_id,
            worker_lease_generation=worker_lease_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/single-sql-claim-plan")
def frontier_ready_queue_single_sql_claim_plan(
    expected_ready_row_count: int = 50_000_000,
    expected_claims_per_second: int = 100_000,
    visibility_timeout_seconds: int = 300,
    average_claim_row_bytes: int = 256,
    shard_count: int = 4096,
    worker_count: int = 512,
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_single_sql_claim_plan(
            expected_ready_row_count=expected_ready_row_count,
            expected_claims_per_second=expected_claims_per_second,
            visibility_timeout_seconds=visibility_timeout_seconds,
            average_claim_row_bytes=average_claim_row_bytes,
            shard_count=shard_count,
            worker_count=worker_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ready-queue/worker-commit-profile")
def frontier_ready_queue_worker_commit_profile(
    limit: int = 100,
    attempt_limit: int = 100,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_ready_queue_worker_commit_profile(
            db,
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/checkpoint-recovery-readiness-profile")
def frontier_checkpoint_recovery_readiness_profile(
    limit: int = 100,
    attempt_limit: int = 100,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.frontier_checkpoint_recovery_readiness_profile(
            db,
            limit=limit,
            attempt_limit=attempt_limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/reconcile")
def frontier_ready_queue_reconcile(
    limit: int = 1000,
    shard_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return service.frontier_runner.reconcile_frontier_ready_queue(
            db,
            limit=limit,
            shard_id=shard_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/claim-next")
def frontier_ready_queue_claim_next(
    limit: int = 100,
    shard_id: int | None = None,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    crawl_job_id = _optional_int_like_body_value(body, "crawl_job_id")
    worker_id = _optional_str_body_value(body, "worker_id")
    worker_lease_generation = _optional_int_body_value(body, "worker_lease_generation")
    _validate_worker_claim_body_values(
        worker_id=worker_id,
        worker_lease_generation=worker_lease_generation,
    )
    try:
        return service.frontier_runner.claim_next_frontier_ready_queue_item(
            db,
            limit=limit,
            shard_id=shard_id,
            crawl_job_id=crawl_job_id,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/ready-queue/{ready_queue_id}/claim")
def frontier_ready_queue_claim(
    ready_queue_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    crawl_job_id = _optional_int_like_body_value(body, "crawl_job_id")
    worker_id = _optional_str_body_value(body, "worker_id")
    worker_lease_generation = _optional_int_body_value(body, "worker_lease_generation")
    _validate_worker_claim_body_values(
        worker_id=worker_id,
        worker_lease_generation=worker_lease_generation,
    )
    try:
        result = service.frontier_runner.claim_frontier_ready_queue_item(
            db,
            ready_queue_id=ready_queue_id,
            crawl_job_id=crawl_job_id,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="ready queue item not claimable")
    return result


@router.post("/ready-queue/{ready_queue_id}/run-next")
def frontier_ready_queue_run_next(
    ready_queue_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    crawl_job_id = _optional_int_like_body_value(body, "crawl_job_id")
    worker_id = _optional_str_body_value(body, "worker_id")
    worker_lease_generation = _optional_int_body_value(body, "worker_lease_generation")
    _validate_worker_claim_body_values(
        worker_id=worker_id,
        worker_lease_generation=worker_lease_generation,
    )
    try:
        result = service.frontier_runner.run_next_from_frontier_ready_queue(
            db,
            ready_queue_id=ready_queue_id,
            crawl_job_id=crawl_job_id,
            worker_id=worker_id,
            worker_lease_generation=worker_lease_generation,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="ready queue item not runnable")
    return result


@router.get("/page")
def frontier_page(
    db: Session = Depends(db_session),
    after_url_id: int | None = None,
    limit: int = 100,
    include_suppressed: bool = True,
    partition_count: int | None = None,
    include_locality_key: bool = False,
    include_ready_key: bool = False,
    ready_bucket_seconds: int = 300,
    worker_ids: str | None = None,
    ring_version: str = "default",
    replica_count: int = 1,
) -> dict[str, object]:
    parsed_worker_ids = _parse_worker_ids(worker_ids)
    try:
        return service.frontier_runner.project_frontier_page(
            db,
            after_url_id=after_url_id,
            limit=limit,
            include_suppressed=include_suppressed,
            partition_count=partition_count,
            include_locality_key=include_locality_key,
            include_ready_key=include_ready_key,
            ready_bucket_seconds=ready_bucket_seconds,
            worker_ids=parsed_worker_ids,
            ring_version=ring_version,
            replica_count=replica_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_worker_ids(value: str | list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    worker_ids = [item.strip() for item in value.split(",") if item.strip()]
    return worker_ids


def _optional_str_body_value(body: dict[str, object], key: str) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{key} must be a string")
    return value.strip()


def _required_str_body_value(body: dict[str, object], key: str) -> str:
    value = _optional_str_body_value(body, key)
    if not value:
        raise HTTPException(status_code=400, detail=f"{key} is required")
    return value


def _optional_int_body_value(body: dict[str, object], key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail=f"{key} must be an integer")
    return value


def _optional_int_like_body_value(body: dict[str, object], key: str) -> int | None:
    value = body.get(key)
    if value in (None, "", "none"):
        return None
    if isinstance(value, bool):
        raise HTTPException(status_code=400, detail=f"{key} must be an integer")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"{key} must be an integer") from exc


def _validate_worker_claim_body_values(
    *,
    worker_id: str | None,
    worker_lease_generation: int | None,
) -> None:
    if worker_id is None and worker_lease_generation is None:
        return
    if not isinstance(worker_id, str) or not worker_id:
        raise HTTPException(status_code=400, detail="worker_id is required when worker_lease_generation is provided")
    if (
        worker_lease_generation is None
        or isinstance(worker_lease_generation, bool)
        or not isinstance(worker_lease_generation, int)
        or worker_lease_generation < 1
    ):
        raise HTTPException(status_code=400, detail="worker_lease_generation must be >= 1 when worker_id is provided")


@router.get("/{frontier_id}/diagnose")
def diagnose_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = service.frontier_runner.get_frontier_item(db, frontier_id)
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")

    return {
        "frontier_id": item.frontier_id,
        "url": item.url.original_url,
        "status": item.status,
        "eligible_by_time": True,
        "eligible_by_domain": item.eligible_by_domain,
        "budget_score": current_budget_score(item.apex_domain),
        "domain": {
            "apex_hostname": item.apex_domain.apex_hostname,
            "success_count": item.apex_domain.success_count,
            "failure_count": item.apex_domain.failure_count,
            "crawl_count": item.apex_domain.crawl_count,
            "cooldown_until": item.apex_domain.cooldown_until.isoformat() if item.apex_domain.cooldown_until else None,
        },
        "full_domain": {
            "id": item.full_domain.id,
            "subdomain": item.full_domain.subdomain,
        },
        "item": {
            "suggested_priority": item.hints.priority_hint,
            "reason": _serialize_reason_tags(item.hints.reason_tags),
            "should_render": item.hints.should_render_hint,
            "suppression_hint": item.hints.suppression_hint,
            "attempt_count": item.attempt_count,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
            "source_capture_kind": None,
            "source_capture_id": None,
            "topic_hit_score": getattr(item, "topic_hit_score", 0),
            "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
            "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
            **_frontier_state_fields(item),
        },
        "source_capture": {
            "script_id": None,
            "script_path": None,
            "final_url": None,
        },
    }


@router.post("/run-next")
def run_next_frontier(payload: dict[str, object] | None = Body(default=None), db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    proxy_id = body.get("proxy_id")
    crawl_job_id = body.get("crawl_job_id")
    worker_id = _optional_str_body_value(body, "worker_id")
    worker_lease_generation = _optional_int_body_value(body, "worker_lease_generation")
    _validate_worker_claim_body_values(
        worker_id=worker_id,
        worker_lease_generation=worker_lease_generation,
    )
    try:
        parsed_proxy_id = int(proxy_id) if proxy_id not in (None, "", "none") else None
        parsed_crawl_job_id = int(crawl_job_id) if crawl_job_id not in (None, "", "none") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="proxy_id and crawl_job_id must be integers") from exc
    try:
        run_kwargs: dict[str, object] = {}
        if parsed_proxy_id is not None:
            run_kwargs["proxy_id"] = parsed_proxy_id
        if parsed_crawl_job_id is not None:
            run_kwargs["crawl_job_id"] = parsed_crawl_job_id
        if worker_id is not None:
            run_kwargs["worker_id"] = worker_id
        if worker_lease_generation is not None:
            run_kwargs["worker_lease_generation"] = worker_lease_generation
        result = service.run_next_frontier(db, **run_kwargs)
    except ValueError as exc:
        detail = str(exc)
        if detail.startswith("Proxy not found:") or (detail.startswith("crawl job ") and " is not active" in detail):
            raise HTTPException(status_code=404, detail=detail) from exc
        raise HTTPException(status_code=400, detail=detail) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="no eligible frontier item")
    return result


@router.post("/{frontier_id}/retry")
def retry_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = db.query(Url).filter(Url.id == frontier_id, Url.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")
    item.last_attempted_at = None
    item.last_http_status = None
    item.last_error_kind = None
    item.consecutive_failures = 0
    frontier_state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == frontier_id).one_or_none()
    if isinstance(frontier_state, TopicFrontierState):
        frontier_state.crawl_status = "queued"
        frontier_state.suppression_reason = None
        frontier_state.retry_after = None
        frontier_state.revisit_after = None
        frontier_state.next_eligible_at = None
    db.commit()
    projected = service.frontier_runner.get_frontier_item(db, frontier_id)
    return {
        "frontier_id": item.id,
        "status": projected.status if projected is not None else "queued",
    }


def _frontier_url_or_404(db: Session, frontier_id: int) -> Url:
    item = db.query(Url).filter(Url.id == frontier_id, Url.is_deleted.is_(False)).one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="frontier item not found")
    return item


def _frontier_state_for_control(db: Session, item: Url) -> TopicFrontierState:
    state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == item.id).one_or_none()
    if isinstance(state, TopicFrontierState):
        return state
    state = TopicFrontierState(
        url_id=item.id,
        discovered_at=datetime.now(UTC),
        crawl_status="queued",
        priority_score=0,
        topic_score=0,
        uncertainty_score=100,
        next_eligible_at=None,
    )
    db.add(state)
    return state


def _frontier_control_payload(item: Url, state: TopicFrontierState) -> dict[str, object]:
    return {
        "frontier_id": item.id,
        "status": state.crawl_status,
        "suppression_reason": state.suppression_reason,
    }


@router.post("/{frontier_id}/revisit")
def revisit_frontier(frontier_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    item = _frontier_url_or_404(db, frontier_id)
    state = _frontier_state_for_control(db, item)
    state.crawl_status = "revisit"
    state.suppression_reason = None
    state.retry_after = None
    state.revisit_after = None
    state.next_eligible_at = None
    db.commit()
    return _frontier_control_payload(item, state)


@router.post("/{frontier_id}/retire")
def retire_frontier(
    frontier_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item = _frontier_url_or_404(db, frontier_id)
    state = _frontier_state_for_control(db, item)
    state.crawl_status = "retired"
    state.suppression_reason = str(body.get("reason") or "operator-retired")
    state.retry_after = None
    state.revisit_after = None
    state.next_eligible_at = None
    db.commit()
    return _frontier_control_payload(item, state)


@router.post("/{frontier_id}/suppress")
def suppress_frontier(
    frontier_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    item = _frontier_url_or_404(db, frontier_id)
    state = _frontier_state_for_control(db, item)
    state.crawl_status = "suppressed"
    state.suppression_reason = str(body.get("reason") or "operator-suppressed")
    state.retry_after = None
    state.revisit_after = None
    state.next_eligible_at = None
    db.commit()
    return _frontier_control_payload(item, state)
