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
    FrontierLearningEvent,
    FrontierLease,
    HostBudgetState,
    TopicFrontierState,
    Url,
)
from webarchiver.domain_stats import current_budget_score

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
    return {
        "retry_after": _isoformat_or_none(getattr(state, "retry_after", None)),
        "revisit_after": _isoformat_or_none(getattr(state, "revisit_after", None)),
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


def _serialize_frontier_decision_audit(row: FrontierDecisionAudit) -> dict[str, object]:
    return {
        "id": row.id,
        "decision_kind": row.decision_kind,
        "status": row.status,
        "reason": row.reason,
        "selected_url_id": row.selected_url_id,
        "selected_url": row.selected_url,
        "selected_status": row.selected_status,
        "decision": row.decision_json,
        "counts": row.counts_json,
        "result": row.result_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/decision-audits")
def frontier_decision_audits(db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    rows = db.query(FrontierDecisionAudit).order_by(FrontierDecisionAudit.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_decision_audit(row) for row in rows]}


def _serialize_frontier_lease(row: FrontierLease) -> dict[str, object]:
    return {
        "id": row.id,
        "url_id": row.url_id,
        "url": row.url,
        "lease_token": row.lease_token,
        "status": row.status,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "result": row.result_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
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
    rows = db.query(FrontierLease).order_by(FrontierLease.id.desc()).limit(50).all()
    return {"items": [_serialize_frontier_lease(row) for row in rows]}


@router.post("/leases/expire-stale")
def expire_stale_frontier_leases(db: Session = Depends(db_session)) -> dict[str, object]:
    rows = service.frontier_runner.expire_stale_leases(db)
    return {
        "expired_count": len(rows),
        "items": [_serialize_frontier_lease(row) for row in rows],
    }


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
    try:
        parsed_proxy_id = int(proxy_id) if proxy_id not in (None, "", "none") else None
        parsed_crawl_job_id = int(crawl_job_id) if crawl_job_id not in (None, "", "none") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="proxy_id and crawl_job_id must be integers") from exc
    try:
        if parsed_proxy_id is None and parsed_crawl_job_id is None:
            result = service.run_next_frontier(db)
        elif parsed_proxy_id is None:
            result = service.run_next_frontier(db, crawl_job_id=parsed_crawl_job_id)
        elif parsed_crawl_job_id is None:
            result = service.run_next_frontier(db, proxy_id=parsed_proxy_id)
        else:
            result = service.run_next_frontier(db, proxy_id=parsed_proxy_id, crawl_job_id=parsed_crawl_job_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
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
    db.commit()
    return _frontier_control_payload(item, state)
